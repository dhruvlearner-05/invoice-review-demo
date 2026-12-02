"""Reconcile labelled invoice tables using decimal, per-line currency rounding."""

import re
from decimal import Decimal, DecimalException, ROUND_HALF_UP


NUMBER = r"(?:\d[\d,]*(?:\.\d+)?|\.\d+)"
CELL = rf"(?:(?:INR|₹|Rs\.?)\s*)?-?{NUMBER}\s*%?"
HEADER = re.compile(r"\b(?:QTY|QUANTITY)\b.*?\bUNIT\s*(?:PRICE|RATE)\b(.*?)\b(?:AMOUNT|LINE\s*TOTAL)\b", re.I | re.S)
FOOTER = re.compile(r"^(?:sub\s*total|(?:invoice|grand)\s*total|total\s*due|discount|(?:sales\s*)?tax|[sci]?gst|vat)\b", re.I)


def rounded(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def numeric(value):
    return Decimal(re.sub(r"INR|Rs\.?|₹|[% ,]", "", value, flags=re.I))


def adjustment(value, base):
    amount = abs(numeric(value))
    return rounded(base * amount / 100) if "%" in value else amount


def reconcile(lines, total, currency):
    """Return displayable evidence, including an explicit result for incomplete tables."""
    text = "\n".join(lines)
    header = HEADER.search(text)
    if not header:
        partial = re.search(r"\b(?:qty|quantity|unit\s*(?:rate|price))\b", text, re.I)
        return {"state": "review" if partial else "unavailable",
                "detail": "Line-item arithmetic unavailable. Could not read a complete quantity and unit-rate table."}
    try:
        return _reconcile_table(text[header.end():], header[1], total, currency)
    except (ValueError, DecimalException):
        return {"state": "review", "detail": "Line-item table or adjustment is incomplete. Verify against the original invoice."}


def _reconcile_table(body, extra_header, total, currency):
    columns = re.sub(r"[\s%()]", "", extra_header.lower())
    if columns not in ("", "discount", "tax", "discounttax"):
        raise ValueError("Unrecognized table columns")
    fields = ["quantity", "rate"]
    fields += [name for name in ("discount", "tax") if name in columns]
    fields += ["amount"]
    rows = []
    summary = []
    cells = []
    description = []
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        if summary or FOOTER.match(line):
            summary.append(line)
            continue
        # Accept columns on separate lines and rows emitted as one text line.
        suffix = re.search(rf"(?<!\S)((?:{CELL})(?:\s+{CELL})*)$", line, re.I)
        if suffix:
            values = re.findall(CELL, suffix[1], re.I)
            if suffix.start() and len(values) < len(fields):
                description.append(line)
                continue  # e.g. a description ending in a model number
            if suffix.start():
                description.append(line[:suffix.start()].strip())
            cells.extend(v.strip() for v in values)
            if len(cells) == len(fields):
                rows.append({"description": " ".join(description), **dict(zip(fields, cells))})
                description = []
                cells = []
            elif len(cells) > len(fields):
                raise ValueError("Unexpected number of cells")
        elif cells:
            raise ValueError("Interrupted row")
        else:
            description.append(line)
    if cells or not rows:
        raise ValueError("Incomplete table")

    problems = []
    subtotal = Decimal(0)
    for i, row in enumerate(rows, 1):
        base = rounded(numeric(row["quantity"]) * numeric(row["rate"]))
        for name, sign in (("discount", -1), ("tax", 1)):
            if name in row:
                cell = row[name]
                if "%" not in cell and re.search(name + r"\s*\(?%", extra_header, re.I):
                    cell += "%"
                base += sign * adjustment(cell, base)
        subtotal += base
        if base != numeric(row["amount"]):
            problems.append(f"Line {i} calculates to {base:,.2f}; printed {numeric(row['amount']):,.2f}")

    calculated = subtotal
    taxes = Decimal(0)
    for idx, line in enumerate(summary):
        if re.match(r"(?:invoice\s*total|grand\s*total|total\s*due)", line, re.I):
            break
        label = re.match(r"(sub\s*total|discount|sales\s*tax|tax|[sci]?gst|vat)\s*[:(]?\s*", line, re.I)
        if not label:
            if re.fullmatch(CELL, line, re.I):
                continue
            raise ValueError("Unrecognized summary adjustment")
        rest = line[label.end():].strip()
        rate = re.match(rf"({NUMBER}\s*%)\s*\)?\s*[:\-]?\s*", rest)
        token = (rest[rate.end():] if rate else rest).strip("(): ")
        if token.lower() == "exempt":
            token = ""
        following = summary[idx + 1] if idx + 1 < len(summary) else ""
        if not token and re.fullmatch(CELL, following, re.I):
            token = following
        if not rate and not re.fullmatch(CELL, token, re.I):
            raise ValueError("Unreadable adjustment")
        name = label[1].lower()
        if name.replace(" ", "") == "subtotal":
            if numeric(token) != subtotal:
                problems.append("Printed subtotal differs from calculated lines")
            continue
        value = adjustment(rate[1] if rate else token, calculated)
        if rate and token and abs(numeric(token)) != value:
            problems.append(f"Printed {name} differs from calculated {value:,.2f}")
        if name == "discount":
            calculated -= value
        else:
            taxes += value
    calculated = rounded(calculated + taxes)
    stated = numeric(total)
    difference = stated - calculated
    evidence = (f"Calculated total {currency} {calculated:,.2f} · Invoice total {currency} {stated:,.2f}"
                f" · Difference (invoice minus calculated) {currency} {difference:,.2f}")
    items = [{"description": row["description"], "quantity": str(numeric(row["quantity"])),
              "unit_price": str(numeric(row["rate"]))} for row in rows]
    return {"state": "review" if problems or difference else "matched", "items": items,
            "detail": " · ".join([evidence, *problems])}
