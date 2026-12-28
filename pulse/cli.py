"""Command-line interface for Groww Weekly Pulse."""

from __future__ import annotations

from datetime import date
from typing import Annotated

import typer

from pulse.config import ConfigError, load_settings, project_root
from pulse.doctor import run_checks
from pulse.run import Window, local_date, window

app = typer.Typer(
    name="pulse",
    help="Groww Weekly Pulse: turn app reviews into a weekly one-page note.",
    no_args_is_help=True,
    add_completion=False,
)

RunOption = Annotated[
    str | None,
    typer.Option("--run", help="Run ID, e.g. 2026-W52 (default: last completed week)."),
]


def _stub(command: str, phase: int) -> None:
    typer.echo(f"`pulse {command}` is not implemented yet (planned for Phase {phase}).", err=True)
    raise typer.Exit(code=2)


@app.command()
def ingest(
    since: Annotated[str | None, typer.Option(help="Start date (YYYY-MM-DD).")] = None,
    until: Annotated[str | None, typer.Option(help="End date (YYYY-MM-DD).")] = None,
) -> None:
    """Fetch reviews, then normalize, scrub, and store them."""
    from pulse.ingest.pipeline import ingest as run_ingest

    try:
        settings = load_settings()
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    cfg = settings.pulse.window
    end = _parse_date(until, "--until") if until else local_date(timezone=cfg.timezone)
    start = _parse_date(since, "--since") if since else window(end, cfg.weeks).start
    if start > end:
        raise typer.BadParameter("--since must be on or before --until")

    span = Window(start=start, end=end)
    typer.echo(f"Ingesting reviews from {span.start} to {span.end}...")
    try:
        report = run_ingest(settings, span)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    for name, result in report.sources.items():
        line = f"Source {name}: {result.status} ({len(result.reviews)} fetched"
        if result.earliest_date:
            line += f", earliest {result.earliest_date}"
        line += ")"
        typer.echo(line)
        if result.error:
            typer.echo(f"  {result.error}")
    if report.failed:
        typer.echo("Ingestion failed: no source succeeded.", err=True)
        raise typer.Exit(code=1)

    reviews = report.processed.reviews
    stored = report.stored
    counts = [
        ("fetched", report.fetched),
        ("in window", report.processed.in_window),
        ("too short", report.processed.too_short),
        ("not English", report.processed.other_language),
        ("duplicates removed", report.processed.duplicates + stored.duplicates),
        ("deduped", len(reviews) - stored.duplicates),
        ("PII-flagged", sum(r.pii_flag for r in reviews)),
        ("inserted", stored.inserted),
        ("updated", stored.updated),
        ("unchanged", stored.unchanged),
        ("removed", report.removed),
    ]
    for label, value in counts:
        typer.echo(f"  {label:<20}{value:>7}")


def _parse_date(value: str, option: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise typer.BadParameter(f"{option} must be a date in YYYY-MM-DD format") from exc


@app.command()
def analyze(run: RunOption = None) -> None:
    """Classify reviews into themes and rank them."""
    from pulse.analysis.embed import SentenceTransformerEmbedder
    from pulse.analysis.themes import AnalysisError
    from pulse.analysis.themes import analyze as run_analysis
    from pulse.run import completed_run_id as current_run_id
    from pulse.run import week_start

    try:
        settings = load_settings()
        rid = run or current_run_id(timezone=settings.pulse.window.timezone)
        try:
            week_start(rid)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--run") from exc
        embedder = SentenceTransformerEmbedder(settings.pulse.analysis.embedding_model)
        typer.echo(f"Analyzing reviews for {rid}...")
        result = run_analysis(settings, rid, embedder)
    except (ConfigError, AnalysisError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    total = len(result.assignments)
    typer.echo(f"Window {result.window.start} to {result.window.end}: {total} reviews\n")
    width = max((len(t.label) for t in result.themes), default=10)
    typer.echo(
        f"{'Rank':>4}  {'Theme':<{width}}  {'Count':>5}  {'Share':>6}  {'Avg':>4}  "
        f"{'Neg':>5}  {'Score':>6}  {'WoW':>7}"
    )
    for t in result.themes:
        avg = f"{t.avg_rating:.2f}" if t.avg_rating is not None else "-"
        delta = f"{t.share_delta * 100:+.1f}pp" if t.share_delta is not None else "-"
        typer.echo(
            f"{t.rank:>4}  {t.label:<{width}}  {t.review_count:>5}  {t.volume_share:>6.1%}  "
            f"{avg:>4}  {t.neg_share:>5.0%}  {t.score:>6.3f}  {delta:>7}"
        )
    typer.echo(
        f"\nOther: {result.other_count} ({result.other_count / total:.1%} of all reviews, "
        f"{result.negative_other_share:.1%} of 1-2★ reviews)"
    )
    if result.dropped:
        dropped = ", ".join(f"{t.label} ({t.review_count})" for t in result.dropped)
        typer.echo(f"Dropped candidates: {dropped}")
    else:
        typer.echo("Dropped candidates: none")
    if result.other_terms:
        typer.echo("Distinctive terms in negative Other reviews:")
        typer.echo("  " + ", ".join(term for term, _ in result.other_terms))


def _run_settings(run: str | None):
    from pulse.run import completed_run_id as current_run_id
    from pulse.run import week_start

    try:
        settings = load_settings()
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    rid = run or current_run_id(timezone=settings.pulse.window.timezone)
    try:
        week_start(rid)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--run") from exc
    return settings, rid


def _print_checks(report) -> None:
    typer.echo(f"Word count: {report.word_count}/{report.max_words}")
    for check in report.checks:
        status = "PASS" if check.passed else "FAIL"
        typer.echo(f"[{status}] {check.name:<16} {check.detail}")


@app.command()
def compose(run: RunOption = None) -> None:
    """Build, validate, and render the weekly note locally."""
    from pulse.compose.composer import ComposeError, load_run
    from pulse.compose.composer import compose as run_compose
    from pulse.llm.client import LLMError, build_client

    settings, rid = _run_settings(run)
    client = None
    try:
        load_run(settings, rid)
        client = build_client(
            settings, on_wait=lambda s: typer.echo(f"Rate limit: waiting {s:.0f}s...")
        )
        typer.echo(f"Composing {rid} with {client.model}...")
        result = run_compose(settings, rid, client)
    except (ConfigError, ComposeError, LLMError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    finally:
        if client:
            usage = client.limiter.usage() if client.limiter else None
            client.close()

    typer.echo(f"Validated on attempt {result.attempts} using {result.tokens} tokens.")
    if usage:
        limits = settings.pulse.llm.limits
        typer.echo(
            f"Last 24h: {usage.requests_day}/{limits.requests_per_day} requests, "
            f"{usage.tokens_day}/{limits.tokens_per_day} tokens"
        )
    _print_checks(result.report)
    typer.echo(f"Wrote {result.directory / 'pulse.md'}, email.txt, and doc.json")


@app.command()
def deliver(
    run: RunOption = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print MCP calls only.")] = False,
    resolve: Annotated[
        str | None,
        typer.Option(
            "--resolve",
            help="Settle an unclear delivery step: done, retry, or doc-only (agent mode).",
        ),
    ] = None,
) -> None:
    """Append the pulse to the Google Doc and email it via MCP."""
    import json

    from pulse.deliver.deliver import DeliveryError
    from pulse.deliver.deliver import deliver as run_deliver
    from pulse.deliver.deliver import resolve as run_resolve

    settings, rid = _run_settings(run)
    if resolve is not None:
        if resolve not in ("done", "retry", "doc-only"):
            raise typer.BadParameter("use done, retry, or doc-only", param_hint="--resolve")
        if dry_run:
            raise typer.BadParameter("cannot be combined with --dry-run", param_hint="--resolve")
        try:
            state = run_resolve(settings, rid, resolve)  # type: ignore[arg-type]
        except (DeliveryError, OSError) as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(f"Resolved {rid} as {resolve}. Run status: {state.status}.")
        return

    try:
        result = run_deliver(settings, rid, dry_run=dry_run)
    except (ConfigError, DeliveryError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    for operation in result.skipped:
        typer.echo(f"Skipped {operation}: already done for {rid}.")
    if result.note_changed:
        typer.echo(f"Note: the local note for {rid} changed after it was appended to the Doc.")
    if dry_run:
        if not result.calls:
            typer.echo("Dry run: nothing left to deliver.")
            return
        typer.echo(f"Dry run: {len(result.calls)} MCP call(s) would be made.")
        calls = [call.as_dict() for call in result.calls]
        typer.echo(json.dumps(calls, ensure_ascii=False, indent=2))
        return
    if result.request_path:
        typer.echo(f"Wrote {result.request_path} for an MCP-capable agent.")
        typer.echo(f"Afterwards run `pulse deliver --run {rid} --resolve done`.")
        return
    typer.echo(f"Delivered {rid}.")
    typer.echo(f"  Doc:     {result.doc_url}")
    typer.echo(f"  Message: {result.message_id}")


@app.command()
def run(
    run: RunOption = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Skip delivery.")] = False,
    shared: Annotated[
        bool,
        typer.Option(
            "--shared-state",
            help="Restore the GitHub state first and save it afterwards (used by Actions).",
        ),
    ] = False,
    resolve: Annotated[
        str | None,
        typer.Option("--resolve", help="Settle an unclear delivery step first: done or retry."),
    ] = None,
) -> None:
    """Run every stage for the last completed ISO week, resuming where it stopped."""
    import os
    from contextlib import nullcontext

    from pulse import state
    from pulse.deliver.deliver import DeliveryError
    from pulse.deliver.deliver import resolve as run_resolve
    from pulse.pipeline import PipelineError, run_pipeline
    from pulse.retention import prune as run_prune

    settings, rid = _run_settings(run)
    if shared and os.environ.get("GITHUB_ACTIONS") != "true":
        raise typer.BadParameter("only for GitHub Actions", param_hint="--shared-state")
    if resolve is not None and (resolve not in ("done", "retry") or dry_run):
        raise typer.BadParameter("use done or retry, without --dry-run", param_hint="--resolve")

    try:
        context = nullcontext()
        if shared:
            store = state.open_store(settings.root)
            if dry_run:
                state.pull(settings.root, store, backup=False)
            else:
                context = state.session(settings.root, store, restore=True)
        elif not dry_run and state.github_repo(settings.root):
            context = state.session(settings.root, state.open_store(settings.root), restore=False)

        with context:
            if resolve is not None:
                run_resolve(settings, rid, resolve)  # type: ignore[arg-type]
                typer.echo(f"Resolved the pending delivery step for {rid} as {resolve}.")
            result = run_pipeline(settings, rid, dry_run=dry_run, echo=typer.echo)
            if shared and not dry_run:
                try:
                    pruned = run_prune(settings)
                    typer.echo(f"Pruned {pruned.reviews} reviews older than {pruned.cutoff}.")
                except Exception as exc:  # retention must not hide a finished run
                    typer.echo(f"Warning: pruning failed ({type(exc).__name__}).", err=True)
    except PipelineError as exc:
        typer.echo(str(exc), err=True)
        typer.echo(f"See {exc.failure}", err=True)
        raise typer.Exit(code=1) from exc
    except (state.StateError, DeliveryError, ConfigError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    if result.already_delivered:
        return
    if result.skipped:
        typer.echo(f"Skipped: {', '.join(result.skipped)}")
    delivery = result.delivery
    if dry_run:
        count = len(delivery.calls) if delivery else 0
        typer.echo(f"Dry run: {rid} is validated. {count} MCP call(s) would be made.")
    elif delivery and delivery.request_path:
        typer.echo(f"Wrote {delivery.request_path} for an MCP-capable agent.")
    elif delivery:
        typer.echo(f"Delivered {rid}.")
        typer.echo(f"  Doc:     {delivery.doc_url}")
        typer.echo(f"  Message: {delivery.message_id}")
    typer.echo(f"Manifest: {result.manifest}")


state_app = typer.Typer(
    help="Sync pipeline state with the GitHub repository.", no_args_is_help=True
)
app.add_typer(state_app, name="state")


@state_app.command("pull")
def state_pull() -> None:
    """Replace local data, out/, and logs/ with the shared GitHub state."""
    from pulse import state

    root = project_root()
    try:
        name = state.pull(root, state.open_store(root))
    except (state.StateError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Pulled {name}. The previous local data is in data/{state.BACKUP_DIR}/.")


@state_app.command("push")
def state_push(
    init: Annotated[bool, typer.Option("--init", help="Create the shared state once.")] = False,
    force: Annotated[bool, typer.Option("--force", help="Overwrite newer shared state.")] = False,
) -> None:
    """Upload local data, out/, and logs/ as the shared GitHub state."""
    from pulse import state

    try:
        name = state.push_local(project_root(), init=init, force=force)
    except (state.StateError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Pushed {name}.")


@state_app.command("status")
def state_status() -> None:
    """Show whether local data matches the shared GitHub state."""
    from pulse import state

    root = project_root()
    try:
        remote = state.latest(state.open_store(root))
    except state.StateError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    local = state.local_base(root)
    typer.echo(f"Shared state: {remote or 'none'}")
    typer.echo(f"Local base:   {local or 'none'}")
    typer.echo("In sync." if remote and remote == local else "Out of sync. Run `pulse state pull`.")


@app.command()
def preview(run: RunOption = None) -> None:
    """Print the rendered note and its validation results."""
    from pulse.compose.composer import ComposeError
    from pulse.compose.composer import preview as run_preview

    settings, rid = _run_settings(run)
    try:
        markdown, report = run_preview(settings, rid)
    except (ConfigError, ComposeError, OSError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(markdown)
    _print_checks(report)
    if not report.passed:
        raise typer.Exit(code=1)


@app.command()
def serve(
    port: Annotated[int, typer.Option(min=1, max=65535, help="Local port to listen on.")] = 8000,
) -> None:
    """Serve the web app and its API on localhost, or read-only with PULSE_READONLY=1."""
    import os
    import sqlite3

    import uvicorn

    root = project_root()
    if os.environ.get("PULSE_READONLY", "").strip() == "1":
        from pulse.state import StateError
        from pulse.store.db import MigrationError
        from pulse.web.hosted import HostedError, build

        try:
            config, hosted = build(root)
        except (HostedError, StateError, ConfigError, MigrationError, OSError, sqlite3.Error) as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(code=1) from e
        typer.echo(f"Groww Weekly Pulse (read-only) is listening on port {config.port}")
        uvicorn.run(
            hosted, host="0.0.0.0", port=config.port, workers=1, log_level="warning",
            server_header=False,
        )  # fmt: skip
        return

    from pulse.web.app import create_app

    try:
        load_settings(root)
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Groww Weekly Pulse is available at http://127.0.0.1:{port}")
    uvicorn.run(create_app(root), host="127.0.0.1", port=port, log_level="warning")


@app.command()
def doctor() -> None:
    """Check config, the database, the LLM API key, and the MCP servers."""
    checks = run_checks(project_root())
    for check in checks:
        status = "PASS" if check.ok else "FAIL"
        detail = check.detail.replace("\n", "\n" + " " * 17)
        typer.echo(f"[{status}] {check.name:<9} {detail}")
    failed = sum(not check.ok for check in checks)
    if failed:
        typer.echo(f"{failed} of {len(checks)} checks failed.")
        raise typer.Exit(code=1)
    typer.echo(f"All {len(checks)} checks passed.")


@app.command()
def prune() -> None:
    """Apply the retention policy."""
    import sqlite3

    from pulse.retention import prune as run_prune

    try:
        result = run_prune(load_settings())
    except (ConfigError, OSError, sqlite3.Error) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Removed data older than {result.cutoff}: {result.reviews} reviews, "
        f"{result.outputs} output folders, {result.logs} logs."
    )


@app.command("eval")
def eval_(
    phase: Annotated[
        int | None, typer.Option("--phase", min=0, max=6, help="Phase to evaluate.")
    ] = None,
    all_: Annotated[bool, typer.Option("--all", help="Evaluate every phase.")] = False,
    judge_calibrate: Annotated[
        bool, typer.Option("--judge-calibrate", help="Compare judge scores with human ratings.")
    ] = False,
    runs: Annotated[
        int, typer.Option("--runs", min=0, help="Live LLM runs for Phase 3 (uses tokens).")
    ] = 0,
) -> None:
    """Run the automated evaluation gates for a phase."""
    from functools import partial

    from pulse.evaluation import evaluate_phase0
    from pulse.evaluation_phase1 import evaluate_phase1
    from pulse.evaluation_phase2 import evaluate_phase2
    from pulse.evaluation_phase3 import evaluate_phase3
    from pulse.evaluation_phase4 import evaluate_phase4

    evaluators = {
        0: evaluate_phase0,
        1: evaluate_phase1,
        2: evaluate_phase2,
        3: partial(evaluate_phase3, runs=runs),
        4: evaluate_phase4,
    }
    if judge_calibrate:
        typer.echo(
            "Judge calibration needs saved human ratings and is not available yet.", err=True
        )
        raise typer.Exit(code=2)
    if all_ or phase is None:
        typer.echo("Pass --phase 0, 1, 2, 3, or 4.", err=True)
        raise typer.Exit(code=2)
    if phase not in evaluators:
        _stub(f"eval --phase {phase}", phase)

    report, passed = evaluators[phase](project_root())
    typer.echo(f"Phase {phase} {'passed' if passed else 'failed'}. Report: {report}")
    if not passed:
        raise typer.Exit(code=1)
