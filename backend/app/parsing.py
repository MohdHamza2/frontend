"""Document parsing: bytes -> ordered Elements with page / section / kind preserved.

PDF (text layer, OCR fallback for scanned pages), DOCX, PPTX, XLSX, CSV, HTML, Markdown/TXT, source code, images.
"""
import csv
import importlib.util
import io
import re
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache

from . import providers
from .config import settings

# Limits for hostile files (decompression bombs, bogus sheet dimensions, giant pages). Exceeding one fails the job, it never retries.
MAX_UNZIPPED = 400 * 1024 * 1024
MAX_PIXELS = 60_000_000
MAX_SHEET_CELLS, MAX_SHEET_COLS = 1_000_000, 1024


def _check_zip(data: bytes):
    import zipfile
    try:
        infos = zipfile.ZipFile(io.BytesIO(data)).infolist()
    except zipfile.BadZipFile:
        raise ValueError("The file is not a valid Office document")
    if len(infos) > 20000 or sum(i.file_size for i in infos) > MAX_UNZIPPED:
        raise ValueError(f"The document expands to more than {MAX_UNZIPPED // 2**20} MB and was refused")


def _check_image(data: bytes):
    from PIL import Image
    try:
        # header only, nothing is decoded yet; formats: Pillow's other decoders are never offered uploaded bytes
        w, h = Image.open(io.BytesIO(data), formats=IMAGE_FORMATS).size
    except Image.DecompressionBombError:  # Pillow's own hard limit, far above ours
        w = h = MAX_PIXELS
    except Exception:
        raise ValueError("The image could not be read")
    if w * h > MAX_PIXELS:
        raise ValueError(f"The image is above the {MAX_PIXELS // 10**6} megapixel limit")


def _render(page, scale: float):
    w, h = page.get_size()  # points; a huge MediaBox must not become a huge bitmap
    return page.render(scale=min(scale, (MAX_PIXELS / max(w * h, 1)) ** 0.5)).to_pil()

CODE_EXT = {"py", "js", "ts", "tsx", "jsx", "java", "go", "rs", "c", "cpp", "h", "cs", "rb", "php", "sql", "sh", "yaml", "yml", "json"}
IMAGE_EXT = {"png", "jpg", "jpeg", "webp", "bmp", "tiff"}
IMAGE_FORMATS = ["PNG", "JPEG", "WEBP", "BMP", "TIFF", "GIF", "MPO"]  # the above plus what office files embed
MEDIA_TYPES = {"mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4", "ogg": "audio/ogg", "flac": "audio/flac",
               "mp4": "video/mp4", "webm": "video/webm", "mov": "video/quicktime", "mkv": "video/x-matroska"}


def can_transcribe() -> bool:
    return bool(settings.transcribe_model) and importlib.util.find_spec("faster_whisper") is not None


MEDIA_EXT = set(MEDIA_TYPES) if can_transcribe() else set()  # offered only where the transcription package is installed
SUPPORTED = {"pdf", "docx", "pptx", "xlsx", "csv", "html", "htm", "txt", "md"} | CODE_EXT | IMAGE_EXT | MEDIA_EXT
# magic bytes for the binary formats; a renamed .exe must not pass as a .pdf
MAGIC = {"pdf": b"%PDF", "docx": b"PK", "pptx": b"PK", "xlsx": b"PK", "png": b"\x89PNG", "jpg": b"\xff\xd8", "jpeg": b"\xff\xd8"}


@dataclass
class Element:
    text: str
    page: int = 0  # 1-based page / slide; 0 = format has no pages
    section: str = ""
    kind: str = "text"  # text | table | code | image
    rows: list | None = None  # raw rows for tables that also go to the structured (SQL) store
    name: str = ""
    image: bytes | None = None  # a small PNG of the picture, when image search is on


@dataclass
class Parsed:
    elements: list[Element] = field(default_factory=list)
    media: dict = field(default_factory=dict)  # a recording's length and language
    pages: int = 0
    warnings: list[str] = field(default_factory=list)
    parser: str = ""
    ocr_runs: int = 0
    pictures: int = 0


MAX_PICTURES = 200  # per document, for the image index
VISUAL_ONLY = "[Image without readable text]"  # the text of a picture that has no OCR text and no caption: found by its looks only
MAX_OCR = 300  # per document: a scanned book is fine, a file built to keep an indexing worker busy for hours is not


def _ocr_left(out: Parsed) -> bool:
    out.ocr_runs += 1
    if out.ocr_runs == MAX_OCR + 1:
        out.warnings.append(f"OCR stopped after {MAX_OCR} pages or images; the remaining ones were not read")
    return out.ocr_runs <= MAX_OCR


def md_table(rows: list[list]) -> str:
    rows = [[str(c if c is not None else "").strip().replace("\n", " ") for c in r] for r in rows]
    rows = [r for r in rows if any(r)]
    if not rows:
        return ""
    w = max(len(r) for r in rows)
    rows = [r + [""] * (w - len(r)) for r in rows]
    line = lambda r: "| " + " | ".join(r) + " |"  # noqa: E731
    return "\n".join([line(rows[0]), "|" + "---|" * w, *map(line, rows[1:])])


@lru_cache
def _ocr_engine():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()


def ocr(image_bytes: bytes) -> str:
    result, _ = _ocr_engine()(image_bytes)
    return "\n".join(r[1] for r in result) if result else ""


_HEAD = re.compile(r"^(\d+(\.\d+)*\.?\s+\S.{0,70}|[A-Z][A-Z0-9 &/,\-]{3,60})$")


def _is_heading(line: str) -> bool:
    return bool(_HEAD.match(line)) and not line.endswith((".", ",", ";", ":"))


def _thumb(pil_or_bytes, out: Parsed) -> bytes | None:
    """A picture for the image index: small (the model looks at 224 px) and counted against the document's limit."""
    if not settings.visual_search or out.pictures >= MAX_PICTURES:
        return None
    from PIL import Image
    try:
        pil = Image.open(io.BytesIO(pil_or_bytes), formats=IMAGE_FORMATS) if isinstance(pil_or_bytes, bytes) else pil_or_bytes
        pil = pil.convert("RGB")
        pil.thumbnail((448, 448))
    except Exception:
        return None
    out.pictures += 1
    return _png(pil)


def _page_pictures(page, out: Parsed, limit: int = 4) -> list[bytes]:
    """The raster pictures placed on a PDF page (photos, scanned figures, screenshots). Drawn charts are vector paths, not pictures."""
    import pypdfium2.raw as raw
    found = []
    if not settings.visual_search:
        return found
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=2):
        if len(found) >= limit:
            break
        try:
            pil = obj.get_bitmap(render=True).to_pil()
        except Exception:
            continue
        if min(pil.size) < 64:  # rules, icons, bullets
            continue
        t = _thumb(pil, out)
        if t:
            found.append(t)
    return found


def _png(pil) -> bytes:
    buf = io.BytesIO()
    pil.save(buf, "PNG")
    return buf.getvalue()


def render_pdf_page(data: bytes, page: int, scale: float = 1.6) -> bytes:
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(data)
    try:
        return _png(_render(pdf[page - 1], scale))
    finally:
        pdf.close()


MAX_TABLE_PAGES = 300  # per document, like MAX_OCR: table detection costs about 50 ms a page


def _same_shape(a: list, b: list) -> bool:
    """Two rows of one table: wherever both have a value, both are numbers or neither is. A header row (all words)
    under a row of figures fails this, which is how a new table is told from a continued one."""
    num = lambda c: bool(re.fullmatch(r"[-+(]?[\d.,\s]*\d[\d.,\s]*[%)]?", c))  # noqa: E731
    pairs = [(x, y) for x, y in ((str(x or "").strip(), str(y or "").strip()) for x, y in zip(a, b)) if x and y]
    return bool(pairs) and all(num(x) == num(y) for x, y in pairs)


@lru_cache
def _docling_converter():
    """Docling with its layout and table-structure models; OCR stays with this module (see ocr)."""
    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption
    opts = PdfPipelineOptions(do_ocr=False, do_table_structure=True, accelerator_options=AcceleratorOptions(num_threads=settings.model_threads or 4))
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})


def _caption(pieces: list, n: int) -> str:
    """What a table that stands under no recognised heading is called: its caption line ("Table 3: ...") just above or
    below it, else the page's first line when that reads like a title. Without a name a table is a grid of figures: on
    benchmarks/data/tables, tables named "Table on page 1" ranked first for 72% of the questions about them, named ones 100%."""
    lines = lambda k: [x.strip() for x in pieces[k][1].split("\n") if x.strip()] if 0 <= k < len(pieces) and pieces[k][0] == "text" else []  # noqa: E731
    near = (lines(n - 1)[-1:] + lines(n + 1)[:1])
    cap = next((x for x in near if re.match(r"(?i)(table|tab\.)\s*\d", x) and len(x) <= 200), "")
    top = next((lines(k) for k in range(n) if lines(k)), [])
    # a title is a short line of its own; the first line of a paragraph runs to the margin like the line after it
    title = bool(top) and 3 <= len(top[0]) <= 80 and not top[0].endswith((".", ";", ":", ",")) and (len(top) == 1 or len(top[0]) < 0.7 * len(top[1]))
    return cap or (top[0] if title else "")


class _PdfTables:
    """Tables drawn with ruling lines, read cell by cell (pdfplumber). Text-only extraction turns a row into
    "zone 3 5400 Ines Varga": with an empty cell in it, nothing says which column 5400 belongs to, and the rows of a table
    that continues on the next page have no header at all. Measured on benchmarks/data/tables: every cell of ruled tables
    recovered, none invented in prose. Tables without vertical rules are not detected this way (the text heuristics for
    them pulled prose into tables) and stay plain text lines, unless PDF_TABLES=docling: Docling's layout and table models
    recovered every cell of those too, at about 3 s a page on a CPU instead of 50 ms."""

    def __init__(self, data: bytes, out: Parsed):
        self.data, self.out, self.doc, self.scanned, self.open = data, out, None, 0, None  # open: the table the next page may continue
        self.layout = None  # Docling's tables per page, filled on first use

    def _docling(self, i: int) -> list:
        if self.layout is None:
            self.layout = {}
            try:
                conv = _docling_converter()
            except ImportError:
                self.out.warnings.append("PDF_TABLES=docling but the docling package is not installed: only tables drawn with lines were read")
                return None
            from docling.datamodel.base_models import DocumentStream
            doc = conv.convert(DocumentStream(name="document.pdf", stream=io.BytesIO(self.data))).document
            for t in doc.tables:
                if not t.prov:
                    continue
                df = t.export_to_dataframe(doc=doc)
                head = [str(c) for c in df.columns]
                rows = [["" if v is None or v != v else str(v) for v in r] for r in df.values.tolist()]
                if head != [str(n) for n in range(len(head))]:  # 0, 1, 2...: Docling found no header row (a table continued from the page before)
                    rows.insert(0, head)
                if len(rows) < 2:
                    continue
                b = t.prov[0].bbox.to_top_left_origin(doc.pages[t.prov[0].page_no].size.height)
                self.layout.setdefault(t.prov[0].page_no - 1, []).append(((b.l, b.t, b.r, b.b), rows))
        return self.layout.get(i, [])

    def page(self, i: int):
        """-> the page's pieces in reading order, ("text", str) and ("table", rows), or None when it has no ruled table."""
        self.scanned += 1
        if self.scanned == MAX_TABLE_PAGES + 1:
            self.out.warnings.append(f"table detection stopped after {MAX_TABLE_PAGES} pages with ruling lines; later tables are plain text")
        if self.scanned > MAX_TABLE_PAGES:
            return None
        import pdfplumber
        self.doc = self.doc or pdfplumber.open(io.BytesIO(self.data))
        page = self.doc.pages[i]
        found = self._docling(i) if settings.pdf_tables == "docling" else None
        if found is None:  # the default, and the fallback when Docling is not installed
            found = [(t.bbox, t.extract()) for t in page.find_tables()]
        found = sorted(((b, r) for b, r in found if len(r) >= 2 and len(r[0]) >= 2), key=lambda t: t[0][1])
        if not found:
            return None
        x0, top, x1, bottom = page.bbox
        pieces, y = [], top
        for (_, t0, _, t1), rows in found:
            t0, t1 = min(max(t0, top), bottom), min(max(t1, top), bottom)
            if t0 - y > 2:
                pieces.append(("text", page.crop((x0, y, x1, t0)).extract_text() or ""))
            pieces.append(("table", rows))
            y = max(y, t1)
        if bottom - y > 2:
            pieces.append(("text", page.crop((x0, y, x1, bottom)).extract_text() or ""))
        return [p for p in pieces if p[0] == "table" or p[1].strip()]

    def add(self, rows: list[list], page: int, section: str, first_on_page: bool):
        """Adds a table; one that goes on from the previous page gets that table's header, so its rows keep their columns."""
        o = self.open
        continues = bool(o and first_on_page and o["page"] == page - 1 and len(rows[0]) == len(o["header"]))
        repeated = continues and [str(c or "").split() for c in rows[0]] == [str(c or "").split() for c in o["header"]]
        if continues and not repeated:  # a first row shaped like the rows above it is data; anything else starts a new table
            continues = _same_shape(rows[0], o["last"])  # shortcut: a table of words only cannot be told apart and is taken as continued
        if continues:
            body = rows[1:] if repeated else rows
            if body:
                o["first"].rows += body  # the structured (SQL) copy is one table; each page keeps its own chunk for citations
                self.out.elements.append(Element(md_table([o["header"]] + body), page, o["first"].section, "table"))
                o.update(page=page, last=body[-1])
            return
        name = section or f"Table on page {page}"
        el = Element(md_table(rows), page, name, "table", rows, name)
        self.out.elements.append(el)
        self.open = {"first": el, "header": rows[0], "last": rows[-1], "page": page}

    def close(self):
        if self.doc:
            self.doc.close()


def _pdf(data: bytes, out: Parsed):
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    pdf = pdfium.PdfDocument(data)
    out.pages, out.parser, section = len(pdf), "pypdfium2", ""
    tables = _PdfTables(data, out)
    try:
        for i in range(len(pdf)):
            page = pdf[i]
            text = page.get_textpage().get_text_range().replace("\r\n", "\n").strip()
            has_image = any(True for _ in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=1))
            if len(text) < 25 and _ocr_left(out):  # scanned page: no usable text layer
                try:
                    text = ocr(_png(_render(page, 2)))
                    out.warnings.append(f"page {i + 1}: no text layer, OCR used" if text else f"page {i + 1}: empty (no text, OCR found nothing)")
                    out.parser = "pypdfium2+ocr"
                except Exception as e:
                    out.warnings.append(f"page {i + 1}: OCR failed ({e})")
            pieces = None
            # a ruled table needs drawn lines: pages without them (most pages) never reach the slower table reader
            if settings.pdf_tables == "docling" or settings.pdf_tables == "ruled" and sum(1 for _ in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH], max_depth=1)) >= 4:
                try:
                    pieces = tables.page(i)
                except Exception as e:  # the page is then indexed as plain text, as it was before tables were read
                    out.warnings.append(f"page {i + 1}: table detection failed ({e})")
            if pieces:
                out.parser = out.parser if "tables" in out.parser else out.parser + "+tables"
            para: list[str] = []

            def flush():
                if para:
                    out.elements.append(Element("\n".join(para), i + 1, section))
                    para.clear()

            for n, (kind, piece) in enumerate(pieces or [("text", text)]):
                if kind == "table":
                    flush()
                    before = "".join(p for k, p in (pieces or [])[:n] if k == "text")
                    tables.add(piece, i + 1, section or _caption(pieces, n), first_on_page=len(before.strip()) < 100 and not any(k == "table" for k, _ in pieces[:n]))
                    continue
                if len(piece.strip()) >= 100:
                    tables.open = None  # prose after a table ends it: the next page's table is a new one
                for line in piece.split("\n"):
                    line = line.strip()
                    if not line:
                        flush()
                    elif _is_heading(line):
                        flush()
                        section = line
                        para.append(line)
                    else:
                        para.append(line)
            flush()
            if not pieces and len(text) >= 100:
                tables.open = None
            if has_image:  # charts / diagrams / screenshots: caption with the VLM so they become retrievable
                pics = _page_pictures(page, out)
                try:
                    cap = providers.describe_image(_png(_render(page, 1.5)), f"(page {i + 1})")
                    if cap:
                        out.elements.append(Element(f"[Figure on page {i + 1}] {cap}", i + 1, section, "image", image=pics.pop(0) if pics else None))
                except Exception as e:
                    out.warnings.append(f"page {i + 1}: image captioning failed ({e})")
                out.elements += [Element(VISUAL_ONLY, i + 1, section, "image", image=p) for p in pics]
    finally:
        tables.close()
        pdf.close()


def _docx(data: bytes, out: Parsed):
    from docx import Document
    from docx.table import Table
    out.parser, section = "python-docx", ""
    for item in Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(item, Table):
            rows = [[c.text for c in r.cells] for r in item.rows]
            out.elements.append(Element(md_table(rows), 0, section, "table", rows))
        elif item.text.strip():
            if item.style is not None and (item.style.name or "").lower().startswith(("heading", "title")):
                section = item.text.strip()
            out.elements.append(Element(item.text.strip(), 0, section))


def _pptx(data: bytes, out: Parsed):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    prs = Presentation(io.BytesIO(data))
    out.parser, out.pages = "python-pptx", len(prs.slides)
    for n, slide in enumerate(prs.slides, 1):
        section = slide.shapes.title.text.strip() if slide.shapes.title is not None and slide.shapes.title.has_text_frame else f"Slide {n}"
        for shape in slide.shapes:
            if getattr(shape, "has_table", False) and shape.has_table:
                rows = [[c.text for c in r.cells] for r in shape.table.rows]
                out.elements.append(Element(md_table(rows), n, section, "table", rows))
            elif shape.has_text_frame and shape.text_frame.text.strip():
                out.elements.append(Element(shape.text_frame.text.strip(), n, section))
            elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                _image(shape.image.blob, out, n, section)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            out.elements.append(Element("Speaker notes: " + slide.notes_slide.notes_text_frame.text.strip(), n, section))


def _table_elements(name: str, rows: list[list], out: Parsed, page: int = 0):
    rows = [r for r in rows if any(c not in (None, "") for c in r)]
    if rows:
        out.elements.append(Element(md_table(rows), page, name, "table", rows, name))


def _xlsx(data: bytes, out: Parsed):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out.parser, out.pages = "openpyxl", len(wb.worksheets)
    for n, ws in enumerate(wb.worksheets, 1):
        ws.reset_dimensions()  # the declared size is whatever the file claims; read the cells that are really there
        rows, cells = [], 0
        for r in ws.iter_rows(values_only=True):
            if any(c not in (None, "") for c in r):
                rows.append(list(r[:MAX_SHEET_COLS]))
                cells += len(rows[-1])
                if cells > MAX_SHEET_CELLS:
                    out.warnings.append(f"sheet {ws.title}: truncated after {len(rows)} rows ({MAX_SHEET_CELLS} cell limit)")
                    break
        _table_elements(ws.title, rows, out, n)


def _csv(data: bytes, out: Parsed):
    text = data.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    out.parser = "csv"
    _table_elements("data", list(csv.reader(io.StringIO(text), dialect)), out)


def _html(data: bytes, out: Parsed):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(data, "html.parser")
    for t in soup(["script", "style", "nav", "footer", "noscript", "iframe", "svg"]):
        t.decompose()
    out.parser, section = "beautifulsoup", (soup.title.get_text(strip=True) if soup.title else "")
    for el in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "table", "pre"]):
        if el.name != "table" and el.find_parent("table"):
            continue
        if el.name == "table":
            rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])] for tr in el.find_all("tr")]
            out.elements.append(Element(md_table(rows), 0, section, "table", rows))
        elif el.name == "pre":
            out.elements.append(Element(el.get_text(), 0, section, "code"))
        else:
            text = el.get_text(" ", strip=True)
            if text:
                if el.name[0] == "h":
                    section = text
                out.elements.append(Element(text, 0, section))


def _markdown(data: bytes, out: Parsed):
    out.parser, section, buf, kind = "markdown", "", [], "text"

    def flush():
        nonlocal kind
        if buf and "\n".join(buf).strip():
            out.elements.append(Element("\n".join(buf).strip(), 0, section, kind))
        buf.clear()
        kind = "text"

    in_code = False
    for line in data.decode("utf-8", errors="replace").splitlines():
        if line.lstrip().startswith("```"):
            if in_code:
                buf.append(line)
                flush()
            else:
                flush()
                kind = "code"
                buf.append(line)
            in_code = not in_code
        elif in_code:
            buf.append(line)
        elif line.startswith("#"):
            flush()
            section = line.lstrip("# ").strip()
            buf.append(line)
        elif line.lstrip().startswith("|"):
            if kind != "table":
                flush()
                kind = "table"
            buf.append(line)
        else:
            if kind == "table" or not line.strip():
                flush()
            if line.strip():
                buf.append(line)
    flush()


def _image(data: bytes, out: Parsed, page: int = 1, section: str = ""):
    try:
        _check_image(data)  # pictures inside slides and documents get the same limit as an uploaded image
    except ValueError as e:
        out.warnings.append(f"page {page}: image skipped ({e})")
        return
    parts = []
    try:
        text = ocr(data) if _ocr_left(out) else ""
        if text:
            parts.append("Text in image:\n" + text)
    except Exception as e:
        out.warnings.append(f"OCR failed ({e})")
    try:
        cap = providers.describe_image(data)
        if cap:
            parts.append("Description: " + cap)
    except Exception as e:
        out.warnings.append(f"image captioning failed ({e})")
    thumb = _thumb(data, out)
    if parts or thumb:
        out.elements.append(Element("\n".join(parts) or VISUAL_ONLY, page, section, "image", image=thumb))
    else:
        out.warnings.append("image produced no text (no OCR text, no VISION_MODEL and VISUAL_SEARCH is off)")


# ------------------------------------------------------------------ audio and video
WINDOW_S = 45  # a passage of the transcript
MARK_S = 0  # a time mark "[0:12:47]" goes in front of a line of speech when this long has passed since the last one (0: every line);
#             a claim is then cited at the mark before the words that support it, not at the start of its passage (app/trust.said_at)
_whisper_lock = threading.Lock()  # one recording at a time: transcription already uses every core it is given


@lru_cache
def _whisper():
    from faster_whisper import WhisperModel
    return WhisperModel(settings.transcribe_model, device="cpu", compute_type="int8", cpu_threads=settings.model_threads or 4, download_root=str(settings.data / "models" / "whisper"))


# Containers that hold their own sound. A playlist format (concat, HLS, DASH) only names other files and addresses, and the
# decoder would open them: an upload could then be transcribed from another tenant's recording on this disk.
_CONTAINERS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,ogg,flac"
# Decoders an uploaded file may reach, by FFmpeg's names. Without this list the library tries others while it probes a file.
VIDEO_CODECS = {"h264", "hevc", "vp8", "vp9", "av1", "libdav1d", "mpeg4"}
_AUDIO_CODECS = "aac,mp3,mp3float,vorbis,libvorbis,opus,libopus,flac,alac,pcm_s16le,pcm_s16be,pcm_s24le,pcm_s32le,pcm_f32le,pcm_u8,pcm_mulaw,pcm_alaw"
_OPEN = {"format_whitelist": _CONTAINERS, "codec_whitelist": _AUDIO_CODECS + "," + ",".join(sorted(VIDEO_CODECS))}


def _av_open(data: bytes):
    import av
    # PyAV 19 dropped open(metadata_errors=) and no longer raises on tags that are not valid text; before it, ask for that
    tags = {"metadata_errors": "ignore"} if int(av.__version__.split(".")[0]) < 19 else {}
    return av.open(io.BytesIO(data), options=_OPEN, **tags)


def decode_audio(data: bytes, max_s: int):
    """The sound track as 16 kHz mono samples. Stops as soon as the recording runs past max_s, so a small file that
    unpacks to days of silence costs a bounded amount of memory. A header's stated length is not trusted."""
    import av
    import numpy as np
    parts, n, cap = [], 0, max_s * 16000
    too_long = ValueError(f"Recordings longer than {max_s // 60} minutes are not transcribed (TRANSCRIBE_MAX_MINUTES)")
    try:
        with _av_open(data) as c:
            stream = next((s for s in c.streams if s.type == "audio"), None)
            if stream is None:
                raise ValueError("This file has no sound track to transcribe")
            rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in c.decode(stream):
                if n + frame.samples * 16000 / max(frame.sample_rate, 1) > cap:  # before resampling: one frame at a claimed 1 Hz would unpack to gigabytes
                    raise too_long
                for f in rs.resample(frame):
                    a = f.to_ndarray().reshape(-1)
                    parts.append(a)
                    n += a.size
    except av.error.FFmpegError as e:
        raise ValueError(f"This recording could not be read: {type(e).__name__}") from e
    if not n:
        raise ValueError("This recording has no sound in it")
    pcm = np.concatenate(parts)
    parts.clear()  # one copy at a time: an hour is 115 MB as 16-bit samples and 230 MB as the floats the model takes
    audio = pcm.astype(np.float32)
    audio /= 32768
    return audio


# Speaker separation (sherpa-onnx): who speaks when, from two small open models fetched once into DATA_DIR/models/speakers
# and checked against these fingerprints. The first is the member model.onnx of a release archive.
_REL = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
SPEAKER_MODELS = {
    "segmentation.onnx": (f"{_REL}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2", "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079"),
    "embedding.onnx": (f"{_REL}/speaker-recongition-models/wespeaker_en_voxceleb_resnet34.onnx", "6928c40c3b5c695352998c261cb6f2250c4e52a991e324c0f63c2e10fe7c31f8"),
}


_speakers_failed = [-1e9]  # when the speaker pass last failed


def can_separate() -> bool:
    return settings.speakers and importlib.util.find_spec("sherpa_onnx") is not None


def _speaker_model(name: str) -> str:
    import hashlib
    import tarfile
    path = settings.data / "models" / "speakers" / name
    url, sha = SPEAKER_MODELS[name]
    if not path.exists():
        import httpx
        cap, body = 64 << 20, b""  # both files are far smaller; a server that sends more is not the one meant
        with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(120, connect=10)) as r:
            r.raise_for_status()
            for part in r.iter_bytes():
                body += part
                if len(body) > cap:
                    raise RuntimeError(f"the speaker model {name} is larger than expected and was not saved")
        if url.endswith(".tar.bz2"):  # one named member is read out; nothing is unpacked to disk
            with tarfile.open(fileobj=io.BytesIO(body), mode="r:bz2") as tar:
                body = tar.extractfile(next(m for m in tar if m.isfile() and m.name.endswith("/model.onnx"))).read(cap)
        if hashlib.sha256(body).hexdigest() != sha:
            raise RuntimeError(f"the speaker model {name} did not match its fingerprint and was not saved")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(body)
        tmp.replace(path)
    return str(path)


@lru_cache
def _diarizer():
    import sherpa_onnx as so
    n = settings.model_threads or 4
    cfg = so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=_speaker_model("segmentation.onnx")), num_threads=n),
        embedding=so.SpeakerEmbeddingExtractorConfig(model=_speaker_model("embedding.onnx"), num_threads=n),
        clustering=so.FastClusteringConfig(num_clusters=-1, threshold=settings.speaker_threshold), min_duration_on=0.3, min_duration_off=0.5)
    if not cfg.validate():
        raise RuntimeError("the speaker models could not be loaded")
    return so.OfflineSpeakerDiarization(cfg)


def fold(turns: list[tuple[float, float, int]], min_s: float) -> list[tuple[float, float, int]]:
    """A "speaker" heard for less than min_s seconds in the whole recording is nearly always a short stretch of another
    voice that the clustering split off. Each of its turns goes to the speaker of the nearest turn in time, and the
    speakers are numbered again in order of first appearance. (Measured in benchmarks/RESULTS_SPEAKERS.md.)"""
    total: dict[int, float] = {}
    for a, b, sp in turns:
        total[sp] = total.get(sp, 0.0) + b - a
    keep = {sp for sp, t in total.items() if t >= min_s} or ({max(total, key=total.get)} if total else set())
    solid = [(a, b, sp) for a, b, sp in turns if sp in keep]
    gap = lambda a, b, x: max(0.0, x[0] - b, a - x[1])  # noqa: E731
    out, number = [], {}
    for a, b, sp in turns:
        if sp not in keep:
            sp = min(solid, key=lambda x: gap(a, b, x))[2]
        out.append((a, b, number.setdefault(sp, len(number))))
    return out


def speakers(audio, min_s: float | None = None) -> list[tuple[float, float, int]]:
    """[(start seconds, end seconds, speaker number from 0)] for 16 kHz mono samples."""
    turns = [(x.start, x.end, x.speaker) for x in _diarizer().process(audio).sort_by_start_time()]
    return fold(turns, settings.speaker_min_seconds if min_s is None else min_s)


def who(start: float, end: float, turns: list[tuple[float, float, int]]) -> int | None:
    """The speaker who talks longest between start and end."""
    share: dict[int, float] = {}
    for a, b, sp in turns:
        if b > start and a < end:
            share[sp] = share.get(sp, 0.0) + min(b, end) - max(a, start)
    return max(share, key=share.get) if share else None


def transcribe(data: bytes) -> tuple[list[tuple], dict]:
    """[(start seconds, end seconds, text, speaker number or None)] and {duration_s, language, speakers}."""
    with _whisper_lock:  # decoding too, so a process holds one decoded recording at a time
        audio = decode_audio(data, settings.transcribe_max_minutes * 60)
        segs, info = _whisper().transcribe(audio, vad_filter=True, condition_on_previous_text=False)  # no carry-over: a misheard passage cannot repeat itself down the recording
        out = [(s.start, s.end, s.text.strip()) for s in segs if s.text.strip()]
        meta = {"duration_s": round(len(audio) / 16000), "language": info.language}
        if out and can_separate() and time.monotonic() - _speakers_failed[0] > 600:
            try:
                turns = speakers(audio)
                out = [(a, b, t, who(a, b, turns)) for a, b, t in out]
                meta["speakers"] = len({x[3] for x in out if x[3] is not None})
            except Exception as e:  # the transcript is still worth having; a model that cannot be fetched is not asked for on every recording
                _speakers_failed[0] = time.monotonic()
                meta["speakers_error"] = f"{type(e).__name__}: {e}"[:200]
    return out, meta


MAX_FRAME_SIDE = 4096
MAX_FRAME_BYTES = 96 << 20


def keyframes(data: bytes, limit: int, budget_s: float = 120.0) -> list[tuple[float, bytes]]:
    """(seconds, PNG) of up to `limit` frames where the picture changes: a new slide or a new screen, not every frame of a
    face talking. Only key frames are decoded, and only for budget_s seconds."""
    import av
    import numpy as np
    if limit <= 0:
        return []
    picked, prev, last, t0, held = [], None, -1e9, time.monotonic(), 0
    try:
        with _av_open(data) as c:
            v = next((x for x in c.streams if x.type == "video"), None)
            if v is None or v.codec_context.name not in VIDEO_CODECS or not 0 < max(v.codec_context.width, v.codec_context.height) <= MAX_FRAME_SIDE:
                return []
            v.codec_context.skip_frame = "NONKEY"
            length = float(c.duration or 0) / 1e6
            gap = max(4.0, length / (4 * limit))  # at most about 4 x limit candidates, spread over the whole recording
            for frame in c.decode(v):
                if time.monotonic() - t0 > budget_s or len(picked) >= 4 * limit + 4:
                    break
                t = float(frame.pts * v.time_base) if frame.pts is not None else 0.0
                if t - last < gap or max(frame.width, frame.height) > MAX_FRAME_SIDE:
                    continue
                small = frame.reformat(width=96, height=54, format="gray").to_ndarray().astype(np.int16)
                # the share of the picture that changed clearly: new text on the same slide background moves a few percent of
                # it, compression noise none. Found with a real slide video, where an average over the whole picture saw nothing.
                if prev is None or float((np.abs(small - prev) > 24).mean()) > 0.015:
                    img = frame.to_image()
                    img.thumbnail((1600, 1600))
                    buf = io.BytesIO()
                    img.save(buf, "PNG")
                    picked.append((t, buf.getvalue()))
                    prev, last, held = small, t, held + buf.tell()
                    if held > MAX_FRAME_BYTES:  # candidates are kept until the end: a film of noise must not fill the memory
                        break
    except av.error.FFmpegError:
        pass  # a damaged file: the frames read so far, thinned like any others
    return picked[::max(1, -(-len(picked) // limit))][:limit]


def stamp(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _media(data: bytes, out: Parsed, video: bool = False):
    """One passage per WINDOW_S of speech. Its section is the time it starts at ("at 0:12:30"): that is what an answer
    cites, and what the player seeks to. With more than one speaker, each change of speaker starts a line "Speaker 2: ...".
    A video also gives its changing frames as pictures at their times, so what a slide shows can be found and cited."""
    try:
        segs, out.media = transcribe(data)
    except ValueError as e:
        if not video:
            raise
        segs, out.media = [], {}  # a screen recording without sound still has its pictures
        out.warnings.append(str(e))
    out.parser = f"whisper-{settings.transcribe_model}"
    if (err := out.media.pop("speakers_error", None)):
        out.warnings.append(f"Speakers were not told apart ({err})")
    named = out.media.get("speakers", 0) > 1
    start, buf, last, marked = 0.0, [], None, None
    for s0, _, text, *sp in segs:
        if buf and s0 - start >= WINDOW_S:
            out.elements.append(Element(" ".join(buf), 0, f"at {stamp(start)}"))
            buf, last = [], None
        if not buf:
            start = s0
        if not buf or marked is None or s0 - marked >= MARK_S:
            marked, text = s0, f"[{stamp(s0)}] {text}"
        if named and sp and sp[0] is not None and sp[0] != last:
            last = sp[0]
            text = ("\n" if buf else "") + f"Speaker {last + 1}: {text}"
        buf.append(text)
    if buf:
        out.elements.append(Element(" ".join(buf), 0, f"at {stamp(start)}"))
    if video and settings.video_frames > 0:
        try:
            frames = keyframes(data, settings.video_frames)
        except Exception as e:
            frames = []
            out.warnings.append(f"the pictures of this video were not read ({type(e).__name__})")
        n = len(out.elements)
        for t, png in frames:
            _image(png, out, 0, f"at {stamp(t)}")
        if len(out.elements) > n:
            out.media["frames"] = len(out.elements) - n
            out.media.setdefault("duration_s", round(frames[-1][0]))
            out.parser += "+frames"
    if not out.elements:
        out.warnings.append("No speech was found in this recording")


def parse(data: bytes, ext: str) -> Parsed:
    out = Parsed()
    if ext in ("docx", "pptx", "xlsx"):
        _check_zip(data)
    if ext in IMAGE_EXT:
        _check_image(data)
    if ext == "pdf":
        _pdf(data, out)
    elif ext == "docx":
        _docx(data, out)
    elif ext == "pptx":
        _pptx(data, out)
    elif ext == "xlsx":
        _xlsx(data, out)
    elif ext == "csv":
        _csv(data, out)
    elif ext in ("html", "htm"):
        _html(data, out)
    elif ext in IMAGE_EXT:
        out.parser, out.pages = "ocr" + ("+vlm" if providers.settings.vision_model else ""), 1
        _image(data, out)
    elif ext in MEDIA_TYPES:
        _media(data, out, MEDIA_TYPES[ext].startswith("video/"))
    elif ext in CODE_EXT:
        out.parser = "code"
        out.elements.append(Element(data.decode("utf-8", errors="replace"), 0, "", "code"))
    else:
        _markdown(data, out)
    if not out.elements:
        raise ValueError("No extractable content found in this file" + (": " + "; ".join(out.warnings) if out.warnings else ""))
    return out
