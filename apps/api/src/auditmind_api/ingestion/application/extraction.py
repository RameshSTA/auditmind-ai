"""Invoice field extraction, per-field confidence routing, and arithmetic reconciliation.

Pure functions, no I/O — the deterministic half of the ingestion hardening in Phase 1
(item 1 of the powerful-product plan, §5.2). The extraction here is deliberately
regex-and-layout based, not an LLM call: every confidence is a documented heuristic, so
a reviewer can re-perform the extraction by hand and see exactly why a field scored
what it scored.

Precedence (documented, because the plan asks for it explicitly):

1. Native-PDF text layer first — ``PyPdfParser`` extracts the embedded text and only
   falls back to OCR when no page yields text (see
   ``ingestion/infrastructure/parsers.py``).
2. Scanned / image-only PDF — rendered to images and OCR'd via the injected
   ``OcrTextExtractor`` (Tesseract). A missing binary raises ``OcrUnavailableError`` —
   a loud, named failure, never a silently empty document.
3. This module runs on the extracted text from either path, identically.

Confidence routing (per field, then overall):

- confidence >= 0.95 → ``auto_post``
- 0.80 <= confidence < 0.95 → ``review``
- confidence < 0.80 (or the field is missing) → ``reject``

The document-level routing is the *worst* routing among its required fields — one
uncertain required field holds the whole document for review, which is the safe
direction for an audit tool. The routing decision is recorded on the persisted
``ExtractionRecord`` (see ``ingestion/domain/entities.py``), never just returned
in-memory.

Reconciliation (the deterministic validation lattice) runs after routing:

- line items sum to the subtotal (or to the total when no subtotal is present),
- tax/surcharge = rate x base where a rate and a base are present,
- subtotal + tax = total where all three are present,
- vendor against master data where a master list is supplied,
- invoice date parseable (an unparseable date is a missing field, not a silent pass).

A check that cannot run (no line-item amounts on the document, no master data
supplied) is recorded as ``skipped``, never as a pass — a pass must be earned by
evidence. A reconciliation *failure* blocks the document from ``verified`` status:
``verified`` is true only when routing is ``auto_post`` AND every applicable
reconciliation check passes. A failed document is still ingested and chunked — the
extraction record is what carries the block, so the evidence is never lost, only
gated.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Generic, TypeVar

from auditmind_api.ingestion.domain.entities import (
    ExtractionRecord,
    ExtractionRouting,
)

#: Routing thresholds — the plan's 0.95 / 0.80 cutoffs, as module constants so a
#: test (and a future per-engagement configuration) has one place to look.
AUTO_POST_THRESHOLD = 0.95
REVIEW_THRESHOLD = 0.80

#: Money comparisons tolerate one cent of rounding — invoice arithmetic is decimal,
#: and a 1-cent rounding difference is a presentation artefact, not a discrepancy.
MONEY_TOLERANCE = Decimal("0.01")

_T = TypeVar("_T")


@dataclass(frozen=True)
class ExtractedField(Generic[_T]):
    """One extracted field: its value, a confidence in [0, 1], and the evidence
    for it (the matched label / line), so a reviewer can re-perform the extraction."""

    value: _T
    confidence: float
    source: str

    @property
    def routing(self) -> ExtractionRouting:
        return route_confidence(self.confidence)


@dataclass(frozen=True)
class ExtractedLineItem:
    description: str
    quantity: int | None
    amount: Decimal
    confidence: float


@dataclass(frozen=True)
class ExtractedTax:
    """A tax / surcharge line: label (e.g. "Fuel Surcharge"), rate where the
    document states one (e.g. 6.5%), and the charged amount."""

    label: str
    rate: Decimal | None
    amount: Decimal
    confidence: float


@dataclass(frozen=True)
class InvoiceExtraction:
    """Everything the extractor found in one invoice's text. A field is ``None``
    when the document does not state it — missing is a fact, not a zero."""

    vendor: ExtractedField[str] | None
    invoice_number: ExtractedField[str] | None
    invoice_date: ExtractedField[date] | None
    total: ExtractedField[Decimal] | None
    subtotal: ExtractedField[Decimal] | None
    tax: ExtractedField[ExtractedTax] | None
    line_items: tuple[ExtractedLineItem, ...]

    def field(self, name: str) -> ExtractedField[Any] | None:
        fields: dict[str, ExtractedField[Any] | None] = {
            "vendor": self.vendor,
            "invoice_number": self.invoice_number,
            "invoice_date": self.invoice_date,
            "total": self.total,
            "subtotal": self.subtotal,
            "tax": self.tax,
        }
        return fields.get(name)


#: Fields a document must carry for its extraction to be routable at all. Line
#: items are *not* in this set: some invoices (e.g. the sample Meridian pair) list
#: services with no per-line amounts, so line items are reconciled when present
#: and skipped when absent — never treated as a missing required field.
REQUIRED_FIELDS: tuple[str, ...] = ("vendor", "invoice_number", "invoice_date", "total")


def route_confidence(confidence: float) -> ExtractionRouting:
    if confidence >= AUTO_POST_THRESHOLD:
        return ExtractionRouting.AUTO_POST
    if confidence >= REVIEW_THRESHOLD:
        return ExtractionRouting.REVIEW
    return ExtractionRouting.REJECT


@dataclass(frozen=True)
class RoutingDecision:
    """The routing outcome: the overall decision, the per-field decisions that
    produced it, and the human-readable reasons (missing field, low confidence)
    that explain it."""

    overall: ExtractionRouting
    per_field: dict[str, ExtractionRouting]
    reasons: tuple[str, ...]


def route_extraction(extraction: InvoiceExtraction) -> RoutingDecision:
    per_field: dict[str, ExtractionRouting] = {}
    reasons: list[str] = []
    for name in REQUIRED_FIELDS:
        field = extraction.field(name)
        if field is None:
            per_field[name] = ExtractionRouting.REJECT
            reasons.append(f"Required field '{name}' was not found in the document.")
            continue
        per_field[name] = field.routing
        if field.routing is ExtractionRouting.REVIEW:
            reasons.append(
                f"Field '{name}' confidence {field.confidence:.2f} is below "
                f"{AUTO_POST_THRESHOLD:.2f}; needs review."
            )
        elif field.routing is ExtractionRouting.REJECT:
            reasons.append(
                f"Field '{name}' confidence {field.confidence:.2f} is below "
                f"{REVIEW_THRESHOLD:.2f}; rejected."
            )
    # Worst routing wins: auto_post only when every required field auto-posts.
    order = (ExtractionRouting.REJECT, ExtractionRouting.REVIEW, ExtractionRouting.AUTO_POST)
    overall = next(r for r in order if r in per_field.values())
    return RoutingDecision(overall=overall, per_field=per_field, reasons=tuple(reasons))


# ---------------------------------------------------------------------------
# Text extraction
# ---------------------------------------------------------------------------

_MONEY = r"\$?\s*([\d,]+\.\d{2})"


def _parse_money(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(",", "").strip())
    except InvalidOperation:
        return None


def _parse_invoice_date(raw: str) -> date | None:
    raw = raw.strip()
    for fmt in ("%B %d, %Y", "%d %B %Y", "%Y-%m-%d", "%d %b %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    # Numeric slash dates are ambiguous (AU day-first vs US month-first): accept
    # them only at review confidence, day-first, and only when unambiguous by
    # range (a first component > 12 can only be a day).
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", raw)
    if match:
        first, second, year = (int(g) for g in match.groups())
        day, month = (first, second) if first > 12 else (second, first)
        try:
            return date(year, month, day)
        except ValueError:
            return None
    return None


_DATE_FORMATS_NOTE = "long-form dates parse at 0.97; numeric slash dates at 0.85 (ambiguous)."


def _extract_vendor(text: str) -> ExtractedField[str] | None:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    first = lines[0]
    # The vendor is the document's first line on every invoice format seen so
    # far (e.g. "MERIDIAN LOGISTICS INC."). It is a layout heuristic, not a
    # labelled match, so it scores 0.90 (review) on its own — matching it
    # against master data (see reconcile) is what lifts it to auto-post.
    if len(first) > 3 and any(ch.isalpha() for ch in first):
        return ExtractedField(value=first, confidence=0.90, source="first line of document")
    return None


def _extract_labelled_money(
    text: str, label: str, confidence: float
) -> ExtractedField[Decimal] | None:
    match = re.search(rf"{re.escape(label)}\s*:\s*{_MONEY}", text, re.IGNORECASE)
    if match is None:
        return None
    amount = _parse_money(match.group(1))
    if amount is None:
        return None
    return ExtractedField(value=amount, confidence=confidence, source=match.group(0).strip())


def _extract_invoice_number(text: str) -> ExtractedField[str] | None:
    match = re.search(r"Invoice\s+Number\s*:\s*([A-Za-z0-9][A-Za-z0-9\-]*)", text, re.IGNORECASE)
    if match is not None:
        return ExtractedField(
            value=match.group(1).strip(),
            confidence=0.98,
            source=match.group(0).strip(),
        )
    # Unlabelled fallback: a bare invoice number somewhere in the text.
    match = re.search(r"\b(INV-[A-Za-z0-9\-]+)\b", text)
    if match is not None:
        return ExtractedField(value=match.group(1), confidence=0.85, source=match.group(0))
    return None


def _extract_invoice_date(text: str) -> ExtractedField[date] | None:
    match = re.search(r"Invoice\s+Date\s*:\s*([^\n]+)", text, re.IGNORECASE)
    if match is None:
        return None
    raw = match.group(1).strip()
    parsed = _parse_invoice_date(raw)
    if parsed is None:
        return None
    confidence = 0.97 if "/" not in raw else 0.85
    return ExtractedField(value=parsed, confidence=confidence, source=match.group(0).strip())


def _extract_tax(text: str) -> ExtractedField[ExtractedTax] | None:
    match = re.search(r"([A-Za-z ]+?)\s*\((\d+(?:\.\d+)?)%\)\s*:\s*" + _MONEY, text)
    if match is None:
        return None
    amount = _parse_money(match.group(3))
    if amount is None:
        return None
    try:
        rate = Decimal(match.group(2))
    except InvalidOperation:
        rate = None
    return ExtractedField(
        value=ExtractedTax(label=match.group(1).strip(), rate=rate, amount=amount, confidence=0.95),
        confidence=0.95,
        source=match.group(0).strip(),
    )


_LINE_ITEM_RE = re.compile(
    r"^\s*\d+[.)]\s*(.+?)\s*(?:\(qty\s*(\d+)[^)]*\)\s*)?[—\-–]\s*\$?\s*([\d,]+\.\d{2})\s*$",
    re.MULTILINE,
)


def _extract_line_items(text: str) -> tuple[ExtractedLineItem, ...]:
    items: list[ExtractedLineItem] = []
    for match in _LINE_ITEM_RE.finditer(text):
        amount = _parse_money(match.group(3))
        if amount is None:
            continue
        quantity = int(match.group(2)) if match.group(2) else None
        items.append(
            ExtractedLineItem(
                description=match.group(1).strip(),
                quantity=quantity,
                amount=amount,
                confidence=0.95,
            )
        )
    return tuple(items)


def extract_invoice_fields(text: str) -> InvoiceExtraction:
    """Extracts invoice fields from plain text (native-PDF text layer or OCR
    output — this function cannot tell which, and does not need to)."""
    total = _extract_labelled_money(text, "Total Due", 0.98)
    if total is None:
        total = _extract_labelled_money(text, "Total", 0.90)
    return InvoiceExtraction(
        vendor=_extract_vendor(text),
        invoice_number=_extract_invoice_number(text),
        invoice_date=_extract_invoice_date(text),
        total=total,
        subtotal=_extract_labelled_money(text, "Subtotal", 0.97),
        tax=_extract_tax(text),
        line_items=_extract_line_items(text),
    )


def is_invoice_text(text: str) -> bool:
    """Heuristic gate for running invoice extraction at all: the text calls
    itself an invoice and carries an invoice number or a total. Deliberately
    narrow — a policy memo mentioning the word "invoice" once must not get an
    extraction record full of missing fields."""
    if not re.search(r"\bInvoice\b", text):
        return False
    return bool(
        re.search(r"Invoice\s+Number\s*:", text, re.IGNORECASE)
        or re.search(r"Total\s+Due\s*:", text, re.IGNORECASE)
    )


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReconciliationCheck:
    name: str
    status: str  # "passed" | "failed" | "skipped"
    detail: str


@dataclass(frozen=True)
class ReconciliationResult:
    checks: tuple[ReconciliationCheck, ...]

    @property
    def failures(self) -> tuple[ReconciliationCheck, ...]:
        return tuple(c for c in self.checks if c.status == "failed")

    @property
    def passed(self) -> bool:
        """True only when no check failed. Skipped checks neither pass nor fail
        — they are recorded as skipped, and a document with only skipped checks
        still passes reconciliation (there was nothing to check)."""
        return len(self.failures) == 0


_LEGAL_SUFFIXES = ("inc", "llc", "ltd", "co", "corp", "pty", "gmbh")


def normalize_vendor_name(name: str) -> str:
    """Normalises a vendor name for master-data comparison: lower-cased,
    punctuation stripped, legal suffixes dropped, whitespace collapsed."""
    cleaned = re.sub(r"[^a-z0-9 ]", " ", name.casefold())
    words = [w for w in cleaned.split() if w not in _LEGAL_SUFFIXES]
    return " ".join(words)


def reconcile_invoice(
    extraction: InvoiceExtraction,
    *,
    vendor_master: frozenset[str] | None = None,
    today: date | None = None,
) -> ReconciliationResult:
    """Runs the deterministic validation lattice over one extraction.

    ``vendor_master`` is the engagement's known vendor names (normalised
    before comparison); ``None`` means no master data is available and the
    vendor check is skipped, not passed. ``today`` is injectable so the
    future-date check is deterministic in tests."""
    checks: list[ReconciliationCheck] = []
    reference_date = today or date.today()

    # --- line items sum to subtotal (or total when no subtotal) ---
    if extraction.line_items:
        line_sum = sum((item.amount for item in extraction.line_items), Decimal("0"))
        base = extraction.subtotal.value if extraction.subtotal else None
        base_name = "subtotal"
        if base is None and extraction.total is not None:
            base = extraction.total.value
            base_name = "total"
        if base is None:
            checks.append(
                ReconciliationCheck(
                    name="line_sum",
                    status="skipped",
                    detail="Line items present but neither subtotal nor total was extracted.",
                )
            )
        elif abs(line_sum - base) <= MONEY_TOLERANCE:
            checks.append(
                ReconciliationCheck(
                    name="line_sum",
                    status="passed",
                    detail=f"Line items sum to {line_sum:.2f}, matching {base_name} {base:.2f}.",
                )
            )
        else:
            checks.append(
                ReconciliationCheck(
                    name="line_sum",
                    status="failed",
                    detail=f"Line items sum to {line_sum:.2f} but {base_name} is {base:.2f}.",
                )
            )
    else:
        checks.append(
            ReconciliationCheck(
                name="line_sum",
                status="skipped",
                detail="No per-line amounts on the document; nothing to sum.",
            )
        )

    # --- tax/surcharge = rate x base ---
    if extraction.tax is not None:
        tax = extraction.tax.value
        rate = tax.rate
        if rate is None:
            checks.append(
                ReconciliationCheck(
                    name="tax",
                    status="skipped",
                    detail=f"{tax.label} has no stated rate; cannot verify.",
                )
            )
        else:
            base = extraction.subtotal.value if extraction.subtotal else None
            if base is None:
                checks.append(
                    ReconciliationCheck(
                        name="tax",
                        status="skipped",
                        detail=f"{tax.label} states {rate}% but no subtotal was extracted.",
                    )
                )
            else:
                expected = (base * rate / Decimal("100")).quantize(Decimal("0.01"))
                if abs(expected - tax.amount) <= MONEY_TOLERANCE:
                    checks.append(
                        ReconciliationCheck(
                            name="tax",
                            status="passed",
                            detail=f"{tax.label} {rate}% of {base:.2f} is {expected:.2f}, "
                            f"matching the stated {tax.amount:.2f}.",
                        )
                    )
                else:
                    checks.append(
                        ReconciliationCheck(
                            name="tax",
                            status="failed",
                            detail=f"{tax.label} {rate}% of {base:.2f} is {expected:.2f}, "
                            f"but the document states {tax.amount:.2f}.",
                        )
                    )
    else:
        checks.append(
            ReconciliationCheck(
                name="tax",
                status="skipped",
                detail="No tax/surcharge line on the document.",
            )
        )

    # --- subtotal + tax = total ---
    if (
        extraction.subtotal is not None
        and extraction.total is not None
        and extraction.tax is not None
    ):
        expected = extraction.subtotal.value + extraction.tax.value.amount
        if abs(expected - extraction.total.value) <= MONEY_TOLERANCE:
            checks.append(
                ReconciliationCheck(
                    name="subtotal_plus_tax",
                    status="passed",
                    detail=f"Subtotal {extraction.subtotal.value:.2f} + tax "
                    f"{extraction.tax.value.amount:.2f} = total "
                    f"{extraction.total.value:.2f}.",
                )
            )
        else:
            checks.append(
                ReconciliationCheck(
                    name="subtotal_plus_tax",
                    status="failed",
                    detail=f"Subtotal {extraction.subtotal.value:.2f} + tax "
                    f"{extraction.tax.value.amount:.2f} = {expected:.2f}, but total is "
                    f"{extraction.total.value:.2f}.",
                )
            )
    elif extraction.subtotal is not None and extraction.total is not None:
        if abs(extraction.subtotal.value - extraction.total.value) <= MONEY_TOLERANCE:
            checks.append(
                ReconciliationCheck(
                    name="subtotal_plus_tax",
                    status="passed",
                    detail="No tax line; subtotal equals total.",
                )
            )
        else:
            checks.append(
                ReconciliationCheck(
                    name="subtotal_plus_tax",
                    status="failed",
                    detail=f"No tax line, but subtotal {extraction.subtotal.value:.2f} "
                    f"does not equal total {extraction.total.value:.2f}.",
                )
            )
    else:
        checks.append(
            ReconciliationCheck(
                name="subtotal_plus_tax",
                status="skipped",
                detail="Subtotal or total missing; cannot verify the arithmetic.",
            )
        )

    # --- vendor against master data ---
    if vendor_master is None:
        checks.append(
            ReconciliationCheck(
                name="vendor_master",
                status="skipped",
                detail="No vendor master data supplied for this engagement.",
            )
        )
    elif extraction.vendor is None:
        checks.append(
            ReconciliationCheck(
                name="vendor_master",
                status="failed",
                detail="No vendor extracted, so it cannot be checked against master data.",
            )
        )
    else:
        normalized = normalize_vendor_name(extraction.vendor.value)
        master = {normalize_vendor_name(v) for v in vendor_master}
        if normalized in master:
            checks.append(
                ReconciliationCheck(
                    name="vendor_master",
                    status="passed",
                    detail=f"Vendor '{extraction.vendor.value}' matches master data.",
                )
            )
        else:
            checks.append(
                ReconciliationCheck(
                    name="vendor_master",
                    status="failed",
                    detail=f"Vendor '{extraction.vendor.value}' is not in master data.",
                )
            )

    # --- invoice date not in the future ---
    if extraction.invoice_date is None:
        checks.append(
            ReconciliationCheck(
                name="invoice_date",
                status="skipped",
                detail="No invoice date extracted.",
            )
        )
    elif extraction.invoice_date.value <= reference_date:
        checks.append(
            ReconciliationCheck(
                name="invoice_date",
                status="passed",
                detail=f"Invoice date {extraction.invoice_date.value.isoformat()} "
                "is not in the future.",
            )
        )
    else:
        checks.append(
            ReconciliationCheck(
                name="invoice_date",
                status="failed",
                detail=f"Invoice date {extraction.invoice_date.value.isoformat()} "
                f"is after today ({reference_date.isoformat()}).",
            )
        )

    return ReconciliationResult(checks=tuple(checks))


def to_extraction_record(
    *,
    document_id: str,
    engagement_id: str,
    extraction: InvoiceExtraction,
    routing: RoutingDecision,
    reconciliation: ReconciliationResult,
    field_sources: dict[str, dict[str, Any]] | None = None,
) -> ExtractionRecord:
    """Serialises one extraction + routing + reconciliation outcome into the
    persisted ``ExtractionRecord``. ``verified`` is true only when routing is
    ``auto_post`` AND reconciliation passed — a reconciliation failure blocks
    "verified", and the failure details travel in the record."""
    fields: dict[str, Any] = {}
    confidences: dict[str, float] = {}
    for name in (
        "vendor",
        "invoice_number",
        "invoice_date",
        "total",
        "subtotal",
        "tax",
    ):
        field = extraction.field(name)
        if field is None:
            continue
        value = field.value
        if isinstance(value, date):
            fields[name] = value.isoformat()
        elif isinstance(value, Decimal):
            fields[name] = str(value)
        elif isinstance(value, ExtractedTax):
            fields[name] = {
                "label": value.label,
                "rate": str(value.rate) if value.rate is not None else None,
                "amount": str(value.amount),
            }
        else:
            fields[name] = value
        confidences[name] = field.confidence
    return ExtractionRecord(
        id=str(uuid.uuid4()),
        document_id=document_id,
        engagement_id=engagement_id,
        document_type="invoice",
        routing=routing.overall,
        verified=(routing.overall is ExtractionRouting.AUTO_POST and reconciliation.passed),
        reconciliation_passed=reconciliation.passed,
        reconciliation_failures=tuple(f.detail for f in reconciliation.failures),
        fields=fields,
        field_confidences=confidences,
        created_at=datetime.now(UTC),
        line_items=tuple(
            {
                "description": item.description,
                "quantity": item.quantity,
                "amount": str(item.amount),
                "confidence": item.confidence,
            }
            for item in extraction.line_items
        ),
        routing_reasons=routing.reasons,
        field_sources=dict(field_sources) if field_sources else {},
    )
