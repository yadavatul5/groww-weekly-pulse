"""Deliver a validated pulse: append it to the running Google Doc and email it."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pulse.compose.composer import (
    FAILURE_FILE,
    NOTE_FILE,
    ComposeError,
    context_for,
    load_run,
    out_dir,
)
from pulse.compose.validate import validate
from pulse.config import Settings, document_url, parse_document_id
from pulse.deliver.adapters import Adapter, AdapterError, ToolCall
from pulse.deliver.mcp_client import MCPClientError, MCPSession, ToolCallError, run_with_servers
from pulse.models import PulseNote
from pulse.render.renderer import render_doc_text, render_email_body, subject
from pulse.state import Checkpoint, StateError, delivery_session
from pulse.store.db import session
from pulse.store.delivery import (
    DeliveryState,
    claim_step,
    load_state,
    mark_delivered,
    record_doc,
    record_message,
    release_step,
)

REQUEST_FILE = "delivery_request.json"
AGENT_STEP = "agent"
MANUAL_MESSAGE_ID = "confirmed-manually"
Resolution = Literal["done", "retry", "doc-only"]


class DeliveryError(RuntimeError):
    pass


@dataclass
class DeliveryResult:
    run_id: str
    calls: list[ToolCall] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    doc_url: str | None = None
    message_id: str | None = None
    request_path: Path | None = None
    note_changed: bool = False
    delivered: bool = False


@dataclass(frozen=True)
class _Plan:
    note: PulseNote
    doc_id: str
    doc_text: str
    content_hash: str


def _state(settings: Settings, run_id: str) -> DeliveryState:
    with session(settings.db_path) as conn:
        state = load_state(conn, run_id)
    if state is None:
        raise DeliveryError(f"no run {run_id}; run `pulse analyze --run {run_id}`")
    return state


def _pending_error(run_id: str, step: str) -> DeliveryError:
    if step == AGENT_STEP:
        return DeliveryError(
            f"a delivery request for {run_id} is already waiting for an agent. After checking "
            f"the Doc and Gmail, run `pulse deliver --run {run_id} --resolve done` "
            "(or doc-only, or retry)"
        )
    where = "the Google Doc" if step == "append_doc" else "your Gmail Sent folder"
    return DeliveryError(
        f"the outcome of {step} for {run_id} is unknown. Check {where}, then run "
        f"`pulse deliver --run {run_id} --resolve done` if it happened or `--resolve retry` "
        "if it did not"
    )


def _load_plan(settings: Settings, run_id: str, state: DeliveryState) -> _Plan:
    if state.status not in ("validated", "delivered"):
        raise DeliveryError(
            f"{run_id} is {state.status or 'not composed'}; run `pulse compose --run {run_id}`"
        )
    path = out_dir(settings, run_id) / NOTE_FILE
    if not path.is_file():
        raise DeliveryError(f"no note for {run_id}; run `pulse compose --run {run_id}`")
    try:
        note = PulseNote.model_validate_json(path.read_text(encoding="utf-8"))
        report = validate(note, context_for(settings, load_run(settings, run_id)))
    except (ComposeError, ValueError) as exc:
        raise DeliveryError(f"cannot validate the note for {run_id}: {exc}") from exc
    if not report.passed:
        reasons = "; ".join(c.detail for c in report.failures)
        raise DeliveryError(f"the note for {run_id} failed validation: {reasons}")

    doc_id = state.doc_id or settings.pulse.delivery.doc_id
    if doc_id is None:
        raise DeliveryError("set delivery.document in config/pulse.yaml to your Google Doc")
    doc_text = render_doc_text(note, run_id)
    return _Plan(note, doc_id, doc_text, hashlib.sha256(doc_text.encode()).hexdigest())


def _doc_call(settings: Settings, adapter: Adapter, plan: _Plan) -> ToolCall:
    delivery = settings.pulse.delivery
    tab_id = delivery.doc_tab_id if delivery.doc_id == plan.doc_id else None
    return adapter.build(
        "append_doc", {"document": plan.doc_id, "content": plan.doc_text, "tab_id": tab_id}
    )


def _email_call(
    settings: Settings, adapter: Adapter, plan: _Plan, run_id: str, doc_url: str
) -> ToolCall:
    return adapter.build(
        "send_email",
        {
            "to": [settings.pulse.delivery.email_to],
            "subject": subject(run_id),
            "body": render_email_body(plan.note, run_id, doc_url),
        },
    )


def _remaining(
    settings: Settings, adapter: Adapter, plan: _Plan, run_id: str, state: DeliveryState
) -> list[ToolCall]:
    calls = []
    if state.doc_id is None:
        calls.append(_doc_call(settings, adapter, plan))
    if state.message_id is None:
        url = state.doc_url or document_url(plan.doc_id)
        calls.append(_email_call(settings, adapter, plan, run_id, url))
    return calls


def _claim(
    settings: Settings, run_id: str, step: str, plan: _Plan, checkpoint: Checkpoint | None = None
) -> None:
    with session(settings.db_path) as conn:
        if not claim_step(conn, run_id, step, plan.content_hash):
            raise DeliveryError(f"another delivery of {run_id} is in progress")
    if checkpoint is None:
        return
    # The pending step must be durable before the call, in case this machine dies.
    try:
        checkpoint()
    except StateError as exc:
        with session(settings.db_path) as conn:
            release_step(conn, run_id)
        raise DeliveryError(f"could not save the shared state before {step}: {exc}") from exc


def _doc_values(values: dict[str, str], plan: _Plan) -> tuple[str, str]:
    try:
        linked = parse_document_id(values["doc_url"])
    except ValueError as exc:
        raise AdapterError("the server returned an invalid doc URL") from exc
    if values["doc_id"] != plan.doc_id or linked != plan.doc_id:
        raise AdapterError("the server returned a different doc than the one requested")
    return values["doc_id"], values["doc_url"]


async def _execute(
    settings: Settings,
    adapter: Adapter,
    sessions: dict[str, MCPSession],
    plan: _Plan,
    result: DeliveryResult,
    checkpoint: Checkpoint | None = None,
) -> None:
    run_id = result.run_id
    for call in result.calls:
        adapter.check_call(call, sessions[call.server].tools)

    for index, call in enumerate(result.calls):
        if call.operation == "send_email" and result.doc_url:
            call = _email_call(settings, adapter, plan, run_id, result.doc_url)
            result.calls[index] = call
            adapter.check_call(call, sessions[call.server].tools)

        _claim(settings, run_id, call.operation, plan, checkpoint)
        try:
            payload = await sessions[call.server].call(call.tool, call.arguments)
        except ToolCallError as exc:
            if exc.unknown:
                raise DeliveryError(f"{exc}. {_pending_error(run_id, call.operation)}") from exc
            with session(settings.db_path) as conn:
                release_step(conn, run_id)
            raise DeliveryError(str(exc)) from exc

        try:
            values = adapter.read_result(call.operation, payload)
            if call.operation == "append_doc":
                doc_id, doc_url = _doc_values(values, plan)
        except AdapterError as exc:
            raise DeliveryError(f"{exc}. {_pending_error(run_id, call.operation)}") from exc

        with session(settings.db_path) as conn:
            if call.operation == "append_doc":
                record_doc(conn, run_id, doc_id, doc_url)
                result.doc_url = doc_url
            else:
                record_message(conn, run_id, values["message_id"])
                result.message_id = values["message_id"]


def _write_request(settings: Settings, plan: _Plan, result: DeliveryResult) -> Path:
    _claim(settings, result.run_id, AGENT_STEP, plan)
    path = out_dir(settings, result.run_id) / REQUEST_FILE
    request = {
        "run_id": result.run_id,
        "instructions": (
            "Make these MCP tool calls once each, in order. Do not retry a call whose outcome "
            f"is unclear. Afterwards run `pulse deliver --run {result.run_id} --resolve done` "
            "(or doc-only, or retry)."
        ),
        "servers": {name: server.url for name, server in settings.mcp.servers.items()},
        "calls": [call.as_dict() for call in result.calls],
    }
    try:
        path.write_text(json.dumps(request, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        with session(settings.db_path) as conn:
            release_step(conn, result.run_id)
        raise
    return path


def deliver(settings: Settings, run_id: str, *, dry_run: bool = False) -> DeliveryResult:
    if dry_run:
        return _deliver(settings, run_id, dry_run=True)
    try:
        with delivery_session(settings) as checkpoint:
            return _deliver(settings, run_id, checkpoint=checkpoint)
    except StateError as exc:
        raise DeliveryError(str(exc)) from exc


def _deliver(
    settings: Settings,
    run_id: str,
    *,
    dry_run: bool = False,
    checkpoint: Checkpoint | None = None,
) -> DeliveryResult:
    started = time.monotonic()
    state = _state(settings, run_id)
    if state.pending_step:
        raise _pending_error(run_id, state.pending_step)
    plan = _load_plan(settings, run_id, state)
    adapter = Adapter(settings.mcp)

    result = DeliveryResult(
        run_id,
        calls=_remaining(settings, adapter, plan, run_id, state),
        skipped=[
            op
            for op, done in (("append_doc", state.doc_id), ("send_email", state.message_id))
            if done
        ],
        doc_url=state.doc_url,
        message_id=state.message_id,
        note_changed=bool(state.delivered_hash and state.delivered_hash != plan.content_hash),
    )
    if dry_run:
        return result
    if result.note_changed and result.calls:
        raise DeliveryError(
            f"the note for {run_id} changed after it was appended to the Doc, so the email "
            "would not match it. Restore the appended note before delivering"
        )

    if result.calls and settings.pulse.delivery.mode == "agent":
        result.request_path = _write_request(settings, plan, result)
        return result

    if result.calls:

        async def action(sessions: dict[str, MCPSession]) -> None:
            await _execute(settings, adapter, sessions, plan, result, checkpoint)

        try:
            run_with_servers(settings, [call.server for call in result.calls], action)
        except (MCPClientError, AdapterError) as exc:
            pending = _state(settings, run_id).pending_step
            if pending:
                raise DeliveryError(f"{exc}. {_pending_error(run_id, pending)}") from exc
            raise DeliveryError(str(exc)) from exc

    with session(settings.db_path) as conn:
        mark_delivered(conn, run_id, time.monotonic() - started if result.calls else None)
    (out_dir(settings, run_id) / FAILURE_FILE).unlink(missing_ok=True)
    result.delivered = True
    return result


def resolve(settings: Settings, run_id: str, resolution: Resolution) -> DeliveryState:
    """Settle a delivery step whose outcome was not recorded."""
    try:
        with delivery_session(settings):
            return _resolve(settings, run_id, resolution)
    except StateError as exc:
        raise DeliveryError(str(exc)) from exc


def _resolve(settings: Settings, run_id: str, resolution: Resolution) -> DeliveryState:
    state = _state(settings, run_id)
    step = state.pending_step
    if step is None:
        raise DeliveryError(f"{run_id} has no pending delivery step")
    if resolution == "doc-only" and (step != AGENT_STEP or state.doc_id):
        raise DeliveryError("doc-only applies only to an agent request that includes the Doc")

    with session(settings.db_path) as conn:
        if resolution == "retry":
            release_step(conn, run_id)
        else:
            if step in ("append_doc", AGENT_STEP) and state.doc_id is None:
                doc_id = settings.pulse.delivery.doc_id
                if doc_id is None:
                    raise DeliveryError("set delivery.document in config/pulse.yaml")
                record_doc(conn, run_id, doc_id, document_url(doc_id))
            if resolution == "done" and step in ("send_email", AGENT_STEP):
                record_message(conn, run_id, MANUAL_MESSAGE_ID)
                if state.status in ("validated", "delivered"):
                    mark_delivered(conn, run_id, None)
    (out_dir(settings, run_id) / REQUEST_FILE).unlink(missing_ok=True)
    return _state(settings, run_id)
