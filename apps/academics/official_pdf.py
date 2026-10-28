"""PDF ورقة التقييم الشهري على مقاس A4."""

from io import BytesIO

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from apps.academics.profile import logo_file
from apps.academics.sheet_pdf import _arabic, _ensure_latin, LATIN
from apps.finance.receipts import draw_rtl


def _text(pdf, text, x, y, width, rtl, size=8):
    shown = "" if text is None else str(text)
    if not shown:
        return
    if rtl or _arabic(shown):
        draw_rtl(pdf, shown, x + width - 1.2 * mm, y, size)
        return
    pdf.setFont(LATIN, size)
    pdf.drawString(x + 1.2 * mm, y, shown)


def _row(pdf, y, cells, widths, left, rtl, size=8):
    height = 7 * mm
    cursor = left + sum(widths) if rtl else left
    for cell, width in zip(cells, widths):
        if rtl:
            cursor -= width
        pdf.rect(cursor, y - height, width, height)
        _text(pdf, cell, cursor, y - height + 2.2 * mm, width, rtl, size)
        if not rtl:
            cursor += width
    return y - height


def _table(pdf, y, title, headers, rows, left, width, rtl):
    _text(pdf, title, left, y - 4 * mm, width, True, 11)
    y -= 6 * mm
    count = max(len(headers), 1)
    label = width * 0.34
    rest = (width - label) / max(count - 1, 1)
    widths = [label] + [rest] * (count - 1)
    y = _row(pdf, y, headers, widths, left, rtl, 8)
    for row in rows:
        y = _row(pdf, y, row, widths, left, rtl, 8)
        if y < 18 * mm:
            break
    return y - 4 * mm


def render_papers(papers):
    _ensure_latin()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    left = 12 * mm
    usable = width - 24 * mm
    for paper in papers:
        y = height - 14 * mm
        logo = logo_file()
        if logo is not None:
            pdf.drawImage(str(logo), width - left - 16 * mm, y - 14 * mm, 14 * mm, 14 * mm, preserveAspectRatio=True, mask="auto")
        _text(pdf, paper["school_ar"], left + usable * 0.62, y, usable * 0.32, True, 11)
        _text(pdf, paper["school_en"], left + usable * 0.62, y - 5 * mm, usable * 0.32, False, 9)
        _text(pdf, paper["title"], left + usable * 0.28, y, usable * 0.36, True, 13)
        _text(pdf, f"للسنة {paper['year_label']}", left + usable * 0.28, y - 6 * mm, usable * 0.36, True, 11)
        _text(pdf, paper["libya"][0], left, y, usable * 0.28, True, 10)
        _text(pdf, paper["libya"][1], left, y - 5 * mm, usable * 0.28, True, 9)
        _text(pdf, paper["school_ar"], left, y - 10 * mm, usable * 0.28, True, 9)
        y -= 20 * mm
        _text(
            pdf,
            f"الطالب/ة: {paper['student_name']}    الصف: {paper['class_name']}",
            left,
            y,
            usable,
            True,
            11,
        )
        y -= 8 * mm
        ministry_headers = ["المواد الدراسية", "الدرجة النهائية", *paper["months"]]
        ministry_rows = [[row["name"], row["final"], *row["cells"]] for row in paper["ministry"]]
        ministry_rows.append(["المجموع العام", paper["ministry_total_final"], *paper["ministry_totals"]])
        y = _table(pdf, y, paper["ministry_title"], ministry_headers, ministry_rows, left, usable, True)
        inter_headers = ["Subject", "Final Grade", *paper["english_months"]]
        inter_rows = [[row["name"], row["final"], *row["cells"]] for row in paper["international"]]
        y = _table(pdf, y, paper["international_title"], inter_headers, inter_rows, left, usable, False)
        behavior_headers = [paper["behavior_title"], *paper["months"]]
        behavior_rows = [[row["name"], *row["cells"]] for row in paper["behavior"]]
        y = _table(pdf, y, paper["behavior_title"], behavior_headers, behavior_rows, left, usable, True)
        sign_headers = ["", *paper["signs"]]
        sign_rows = [[name, "", "", ""] for name in paper["months"]]
        _table(pdf, y, paper["sign_title"], sign_headers, sign_rows, left, usable, True)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()
