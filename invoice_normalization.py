"""Conservative comparison keys for invoice references and procurement records."""

import re
from datetime import date, datetime


def clean_reference(value):
    return re.sub(r"^(?:(?:NO\.?|REF)\s*[:#]\s*|NO\.\s*|#\s*)+", "", value.strip().upper())


def invoice_ref(value):
    return re.sub(r"[-/_.\s]+", "-", clean_reference(value)).strip("-")


def po_ref(value):
    value = re.sub(r"^P\s*\.\s*O\.?", "PO", clean_reference(value))
    value = invoice_ref(value)
    parts = re.findall(r"[A-Z]+|\d+|[^A-Z\d-]+", value)
    return "-".join((part.lstrip("0") or "0") if part.isdigit() else part for part in parts)


def vendor_ref(value):
    words = re.sub(r"[^\w]+", " ", value.casefold()).strip()
    return re.sub(r"\s+(?:pvt ltd|private limited|llc|l l c)$", "", words)


def invoice_date(value):
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y"):
            try:
                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                continue
        return value


def one_edit(a, b):
    if len(a) > len(b):
        a, b = b, a
    if len(b) - len(a) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    i = next((i for i in range(len(a)) if a[i] != b[i]), len(a))
    return a[i:] == b[i + 1:]


def possible_po(raw, master):
    # OCR substitutions are only suggestions and only in an otherwise numeric suffix.
    compact = re.sub(r"[-/_.\s]", "", clean_reference(raw))
    numeric = re.fullmatch(r"(PO)([0-9OIL]+)", compact)
    if numeric and re.search(r"\d", numeric[2]):
        corrected = numeric[2].translate(str.maketrans("OIL", "011"))
        if po_ref("PO" + corrected) == po_ref(master):
            return True
    return one_edit(po_ref(raw), po_ref(master))
