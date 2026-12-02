import re
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import Lock

from PIL import Image, ImageOps
from pypdf import PdfReader

from invoice_decisions import Invoice
from invoice_arithmetic import reconcile
from invoice_normalization import invoice_date, invoice_ref, po_ref


_scan_lock = Lock()


@lru_cache(maxsize=1)
def _engine():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)


def _scan_text(image):
    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((2400, 2400))
    result, _ = _engine()(image)
    boxes = [(box, text.strip(), score) for box, text, score in result or []]
    lines = []
    for box, text, score in boxes:
        if score < 0.85:
            continue
        lines.append(text)
        # OCR reads the supplier and billing columns across the page. Keep
        # the supplier label paired with the value immediately underneath it.
        if text.strip(": ").casefold() in ("supplier", "vendor"):
            x, y = box[0]
            height = max(1, box[3][1] - y)
            below = [(other[0][1], value, confidence) for other, value, confidence in boxes
                     if abs(other[0][0] - x) < 2 * height and
                     height * 0.6 < other[0][1] - y < 4 * height]
            if below:
                _, value, confidence = min(below)
                lines.append(value if confidence >= 0.85 else "")
            else:
                lines.append("")
    return "\n".join(lines)


def _parse(text):
    lines = [line.strip() for line in text.splitlines()]

    def field(labels):
        labels = labels.replace(" ", r"\s*")
        pattern = re.compile(rf"(?:{labels})(?:\s*[:.]\s*(.*)|\s+(.+)|$)", re.I)
        for index, line in enumerate(lines):
            match = pattern.fullmatch(line)
            if match:
                value = (match[1] or match[2] or (lines[index + 1] if index + 1 < len(lines) else "")).strip()
                if re.match(r"(?:invoice\s*date|due\s*date|issue\s*date|po\s*number|bill\s*to)\s*[:.]", value, re.I):
                    return ""
                return value if any(char.isalnum() for char in value) else ""
        return ""

    value = field("invoice total|grand total|total due")
    total = re.fullmatch(r"(₹|Rs\.?|[A-Z]{3})\s*((?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3})(?:\.\d{1,2})?)", value, re.I)
    vendor = field("supplier|vendor")
    if not vendor:
        # Both text and scanned letterheads can put the INVOICE title first.
        # Only consider the leading company line, before addresses or buyer details.
        header = next((line for line in lines if line and line.casefold() != "invoice"), "")
        if (re.fullmatch(r"[^\d:@]{3,100}", header)
                and re.search(r"\b(inc|ltd|llc|corp|company|supplies|services|limited)\b", header, re.I)
                and not re.search(r"\b(bill\s*to|ship\s*to|buyer|customer)\b", header, re.I)):
            vendor = header
    amount = total[2].replace(",", "") if total else ""
    currency = total[1].upper() if total else ""
    if currency in {"₹", "RS", "RS."}:
        currency = "INR"
    arithmetic = reconcile(lines, amount, currency) if total else None
    items = arithmetic.pop("items", []) if arithmetic else []
    number = field(r"tax invoice no\.?|invoice number|invoice no\.?|inv #|bill no\.?")
    po = field(r"purchase order|customer po|order ref|your ref|p\.?o\.? no\.?|po number|po")
    issued = field("issue date|invoice date")
    return Invoice(vendor=vendor, number=invoice_ref(number), issued=invoice_date(issued),
                   currency=currency, total=amount, po=po_ref(po), arithmetic=arithmetic, items=items,
                   raw={"vendor": vendor, "number": number, "po": po, "issued": issued, "total": value})


def read_invoice(source, report=lambda message: None):
    data = Path(source).read_bytes() if isinstance(source, (str, Path)) else source.read()
    if b"%PDF-" not in data[:1024]:
        report("Recognizing text in the uploaded image")
        with _scan_lock, Image.open(BytesIO(data)) as image:
            if image.format not in ("PNG", "JPEG"):
                raise ValueError("Unsupported image type")
            return _parse(_scan_text(image))

    pages = []
    reader = PdfReader(BytesIO(data))
    for index, page in enumerate(reader.pages):
        text = page.extract_text() or ""
        if not text.strip():
            import pypdfium2 as pdfium

            report(f"Recognizing text on scanned page {index + 1}")
            with _scan_lock, pdfium.PdfDocument(data) as document:
                scan = document[index]
                scale = min(2.5, 2400 / max(scan.get_size()))
                bitmap = scan.render(scale=scale)
                text = _scan_text(bitmap.to_pil())
        pages.append(text)
    return _parse("\n".join(pages))
