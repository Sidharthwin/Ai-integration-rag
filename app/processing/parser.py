"""Turns raw file bytes into headings, paragraphs and tables."""
from __future__ import annotations

import io
import logging
import re
import zipfile
from collections import Counter
from dataclasses import dataclass

import pdfplumber
import pypdf
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.models import Block, ParsedDocument
from app.processing.cleaner import NotText, decode_text, normalize, strip_injection

log = logging.getLogger(__name__)
MAX_UNZIPPED = 300 * 1024 * 1024
MIN_PAGE_CHARS = 20  # fewer than this on a page with an image means it is probably a scan


class ParseError(Exception):
    """The file can't be read. Retrying without changing the file won't help."""


class OcrUnavailable(Exception):
    """The file needs OCR but Tesseract isn't installed. Retried on every sync."""


@dataclass(frozen=True)
class OcrOptions:
    languages: str = "eng"
    max_pages: int = 30
    command: str = ""


def parse(data: bytes, kind: str, ocr: OcrOptions = OcrOptions()) -> ParsedDocument:
    if not data.strip():
        raise ParseError("the file is empty")
    if kind == "pdf":
        doc = _parse_pdf(data, ocr)
    elif kind in ("docx", "gdoc"):
        doc = _parse_docx(data)
    elif kind == "text":
        doc = _parse_text(data)
    else:
        raise ParseError(f"unsupported file type: {kind}")
    return _clean(doc)


def _clean(doc: ParsedDocument) -> ParsedDocument:
    removed = 0
    blocks: list[Block] = []
    for block in doc.blocks:
        if block.kind == "table":
            rows = []
            for row in block.rows:
                cells = [normalize(c).replace("\n", " ") for c in row]
                _, hits = strip_injection(" ".join(cells))
                removed += hits
                if not hits and any(cells):
                    rows.append(cells)
            if rows:
                blocks.append(Block("table", rows=rows, page=block.page))
            continue
        text, hits = strip_injection(normalize(block.text))
        removed += hits
        if text:
            blocks.append(Block(block.kind, text, page=block.page))
    title, hits = strip_injection(normalize(doc.title).replace("\n", " "))
    if removed or hits:
        doc.warnings.append(
            f"removed {max(removed, hits)} passage(s) that looked like instructions to an AI (possible prompt injection)"
        )
    if not any(b.kind != "heading" for b in blocks):
        raise ParseError("no readable text was found in the file")
    return ParsedDocument(title[:150], blocks, doc.warnings)


# ---- plain text --------------------------------------------------------


def _parse_text(data: bytes) -> ParsedDocument:
    try:
        text = normalize(decode_text(data))
    except NotText as exc:
        raise ParseError(str(exc)) from exc
    blocks: list[Block] = []
    title = ""
    for paragraph in re.split(r"\n\s*\n", text):
        lines: list[str] = []
        for line in paragraph.split("\n"):
            markdown = re.match(r"#{1,6}\s+(.+)", line)
            if markdown:
                if lines:
                    blocks.append(Block("text", "\n".join(lines)))
                    lines = []
                blocks.append(Block("heading", markdown.group(1).strip()))
                title = title or markdown.group(1).strip()
            else:
                lines.append(line)
        if lines:
            blocks.append(Block("text", "\n".join(lines)))
    if not title:
        first = text.split("\n", 1)[0].strip()
        title = first if len(first) <= 100 else ""
    return ParsedDocument(title, blocks)


# ---- DOCX and exported Google Docs -------------------------------------


def _parse_docx(data: bytes) -> ParsedDocument:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > MAX_UNZIPPED:
                raise ParseError("the document is too large once unpacked")
        document = Document(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        if data.startswith(b"\xd0\xcf\x11\xe0"):
            raise ParseError("the document is password protected or in the old .doc format") from exc
        raise ParseError("the document is corrupt or not a real .docx file") from exc
    except (KeyError, ValueError, SyntaxError) as exc:  # SyntaxError: malformed XML
        raise ParseError("the document is corrupt or not a real .docx file") from exc

    title, blocks = "", []
    for item in document.iter_inner_content():
        if isinstance(item, Paragraph):
            text = item.text.strip()
            if not text:
                continue
            style = (item.style.name or "") if item.style is not None else ""
            if style == "Title":
                title = title or text
                blocks.append(Block("heading", text))
            elif style.startswith("Heading"):
                blocks.append(Block("heading", text))
            else:
                blocks.append(Block("text", text))
        elif isinstance(item, Table):
            rows = [[cell.text for cell in row.cells] for row in item.rows]
            if rows:
                blocks.append(Block("table", rows=rows))
    if not title and blocks and blocks[0].kind == "heading":
        title = blocks[0].text
    return ParsedDocument(title, blocks)


# ---- PDF ---------------------------------------------------------------


@dataclass
class _Line:
    text: str
    size: float
    bold: bool
    top: float
    page_height: float
    margin: bool = False


def _parse_pdf(data: bytes, ocr: OcrOptions) -> ParsedDocument:
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ParseError("the PDF is password protected")
        page_count = len(reader.pages)
    except ParseError:
        raise
    except Exception as exc:  # pypdf raises many types on damaged files
        raise ParseError("the PDF is corrupt and can't be opened") from exc
    if not page_count:
        raise ParseError("the PDF has no pages")

    pages: list[list] = []  # per page: _Line or Block (table), in reading order
    scans: list[int] = []
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for number, page in enumerate(pdf.pages):
                items = _page_items(page)
                pages.append(items)
                chars = sum(len(i.text) if isinstance(i, _Line) else 50 for i in items)
                if chars < MIN_PAGE_CHARS and page.images:
                    scans.append(number)
                page.close()
    except Exception as exc:
        raise ParseError("the PDF is damaged and its text can't be read") from exc

    warnings: list[str] = []
    ocr_text: dict[int, str] = {}
    if scans:
        has_text = any(items for n, items in enumerate(pages) if n not in scans)
        try:
            ocr_text = _ocr(data, scans[: ocr.max_pages], ocr)
            warnings.append(f"read {len(ocr_text)} scanned page(s) with OCR")
            if len(scans) > ocr.max_pages:
                warnings.append(f"{len(scans) - ocr.max_pages} scanned page(s) not read (OCR_MAX_PAGES)")
        except OcrUnavailable:
            if not has_text:
                raise
            warnings.append(f"{len(scans)} scanned page(s) not read because Tesseract isn't installed")

    return _assemble_pdf(pages, ocr_text, warnings)


def _page_items(page) -> list:
    tables = page.find_tables()
    boxes = [t.bbox for t in tables]

    def outside(obj) -> bool:
        x, y = (obj["x0"] + obj["x1"]) / 2, (obj["top"] + obj["bottom"]) / 2
        return not any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in boxes)

    body = page.filter(lambda o: o["object_type"] != "char" or outside(o)) if boxes else page
    items: list = []
    for line in body.extract_text_lines(return_chars=True):
        text = line["text"].strip()
        if not text:
            continue
        chars = [c for c in line["chars"] if c["text"].strip()] or line["chars"]
        items.append(
            _Line(
                text=text,
                size=round(Counter(round(c["size"], 1) for c in chars).most_common(1)[0][0], 1),
                bold=sum("bold" in c["fontname"].lower() for c in chars) > len(chars) / 2,
                top=line["top"],
                page_height=page.height,
                margin=line["bottom"] < page.height * 0.09 or line["top"] > page.height * 0.91,
            )
        )
    placed = [(i.top, i) for i in items]
    for table in tables:
        rows = [[(c or "").replace("\n", " ") for c in row] for row in table.extract()]
        if rows:
            placed.append((table.bbox[1], Block("table", rows=rows)))
    placed.sort(key=lambda pair: pair[0])
    return [item for _, item in placed]


def _assemble_pdf(pages: list[list], ocr_text: dict[int, str], warnings: list[str]) -> ParsedDocument:
    lines = [i for page in pages for i in page if isinstance(i, _Line)]
    sizes = Counter()
    # Margin text is left out: on a page that is mostly a table it can outweigh the body.
    for line in [i for i in lines if not i.margin] or lines:
        sizes[line.size] += len(line.text)
    body_size = sizes.most_common(1)[0][0] if sizes else 0

    # Running headers and footers: margin text that repeats, is a page number, or is small print.
    seen = Counter(
        key for page in pages for key in {_template(i.text) for i in page if isinstance(i, _Line) and i.margin}
    )

    def boilerplate(line: _Line) -> bool:
        if not line.margin:
            return False
        repeated = len(pages) > 1 and seen[_template(line.text)] >= max(2, len(pages) * 0.6)
        numbered = re.fullmatch(r"(?:page\s*)?\d+(?:\s*(?:of|/)\s*\d+)?", line.text, re.IGNORECASE)
        return repeated or bool(numbered) or line.size < body_size - 0.5

    title, title_size = "", 0.0
    blocks: list[Block] = []
    open_table: Block | None = None  # a table that may continue on the next page
    for number, page in enumerate(pages, start=1):
        if number - 1 in ocr_text:
            text = ocr_text[number - 1]
            if not title and not blocks and text:
                title = text.split("\n", 1)[0][:100]
            blocks.append(Block("text", text, page=number))
            continue
        paragraph: list[str] = []

        def flush() -> None:
            if paragraph:
                blocks.append(Block("text", "\n".join(paragraph), page=number))
                paragraph.clear()

        for item in page:
            if isinstance(item, Block):
                flush()
                if open_table and len(item.rows[0]) == len(open_table.rows[0]):
                    if item.rows[0] != open_table.rows[0]:
                        item.rows.insert(0, open_table.rows[0])  # header isn't repeated
                item.page = number
                blocks.append(item)
                open_table = item
                continue
            if boilerplate(item):
                continue
            open_table = None
            heading = (
                len(item.text) <= 120
                and not item.text.endswith((".", ",", ";"))
                and (item.size > body_size * 1.08 or item.bold)
            )
            if heading:
                flush()
                blocks.append(Block("heading", item.text, page=number))
                if item.size > title_size and number == 1:
                    title, title_size = item.text, item.size
            else:
                _append_line(paragraph, item.text)
        flush()
    return ParsedDocument(title, blocks, warnings)


def _template(text: str) -> str:
    return re.sub(r"\d+", "#", text).casefold()


def _append_line(paragraph: list[str], line: str) -> None:
    """Undo line wrapping, but keep list items and finished sentences on their own lines."""
    starts_item = re.match(r"(?:[-•*▪●]|\(?\d{1,3}[.)]|\(?[a-zA-Z][.)])\s", line)
    if paragraph and not starts_item and not re.search(r"[.!?:;]$", paragraph[-1]):
        if re.search(r"[a-z]-$", paragraph[-1]) and line[:1].islower():
            paragraph[-1] = paragraph[-1][:-1] + line
        else:
            paragraph[-1] += " " + line
    else:
        paragraph.append(line)


def _ocr(data: bytes, page_numbers: list[int], options: OcrOptions) -> dict[int, str]:
    import pypdfium2
    import pytesseract

    if options.max_pages == 0:
        raise ParseError("this is a scanned PDF and OCR is turned off (OCR_MAX_PAGES=0)")
    if options.command:
        pytesseract.pytesseract.tesseract_cmd = options.command
    result = {}
    pdf = pypdfium2.PdfDocument(data)
    try:
        for number in page_numbers:
            page = pdf[number]
            # 200 dpi, reduced for huge pages so the image stays a sane size.
            scale = min(200 / 72, 4000 / max(page.get_size()))
            image = page.render(scale=scale).to_pil()
            text = pytesseract.image_to_string(image, lang=options.languages, timeout=120)
            result[number] = re.sub(r"\n\s*\n", "\n", text).strip()
    except pytesseract.TesseractNotFoundError as exc:
        raise OcrUnavailable("this is a scanned PDF and Tesseract OCR isn't installed") from exc
    except pytesseract.TesseractError as exc:
        raise OcrUnavailable(f"OCR failed: {exc.message}") from exc
    finally:
        pdf.close()
    return result
