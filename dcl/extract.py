"""
extract.py - turn raw HTTP body bytes into plain text we can classify.

SSLO hands the ICAP server the decrypted HTTP request. An upload usually
arrives one of two ways:
  * multipart/form-data  (a browser form or `curl -F file=@doc.pdf`)
  * a raw body           (`curl -T doc.pdf` / HTTP PUT, WebDAV)

For each file we detect its type and pull out text:
  .txt .md .csv .log .json .xml .html -> decode as text
  .docx                               -> python-docx (body, tables, headers, footers)
  .pdf                                -> pypdf text; images inside get OCR'd
  .png .jpg .jpeg .tif .bmp .gif      -> Tesseract OCR (scans, screenshots)
"""

import gzip
import io
from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import default as email_policy

TEXT_EXT = {".txt", ".md", ".csv", ".log", ".json", ".xml", ".html", ".htm", ".yaml", ".yml"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif"}


@dataclass
class ExtractedFile:
    filename: str
    data: bytes
    text: str
    method: str          # how text was obtained: text / docx / pdf / pdf+ocr / ocr / none
    error: str | None = None


# ---------------------------------------------------------------------- #
# Step 1: split the HTTP body into individual files
# ---------------------------------------------------------------------- #
def split_body(body, content_type, url_path="", content_encoding=""):
    """Return a list of (filename, bytes, part_content_type)."""
    if content_encoding.lower() == "gzip":
        body = gzip.decompress(body)

    content_type = content_type or ""
    if content_type.lower().startswith("multipart/"):
        # The email package understands MIME multipart, which is exactly
        # what multipart/form-data is. We fake a tiny header block for it.
        msg = BytesParser(policy=email_policy).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body
        )
        files = []
        for part in msg.iter_parts():
            filename = part.get_filename()
            payload = part.get_payload(decode=True) or b""
            if filename:  # only real file fields, not plain form fields
                files.append((filename, payload, part.get_content_type()))
        return files

    # Raw body: take the file name from the URL, e.g. PUT /files/report.pdf
    name = url_path.rstrip("/").split("/")[-1] or "upload.bin"
    return [(name, body, content_type)]


# ---------------------------------------------------------------------- #
# Step 2: get text out of each file
# ---------------------------------------------------------------------- #
def _ext(filename):
    dot = filename.rfind(".")
    return filename[dot:].lower() if dot >= 0 else ""


def _sniff(data):
    """Guess file type from the first bytes ("magic numbers")."""
    if data.startswith(b"%PDF"):
        return ".pdf"
    if data.startswith(b"PK\x03\x04") and b"word/" in data[:4000]:
        return ".docx"
    if data.startswith(b"\x89PNG"):
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    return None


def _ocr_image_bytes(data):
    """Run Tesseract OCR on image bytes and return the text."""
    from PIL import Image
    import pytesseract

    image = Image.open(io.BytesIO(data))
    return pytesseract.image_to_string(image)


def _docx_text(data):
    """Read every place a .docx can hold words, including headers/footers,
    because classification banners usually live in the header and footer."""
    import docx

    d = docx.Document(io.BytesIO(data))
    lines = []
    for section in d.sections:
        lines += [p.text for p in section.header.paragraphs]
    lines += [p.text for p in d.paragraphs]
    for table in d.tables:
        for row in table.rows:
            lines.append(" | ".join(cell.text for cell in row.cells))
    for section in d.sections:
        lines += [p.text for p in section.footer.paragraphs]
    return "\n".join(lines)


def _pdf_text(data, ocr_images=True):
    """Text from each PDF page. Scanned pages have no text layer, so we also
    OCR any images embedded in the page."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    parts, used_ocr = [], False
    for page in reader.pages:
        page_text = page.extract_text() or ""
        parts.append(page_text)
        if ocr_images and len(page_text.strip()) < 20:
            for img in page.images:  # embedded images (e.g. a scanned page)
                parts.append(_ocr_image_bytes(img.data))
                used_ocr = True
    return "\n".join(parts), ("pdf+ocr" if used_ocr else "pdf")


def extract_text(filename, data, ocr=True):
    """Return an ExtractedFile for one file. Never raises: errors are recorded
    so the policy can decide (fail open or closed)."""
    ext = _ext(filename)
    if ext not in TEXT_EXT | IMAGE_EXT | {".pdf", ".docx"}:
        ext = _sniff(data) or ext
    try:
        if ext == ".docx":
            return ExtractedFile(filename, data, _docx_text(data), "docx")
        if ext == ".pdf":
            text, method = _pdf_text(data, ocr_images=ocr)
            return ExtractedFile(filename, data, text, method)
        if ext in IMAGE_EXT:
            if not ocr:
                return ExtractedFile(filename, data, "", "none", "ocr disabled")
            return ExtractedFile(filename, data, _ocr_image_bytes(data), "ocr")
        # Default: try to read it as text.
        return ExtractedFile(filename, data, data.decode("utf-8", errors="replace"), "text")
    except Exception as exc:  # corrupt file, missing tesseract, etc.
        return ExtractedFile(filename, data, "", "none", f"{type(exc).__name__}: {exc}")
