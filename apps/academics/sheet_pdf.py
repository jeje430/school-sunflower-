"""PDF الصحيفة. العربية بخط الإيصال، واللاتينية بخط Noto Sans (OFL).

تحويل الصورة عبر pypdfium2 وترخيصه BSD-3-Clause و Apache-2.0.
"""

from io import BytesIO
from pathlib import Path

import pypdfium2 as pdfium
from django.conf import settings
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from apps.academics.profile import logo_file
from apps.academics.sheets import SheetError, evaluation_rows, load_template, program_rows, signoff_rows, template_payload
from apps.finance.receipts import FONT_NAME, _ensure_font, draw_rtl

LATIN = "SunflowerLatin"
_LATIN_READY = False


def _latin_font():
    path = Path(settings.BASE_DIR) / "static" / "fonts" / "NotoSans-Regular.ttf"
    if not path.exists():
        raise FileNotFoundError("خط اللاتينية غير موجود.")
    return path


def _ensure_latin():
    global _LATIN_READY
    if _LATIN_READY:
        return
    _ensure_font()
    pdfmetrics.registerFont(TTFont(LATIN, str(_latin_font())))
    _LATIN_READY = True


def _arabic(text):
    return any("\u0600" <= char <= "\u06FF" for char in text or "")


def _draw(pdf, text, x, y, width, rtl, size=8):
    shown = "" if text is None else str(text)
    if not shown:
        return
    if rtl or _arabic(shown):
        draw_rtl(pdf, shown, x + width - 1 * mm, y, size)
        return
    pdf.setFont(LATIN, size)
    pdf.drawString(x + 1 * mm, y, shown)


def _table(pdf, y, title, direction, headers, rows, left, width):
    rtl = direction != "ltr"
    size = 8
    row_h = 6 * mm
    if title:
        _draw(pdf, title, left, y - 4 * mm, width, rtl, 11)
        y -= 6 * mm
    columns = max(len(headers), 1)
    label_w = 42 * mm
    final_w = 24 * mm
    month_count = max(columns - 2, 1)
    month_w = max((width - label_w - final_w) / month_count, 12 * mm)
    widths = [label_w, final_w] + [month_w] * (columns - 2)
    scale = width / sum(widths)
    widths = [item * scale for item in widths]

    def cell_x(index):
        if rtl:
            start = left + width
            for item in widths[:index]:
                start -= item
            return start - widths[index]
        start = left
        for item in widths[:index]:
            start += item
        return start

    def paint(values, top):
        for index, value in enumerate(values):
            origin = cell_x(index)
            pdf.rect(origin, top - row_h, widths[index], row_h, stroke=1, fill=0)
            _draw(pdf, value, origin, top - row_h + 2 * mm, widths[index], rtl, size)

    paint(headers, y)
    y -= row_h
    for row in rows:
        if y < 16 * mm:
            pdf.showPage()
            y = A4[1] - 12 * mm
        paint(row, y)
        y -= row_h
    return y - 3 * mm


def _headers(template, direction, months):
    if direction == "ltr":
        subject = template.get("subject_heading_ltr") or template.get("subject_heading") or ""
        final = template.get("final_heading_ltr") or template.get("final_heading") or ""
    else:
        subject = template.get("subject_heading") or ""
        final = template.get("final_heading") or ""
    return [subject, final, *[column["month_name"] for column in months]]


def draw_sheet(pdf, sheet):
    _ensure_latin()
    width, height = A4
    left = 12 * mm
    usable = width - 24 * mm
    y = height - 12 * mm
    logo = logo_file()
    if logo is not None:
        pdf.drawImage(str(logo), left, y - 16 * mm, 16 * mm, 16 * mm, preserveAspectRatio=True, mask="auto")
    template = sheet["template"]
    _draw(pdf, sheet.get("school_name") or "", left, y - 5 * mm, usable, True, 12)
    y -= 6 * mm
    for line in template.get("header_lines") or []:
        _draw(pdf, line, left, y - 4 * mm, usable, True, 9)
        y -= 5 * mm
    y -= 2 * mm
    _draw(pdf, template.get("title") or "", left, y - 5 * mm, usable, True, 14)
    y -= 8 * mm
    student = sheet.get("student")
    name = "" if student is None else student.full_name
    meta = f"{sheet.get('year_name', '')} — {name} — {sheet.get('class_name', '')} / {sheet.get('section_name', '')}"
    _draw(pdf, meta, left, y - 4 * mm, usable, True, 10)
    y -= 8 * mm
    if sheet.get("revised"):
        _draw(pdf, "نسخة معدّلة", left, y - 4 * mm, usable, True, 10)
        y -= 6 * mm
    months = sheet["columns"]
    order = template.get("block_order") or ["programs", "evaluation", "signoff"]
    for block in order:
        if block == "programs":
            for table in program_rows(sheet):
                headers = _headers(template, table["direction"], months)
                body = [[row["name"], row["final"], *row["cells"]] for row in table["rows"]]
                if table["show_total"]:
                    body.append(["المجموع العام", "", *table["totals"]])
                if table["show_average"] and any(table["averages"]):
                    body.append(["متوسط الشعبة", "", *table["averages"]])
                if table["show_rank"] and any(table["ranks"]):
                    body.append(["الترتيب", "", *table["ranks"]])
                y = _table(pdf, y, table["title"], table["direction"], headers, body, left, usable)
        elif block == "evaluation" and template.get("show_evaluation", True):
            headers = [template.get("evaluation_title") or "", "", *[column["month_name"] for column in months]]
            body = [[row["name"], "", *row["cells"]] for row in evaluation_rows(sheet)]
            y = _table(pdf, y, template.get("evaluation_title") or "", "rtl", headers, body, left, usable)
        elif block == "signoff" and template.get("show_signoff", True):
            headers = ["", "", *[column["month_name"] for column in months]]
            body = [[row["title"], "", *row["cells"]] for row in signoff_rows(sheet)]
            y = _table(pdf, y, "", "rtl", headers, body, left, usable)
    return pdf


def render_pdf(sheets):
    _ensure_latin()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    for index, sheet in enumerate(sheets):
        if index:
            pdf.showPage()
        draw_sheet(pdf, sheet)
    pdf.save()
    return buffer.getvalue()


def render_png(pdf_bytes):
    document = pdfium.PdfDocument(pdf_bytes)
    try:
        bitmap = document[0].render(scale=2)
        image = bitmap.to_pil()
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()
    finally:
        document.close()


def blank_sheet(school_class, year):
    from apps.academics.models import ClassSubject, EvaluationItem, GradingMonth
    from apps.academics.profile import get_profile
    from apps.academics.sheets import _grade_text, programs_for

    template = load_template()
    if template is None:
        raise SheetError("قالب الصحيفة غير محفوظ.")
    months = list(GradingMonth.objects.filter(academic_year=year).order_by("start_date", "id"))
    profile = get_profile()
    programs = []
    for program in programs_for(school_class, year):
        subjects = [
            {"name": row.subject.name, "final": _grade_text(row.final_grade), "display": ""}
            for row in ClassSubject.objects.filter(school_class=school_class, academic_year=year, program=program).select_related("subject").order_by("position", "id")
        ]
        programs.append(
            {
                "title": program.title,
                "direction": program.direction,
                "show_total": program.show_total,
                "subjects": subjects,
                "total": {"display": ""} if program.show_total else None,
                "average": "",
                "rank": "",
            }
        )
    evaluation = [
        {"name": item.name, "display": ""}
        for item in EvaluationItem.objects.filter(academic_year=year, school_class=school_class, show_on_report=True).order_by("position", "id")
    ]
    payload_template = template_payload(template)
    columns = []
    for month in months:
        columns.append(
            {
                "blank": False,
                "month_name": month.name,
                "payload": {
                    "programs": programs,
                    "evaluation": evaluation,
                    "signoff": {"admin_name": "", "admin_at": "", "exams_name": "", "exams_at": ""},
                },
                "ack": None,
            }
        )
    return {
        "student": None,
        "year_name": year.name,
        "class_name": school_class.name,
        "section_name": "",
        "school_name": profile.name_ar,
        "school_name_en": profile.name_en,
        "template": payload_template,
        "columns": columns,
        "revised": False,
    }
