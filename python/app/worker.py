"""Runs in an isolated process so timeout kills the converter, not just its waiter."""
import io
import sys

import fitz
from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from pdf2docx import Converter

MAX_DOCX_PAGE_PT = 22 * 72  # Word's maximum supported page dimension (22 inches).
MAX_RENDER_DIM_PX = 2400  # Cap rendered pixel size to keep memory and CPU bounded.


def _render_settings(page_count: int) -> tuple[int, int]:
    """Choose crisp DPI and JPEG quality while staying comfortably under the 30 MB output limit."""
    if page_count <= 40:
        return 150, 85
    if page_count <= 120:
        return 120, 80
    return 96, 75


def _configure_section(section, page_w: float, page_h: float) -> None:
    section.orientation = WD_ORIENT.LANDSCAPE if page_w > page_h else WD_ORIENT.PORTRAIT
    section.page_width = Pt(page_w)
    section.page_height = Pt(page_h)
    section.top_margin = Pt(0)
    section.bottom_margin = Pt(0)
    section.left_margin = Pt(0)
    section.right_margin = Pt(0)
    section.header_distance = Pt(0)
    section.footer_distance = Pt(0)


def _add_clean_section(word_doc: Document, prev_paragraph) -> object:
    """Start a new page section without leaving an empty spacer paragraph that causes blank pages."""
    section = word_doc.add_section(WD_SECTION.NEW_PAGE)
    sentinel_p = word_doc.paragraphs[-1]._p
    sect_pr = sentinel_p.pPr.sectPr
    prev_paragraph._p.get_or_add_pPr().append(sect_pr)
    sentinel_p.getparent().remove(sentinel_p)
    return section


def _convert_scanned_to_docx(document: fitz.Document, destination: str) -> None:
    """Embed each scanned/image-only PDF page as a crisp JPEG image in a clean DOCX."""
    target_dpi, jpeg_quality = _render_settings(len(document))
    word_doc = Document()
    prev_size: tuple[float, float] | None = None
    prev_paragraph = None

    for index, page in enumerate(document):
        rect = page.rect
        raw_w = max(float(rect.width), 1.0)
        raw_h = max(float(rect.height), 1.0)

        page_scale = min(1.0, MAX_DOCX_PAGE_PT / max(raw_w, raw_h))
        page_w = raw_w * page_scale
        page_h = raw_h * page_scale

        if index == 0:
            _configure_section(word_doc.sections[0], page_w, page_h)
            need_page_break = False
        elif prev_size and (abs(page_w - prev_size[0]) > 1.0 or abs(page_h - prev_size[1]) > 1.0):
            section = _add_clean_section(word_doc, prev_paragraph)
            _configure_section(section, page_w, page_h)
            need_page_break = False
        else:
            need_page_break = True
        prev_size = (page_w, page_h)

        render_scale = min(target_dpi / 72.0, MAX_RENDER_DIM_PX / max(raw_w, raw_h))
        pix = page.get_pixmap(matrix=fitz.Matrix(render_scale, render_scale), alpha=False)
        image_bytes = pix.tobytes("jpeg", jpg_quality=jpeg_quality)
        pix_w, pix_h = max(pix.width, 1), max(pix.height, 1)
        del pix

        paragraph = word_doc.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        fmt = paragraph.paragraph_format
        fmt.space_before = Pt(0)
        fmt.space_after = Pt(0)
        fmt.line_spacing = 1.0
        if need_page_break:
            fmt.page_break_before = True

        # Leave a 2 pt vertical buffer so Word/LibreOffice never spills onto a blank trailing page.
        fit_scale = min(page_w / pix_w, max(page_h - 2.0, 1.0) / pix_h)
        paragraph.add_run().add_picture(
            io.BytesIO(image_bytes),
            width=Pt(pix_w * fit_scale),
            height=Pt(pix_h * fit_scale),
        )
        prev_paragraph = paragraph

    word_doc.save(destination)


def convert(source: str, destination: str, max_pages: int) -> None:
    with fitz.open(source) as document:
        if document.needs_pass:
            raise ValueError("Password-protected PDF")
        if not 0 < len(document) <= max_pages:
            raise ValueError("PDF page limit exceeded or empty PDF")
        if not any(page.get_text().strip() for page in document):
            _convert_scanned_to_docx(document, destination)
            return
    # Keep editable text: do not rasterize entire pages containing vector drawings.
    converter = Converter(source)
    try:
        converter.convert(destination, start=0, end=None, multi_processing=False)
    finally:
        converter.close()


if __name__ == "__main__":
    try:
        convert(sys.argv[1], sys.argv[2], int(sys.argv[3]))
    except Exception:
        # Do not expose document contents or internal paths through logs/responses.
        sys.exit(2)
