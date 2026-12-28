from __future__ import annotations

import pytest

from pulse.process.pii import detect_pii, mask_pii

POSITIVE = [
    ("email", "Mail me at test.user@example.com please"),
    ("email", "FAKE_NAME+1@mail.example.org"),
    ("phone", "Call 9876543210 now"),
    ("phone", "Call +91 9876543210"),
    ("phone", "Call +91-9876543210"),
    ("phone", "my number 98765 43210"),
    ("phone", "contact 98765-43210."),
    ("pan", "My PAN is ABCPE1234F"),
    ("pan", "pan abcpe1234f rejected"),
    ("aadhaar", "Aadhaar 1234 5678 9012 not verified"),
    ("aadhaar", "aadhaar 123456789012"),
    ("aadhaar", "1234-5678-9012"),
    ("upi", "Paid via fakeuser@okaxis"),
    ("upi", "UPI id 9876543210@ybl failed"),
    ("url", "See https://example.com/help?id=1 for details"),
    ("url", "visit www.example.org"),
    ("url", "go to example.com/page"),
    ("number", "Ticket number 12345678 is pending"),
    ("number", "order id #1234567890123"),
    ("number", "account 123-4567-890"),
]

NEGATIVE = [
    "I invested ₹1,00,000 and lost ₹25,000",
    "Rs. 10000000 portfolio",
    "₹10000000",
    "charged 20rs per order",
    "On 27/12/2026 the app crashed",
    "since 2026-12-27 nothing works",
    "from 27.12.2026 to 28.12.2026",
    "date 27122026 order failed",
    "version 17.2.1 is buggy",
    "app version 2.10.1234",
    "Bought 1000 shares of NIFTY",
    "bought 10000000 shares",
    "price was 12345678.50",
    "9:15 to 9:30 market open",
    "FY 2025-2026 statement",
    "range 5000-10000",
    "@groww please fix this",
    "Worst app.In my opinion",
    "good app.me too",
    "F&O trading 24x7 support",
    "waited 2-3 days for 500 rupees",
    "SIP of 5000 monthly for 12 months",
]


@pytest.mark.parametrize(("kind", "text"), POSITIVE)
def test_detects_pii(kind: str, text: str) -> None:
    result = detect_pii(text)
    assert result.pii_flag
    assert kind in {span.kind for span in result.spans}


@pytest.mark.parametrize("text", NEGATIVE)
def test_ignores_lookalikes(text: str) -> None:
    assert detect_pii(text).spans == ()


def test_spans_are_ordered_and_disjoint() -> None:
    text = "Mail a.b@example.com or call 9876543210, ticket 12345678"
    spans = detect_pii(text).spans
    assert [text[s.start : s.end] for s in spans] == ["a.b@example.com", "9876543210", "12345678"]


def test_mask_pii() -> None:
    assert mask_pii("call 9876543210 today") == "call [redacted] today"


def test_pii_eval_cases() -> None:
    import json
    from pathlib import Path

    path = Path(__file__).parent.parent / "evals" / "data" / "pii_cases.v1.jsonl"
    cases = [json.loads(line) for line in path.read_text().splitlines()]
    cases = [c for c in cases if c["kind"] != "name"]
    positives = [c for c in cases if c["kind"]]
    hits = sum(detect_pii(c["text"]).pii_flag for c in positives)
    assert hits / len(positives) >= 0.98
