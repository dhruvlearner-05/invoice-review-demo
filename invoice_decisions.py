"""Invoice decisions for the Cedar Works INR purchase-order dataset."""

import json
import sqlite3
from contextlib import contextmanager
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from difflib import get_close_matches
from invoice_normalization import invoice_ref, po_ref, possible_po, vendor_ref


@dataclass(frozen=True)
class Invoice:
    vendor: str
    number: str
    issued: str
    currency: str
    total: str
    po: str = ""
    arithmetic: dict | None = None
    items: list | None = None
    raw: dict | None = None


def paise(value):
    amount = Decimal(value)
    if not amount.is_finite() or not 0 < amount <= Decimal("92233720368547758.07"):
        raise ValueError("Amount outside supported range")
    cents = amount * 100
    if cents != cents.to_integral_value():
        raise ValueError("Amount has fractional paise")
    return int(cents)


def money(cents):
    return f"INR {Decimal(cents) / 100:,.2f}"


def key(value):
    return " ".join(value.casefold().split())


REVIEW_SCHEMA = """CREATE TABLE IF NOT EXISTS manual_reviews (
    parent_id BIGINT PRIMARY KEY REFERENCES runs(id),
    result_id BIGINT UNIQUE NOT NULL REFERENCES runs(id)
)"""
ACTIVITY_SCHEMA = """CREATE TABLE IF NOT EXISTS run_activity (
    run_id BIGINT PRIMARY KEY REFERENCES runs(id), events TEXT NOT NULL
)"""
PDF_SCHEMA = """CREATE TABLE IF NOT EXISTS original_pdfs (
    run_id BIGINT PRIMARY KEY REFERENCES runs(id), contents BYTEA NOT NULL
)"""


def open_ledger(path=":memory:"):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
            source TEXT NOT NULL, fields TEXT NOT NULL,
            vendor TEXT NOT NULL, number TEXT NOT NULL, po TEXT, amount INTEGER,
            status TEXT NOT NULL, reason TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS approved_invoice
            ON runs(vendor, number) WHERE status = 'approved';
    """)
    db.execute(REVIEW_SCHEMA)
    db.execute(ACTIVITY_SCHEMA)
    db.execute(PDF_SCHEMA)
    return db


def open_postgres(url):
    import psycopg

    db = psycopg.connect(url, autocommit=True, connect_timeout=10)
    try:
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(74591021)")
            db.execute("""CREATE TABLE IF NOT EXISTS runs (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                created TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                source TEXT NOT NULL, fields TEXT NOT NULL, vendor TEXT NOT NULL,
                number TEXT NOT NULL, po TEXT, amount BIGINT,
                status TEXT NOT NULL, reason TEXT NOT NULL
            )""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS approved_invoice
                ON runs(vendor, number) WHERE status = 'approved'""")
            db.execute(REVIEW_SCHEMA)
            db.execute(ACTIVITY_SCHEMA)
            db.execute(PDF_SCHEMA)
    except Exception:
        db.close()
        raise
    return db


def execute_params(db, sql, params):
    if not isinstance(db, sqlite3.Connection):
        sql = sql.replace("?", "%s")
    return db.execute(sql, params)


def remaining(db, order):
    spent, = execute_params(db,
        "SELECT COALESCE(SUM(amount), 0) FROM runs WHERE po=? AND status='approved'",
        (order["po_number"],),
    ).fetchone()
    # PostgreSQL returns SUM(bigint) as Decimal. Both operands are whole paise.
    return paise(order["total_inr"]) - int(spent)


def item_key(description):
    # OCR sometimes drops spaces within item descriptions.
    return "".join(description.casefold().split())


def compare_po_items(db, order, invoice):
    ordered = {}
    for line in order.get("items", []):
        name = item_key(line["description"])
        if name in ordered:
            return False, f"Ambiguous PO lines for {line['description']}"
        ordered[name] = line
    if not ordered or not invoice.items:
        return False, "Item detail unavailable on the invoice or purchase order"

    billed = Counter()
    prior = execute_params(db, "SELECT fields FROM runs WHERE po=? AND status='approved'", (order["po_number"],))
    for (fields,) in prior:
        items = json.loads(fields).get("items")
        if not items:
            return False, "An earlier approval has no item quantities. Reconcile the remaining PO units."
        for line in items:
            billed[item_key(line["description"])] += Decimal(line["quantity"])

    requested = Counter()
    details, issues = [], []
    for line in invoice.items:
        name = item_key(line["description"])
        if name not in ordered:
            issues.append(f"Unmatched invoice item: {line['description'] or '(missing description)'}")
            continue
        quantity = Decimal(line["quantity"])
        requested[name] += quantity
        if quantity <= 0:
            issues.append(f"{line['description']}: quantity must be positive")
        rate, expected = Decimal(line["unit_price"]), Decimal(ordered[name]["unit_price"])
        detail = f"{ordered[name]['description']}: unit price {invoice.currency} {rate:,.2f}, PO {expected:,.2f}"
        (details if rate == expected else issues).append(detail)

    for name, qty in requested.items():
        line = ordered[name]
        available = Decimal(line["quantity"]) - billed[name]
        detail = f"{line['description']}: invoiced {qty} units, remaining {available} before this invoice"
        if qty > available:
            issues.append(f"{detail} · Excess quantity: {qty - available}")
        else:
            details.append(f"{detail} · {available - qty} units left if approved")
    return not issues, " · ".join(issues or details)


def evaluate(db, orders, invoice, report=lambda message: None):
    if invoice.raw is not None:
        values = {"vendor": vendor_ref(invoice.vendor), "number": invoice.number, "po": invoice.po,
                  "issued": invoice.issued, "total": f"{invoice.currency} {invoice.total}".strip()}
        labels = {"vendor": "Vendor", "number": "Invoice", "po": "PO", "issued": "Date (day-first)", "total": "Total"}
        report("Normalized fields · " + "\n".join(
            f"{labels[k]}: {invoice.raw[k]} → {value}" for k, value in values.items() if invoice.raw.get(k)))
    required = {"vendor": invoice.vendor, "invoice number": invoice.number,
                "issue date": invoice.issued, "currency": invoice.currency,
                "invoice total": invoice.total}
    missing = [name for name, value in required.items() if not value.strip()]
    if missing:
        return "review", "Missing " + ", ".join(missing), None
    try:
        billed = date.fromisoformat(invoice.issued)
    except ValueError:
        return "review", "Invalid issue date", None
    try:
        amount = paise(invoice.total)
    except (ValueError, InvalidOperation):
        return "review", "Expected a positive total in whole paise", None

    report(f"Required fields validated · {money(amount)}")
    arithmetic = invoice.arithmetic or {"state": "unavailable", "detail": "Line-item arithmetic unavailable for this record."}
    if arithmetic["state"] == "review":
        return "review", arithmetic["detail"], amount
    report(f"Invoice arithmetic · {arithmetic['detail']}")
    vendor_orders = [o for o in orders if vendor_ref(o["vendor"]) == vendor_ref(invoice.vendor)]
    names = sorted({o["vendor"] for o in vendor_orders})
    if len(names) > 1:
        return "review", "Ambiguous vendor. Candidates: " + ", ".join(names), amount
    if not vendor_orders:
        vendors = {vendor_ref(o["vendor"]): o["vendor"] for o in orders}
        close = get_close_matches(vendor_ref(invoice.vendor), vendors, cutoff=0.85)
        hint = ". Possible vendor: " + ", ".join(vendors[k] for k in close) if close else ""
        return "review", "Vendor absent from procurement records" + hint, amount
    report(f"Vendor matched · Exact normalized match: {names[0]}")
    # Also canonicalize historical keys, which were written before normalization.
    for prior, vendor, number in db.execute("SELECT id, vendor, number FROM runs WHERE status='approved' ORDER BY id"):
        if vendor_ref(vendor) == vendor_ref(invoice.vendor) and invoice_ref(number) == invoice_ref(invoice.number):
            return "duplicate", f"Previously approved in run {prior} · Exact normalized invoice match", amount

    report(f"Duplicate check passed · {invoice.number}")
    eligible = [o for o in vendor_orders if o["status"] == "open"
                and o["currency"] == invoice.currency == "INR"]
    if not invoice.po:
        candidates = [o["po_number"] for o in eligible if remaining(db, o) >= amount]
        return "review", "Missing PO. Open candidates: " + (", ".join(candidates) or "none"), amount
    exact = [o for o in eligible if po_ref(o["po_number"]) == po_ref(invoice.po)]
    if len(exact) != 1:
        raw = (invoice.raw or {}).get("po", invoice.po)
        candidates = exact or [o for o in eligible if possible_po(raw, o["po_number"])]
        method = "Ambiguous normalized" if exact else "Fuzzy"
        if not candidates:
            candidates = [o for o in eligible if remaining(db, o) >= amount]
            method = "Vendor and amount"
        refs = ", ".join(o["po_number"] for o in candidates) or "none; request clarification"
        return "review", f"Unconfirmed PO '{raw}'. {method} candidates: {refs}", amount
    order = exact[0]
    evidence = f"Exact normalized match: {order['po_number']}"
    if order.get("valid_until"):
        try:
            expiry = date.fromisoformat(order["valid_until"])
        except (TypeError, ValueError):
            return "review", f"Verify the expiry date recorded for {invoice.po}", amount
        evidence += f" · Invoice dated {billed:%d %b %Y} · PO valid through {expiry:%d %b %Y}"
        if billed > expiry:
            return "review", f"Expired PO: {evidence}", amount
    if order.get("issue_date"):
        try:
            issued = date.fromisoformat(order["issue_date"])
        except (TypeError, ValueError):
            return "review", f"Verify the issue date recorded for {invoice.po}", amount
        if issued.year - (issued.month < 4) < billed.year - (billed.month < 4):
            evidence += " · PO issued in a prior financial year"
    report(f"Open purchase order matched · {evidence}")
    balance = remaining(db, order)
    matched, detail = compare_po_items(db, order, invoice)
    if not matched:
        if amount > balance:
            detail += f" · Exceeds {money(balance)} available by {money(amount - balance)}"
        return "review", "PO item check: " + detail, amount
    report("PO items matched · " + detail)
    report(f"Available before this invoice · {money(balance)}")
    if amount > balance:
        return "review", f"Exceeds {money(balance)} available by {money(amount - balance)}", amount
    return "approved", f"{invoice.po} balance: {money(balance)} -> {money(balance - amount)}", amount


@contextmanager
def ledger_write(db):
    # Reserve the write transaction before reading balances or checking duplicates.
    local = isinstance(db, sqlite3.Connection)
    with db if local else db.transaction():
        db.execute("BEGIN IMMEDIATE" if local else "LOCK TABLE runs IN SHARE ROW EXCLUSIVE MODE")
        yield


def record_decision(db, orders, invoice, source, report=lambda message: None, read_events=()):
    events = list(read_events)
    def record(message):
        events.append(message)
        report(message)

    record(f"Input · {source or 'Invoice'}")
    status, reason, amount = evaluate(db, orders, invoice, record)
    record(f"Decision · {status.capitalize()} · {reason}")
    matched_refs = [o["po_number"] for o in orders if po_ref(o["po_number"]) == po_ref(invoice.po)
                    and vendor_ref(o["vendor"]) == vendor_ref(invoice.vendor)
                    and o["status"] == "open" and o["currency"] == invoice.currency]
    ledger_po = matched_refs[0] if len(matched_refs) == 1 else invoice.po
    cursor = execute_params(db,
        """INSERT INTO runs(source, fields, vendor, number, po, amount, status, reason)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id""",
        (source, json.dumps(asdict(invoice)), key(invoice.vendor), key(invoice.number),
         ledger_po, amount, status, reason),
    )
    run = cursor.fetchone()[0]
    execute_params(db, "INSERT INTO run_activity VALUES (?, ?)", (run, json.dumps(events)))
    return run, status, reason


def decide(db, orders, invoice, source="", report=lambda message: None, pdf=None, read_events=()):
    with ledger_write(db):
        result = record_decision(db, orders, invoice, source, report, read_events)
        if pdf is not None:
            execute_params(db, "INSERT INTO original_pdfs VALUES (?, ?)", (result[0], pdf))
        return result


def original_pdf(db, run):
    row = execute_params(db, "SELECT contents FROM original_pdfs WHERE run_id=?", (run,)).fetchone()
    return bytes(row[0]) if row else None


def submit_review(db, orders, parent_id, *, reviewer_reason, reject=False):
    reviewer_reason = reviewer_reason.strip()
    if not reviewer_reason:
        raise ValueError("Enter a reason for your decision.")
    with ledger_write(db):
        row = execute_params(db, """SELECT fields, source FROM runs
            WHERE id=? AND status='review' AND NOT EXISTS
            (SELECT 1 FROM manual_reviews WHERE parent_id=runs.id)""", (parent_id,)).fetchone()
        if not row:
            raise ValueError("This run is no longer in the review queue.")
        original = Invoice(**json.loads(row[0]))
        status = "rejected" if reject else "approved"
        if reject:
            reason = "Reviewer rejected the held invoice."
            amount = None
        else:
            checked, detail, amount = evaluate(db, orders, original)
            if checked == "approved":
                reason = "Reviewer approved. " + detail
            elif detail.startswith("Missing PO."):
                reason = "Reviewer approved as an exception. Amount is unallocated pending PO reconciliation."
            elif detail.startswith("Exceeds "):
                reason = "Reviewer approved the PO overage. " + detail
            elif detail.startswith("PO item check:"):
                reason = "Reviewer approved a PO item exception. " + detail
            else:
                raise ValueError("Approval blocked. " + detail)
        reason = f"{reason} Reviewer reason: {reviewer_reason}"
        run = execute_params(db, """INSERT INTO runs(source, fields, vendor, number, po, amount, status, reason)
            SELECT source, fields, vendor, number, po, COALESCE(?, amount), ?, ? FROM runs WHERE id=?
            RETURNING id""", (amount, status, reason, parent_id)).fetchone()[0]
        result = run, status, reason
        execute_params(db, "INSERT INTO manual_reviews(parent_id, result_id) VALUES (?, ?)",
                       (parent_id, result[0]))
        return result


def reset_demo(db):
    if not isinstance(db, sqlite3.Connection):
        with db.transaction():
            db.execute("TRUNCATE TABLE runs, original_pdfs, run_activity, manual_reviews RESTART IDENTITY")
        return
    with ledger_write(db):
        db.execute("DELETE FROM original_pdfs")
        db.execute("DELETE FROM run_activity")
        db.execute("DELETE FROM manual_reviews")
        db.execute("DELETE FROM runs")
