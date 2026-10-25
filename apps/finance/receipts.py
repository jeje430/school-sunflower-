"""إيصال PDF عربي من اليمين إلى اليسار بخط مضمّن تتصل حروفه."""

from io import BytesIO
from pathlib import Path

from django.conf import settings
from reportlab.lib.pagesizes import A4, A5
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

import arabic_reshaper
from bidi.algorithm import get_display

from .models import Payment
from .words import amount_in_words

FONT_NAME = "SunflowerArabic"
_FONT_READY = False


def _font_file():
    fonts = Path(settings.BASE_DIR) / "static" / "fonts"
    for name in ("NotoNaskhArabic-Regular.ttf", "Amiri-Regular.ttf"):
        candidate = fonts / name
        if candidate.exists() and candidate.stat().st_size > 200000:
            return candidate
    windows = Path(r"C:\Windows\Fonts")
    for name in ("trado.ttf", "tahoma.ttf", "arial.ttf"):
        candidate = windows / name
        if candidate.exists():
            return candidate
    cairo = fonts / "cairo-400.ttf"
    if cairo.exists():
        return cairo
    raise FileNotFoundError("لا يوجد خط عربي لملف الإيصال.")


def _ensure_font():
    global _FONT_READY
    if _FONT_READY:
        return
    pdfmetrics.registerFont(TTFont(FONT_NAME, str(_font_file())))
    _FONT_READY = True


def _letter(char):
    code = ord(char)
    return 0x0621 <= code <= 0x0652 or 0x0671 <= code <= 0x06D3


def _runs(text):
    text = "" if text is None else str(text)
    text = text.replace("،", ", ").replace("—", " - ").replace("–", "-")
    if not text:
        return []
    groups = []
    current = text[0]
    letters = _letter(text[0])
    for char in text[1:]:
        kind = _letter(char)
        if kind == letters:
            current += char
        else:
            groups.append((letters, current))
            current = char
            letters = kind
    groups.append((letters, current))
    return groups


def draw_rtl(pdf, text, right, y, size):
    """يرسم من اليمين: الحروف بخط النسخ، والأرقام والواصلات بخط لاتيني."""
    x = right
    for letters, part in _runs(text):
        if letters:
            shown = get_display(arabic_reshaper.reshape(part))
            pdf.setFont(FONT_NAME, size)
            width = pdf.stringWidth(shown, FONT_NAME, size)
            x -= width
            pdf.drawString(x, y, shown)
        else:
            pdf.setFont("Helvetica", size)
            width = pdf.stringWidth(part, "Helvetica", size)
            x -= width
            pdf.drawString(x, y, part)


def receipt_payload(receipt, reprint=False):
    payment = receipt.payment
    lines = []
    names = []
    for row in payment.allocations.filter(is_reversal=False).select_related(
        "installment__invoice__student", "installment__invoice__academic_year"
    ):
        student_name = row.installment.invoice.student.full_name
        if student_name not in names:
            names.append(student_name)
        lines.append(
            {
                "student": student_name,
                "due": str(row.installment.due_date),
                "year": row.installment.invoice.academic_year.name,
                "amount": f"{row.amount:.3f}",
            }
        )
    reference = ""
    if payment.method == Payment.Method.TRANSFER:
        reference = f"{payment.reference_number} — {payment.sender_name}"
    elif payment.method == Payment.Method.CHEQUE:
        reference = f"صك {payment.cheque_number} — {payment.cheque_bank} — {payment.cheque_date}"
    pending = (
        payment.method == Payment.Method.CHEQUE
        and payment.cheque_status == Payment.ChequeStatus.RECEIVED
        and payment.status == Payment.Status.VALID
    )
    return {
        "school": "مدرسة عباد الشمس",
        "number": receipt.number,
        "date": str(payment.payment_date),
        "family": f"{payment.family.father_name} {payment.family.family_name}",
        "students": "، ".join(names) if names else "رصيد دائن للعائلة",
        "method": payment.get_method_display(),
        "reference": reference,
        "amount": f"{payment.amount:.3f}",
        "words": amount_in_words(payment.amount),
        "lines": lines,
        "balance_after": f"{receipt.balance_after:.3f}",
        "receiver": receipt.receiver_name,
        "cancelled": payment.status == Payment.Status.CANCELLED,
        "pending": pending,
        "reprint": reprint,
        "credit_note": "",
    }


def _credit_note(payment):
    from decimal import Decimal

    allocated = sum(
        (row.amount for row in payment.allocations.filter(is_reversal=False)),
        Decimal("0"),
    )
    if payment.amount > allocated:
        return "المبلغ الزائد رصيد دائن للعائلة ويُخصم من الأقساط التالية."
    return ""


def build_receipt_pdf(payload, page="a4"):
    """يرسم الإيصال. page هي a4 أو a5."""
    _ensure_font()
    page_size = A5 if page == "a5" else A4
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=page_size)
    width, height = page_size
    margin = 14 * mm
    y = height - margin
    draw_rtl(pdf, payload["school"], width - margin, y, 18)
    pdf.setStrokeColorRGB(0.95, 0.76, 0)
    pdf.setFillColorRGB(0.95, 0.76, 0)
    pdf.circle(margin + 8 * mm, y + 2 * mm, 7 * mm, stroke=1, fill=0)
    pdf.setFillColorRGB(0.2, 0.12, 0.05)
    mark = get_display(arabic_reshaper.reshape("الشعار"))
    pdf.setFont(FONT_NAME, 8)
    pdf.drawCentredString(margin + 8 * mm, y, mark)
    y -= 8 * mm
    pdf.setFillColorRGB(0, 0, 0)
    stamps = ["إيصال دفع"]
    if payload.get("reprint"):
        stamps.append("نسخة")
    if payload.get("cancelled"):
        stamps.append("ملغى")
    if payload.get("pending"):
        stamps.append("بانتظار التحصيل")
    draw_rtl(pdf, " - ".join(stamps), width - margin, y, 11)
    y -= 7 * mm

    def line(label, value):
        nonlocal y
        draw_rtl(pdf, f"{label}: {value}", width - margin, y, 11)
        y -= 6 * mm

    line("رقم الإيصال", payload["number"])
    line("التاريخ", payload["date"])
    line("العائلة", payload["family"])
    line("الطلاب", payload["students"])
    line("طريقة الدفع", payload["method"])
    if payload.get("reference"):
        line("المرجع", payload["reference"])
    line("المبلغ", f"{payload['amount']} د.ل")
    line("بالحروف", payload["words"])
    y -= 2 * mm
    draw_rtl(pdf, "التوزيع على الأقساط", width - margin, y, 12)
    y -= 6 * mm
    if payload["lines"]:
        for row in payload["lines"]:
            text = f"{row['student']} - {row['year']} - استحقاق {row['due']} - {row['amount']} د.ل"
            draw_rtl(pdf, text, width - margin, y, 10)
            y -= 5.5 * mm
            if y < margin + 20 * mm:
                pdf.showPage()
                y = height - margin
    else:
        draw_rtl(pdf, "لا أقساط مفتوحة. المبلغ كله رصيد دائن.", width - margin, y, 10)
        y -= 6 * mm
    if payload.get("credit_note"):
        draw_rtl(pdf, payload["credit_note"], width - margin, y, 10)
        y -= 6 * mm
    line("المتبقي بعد الدفعة", f"{payload['balance_after']} د.ل")
    line("استلمها", payload["receiver"])
    if payload.get("pending"):
        draw_rtl(pdf, "هذا الصك بانتظار التحصيل ولم يُخصم من الرصيد بعد.", width - margin, y, 11)
        y -= 6 * mm
    if payload.get("cancelled"):
        draw_rtl(pdf, "ملغى", width - margin, y, 12)
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def render_payment_pdf(receipt, page="a4"):
    reprint = receipt.print_count >= 1
    payload = receipt_payload(receipt, reprint=reprint)
    payload["credit_note"] = _credit_note(receipt.payment)
    pdf = build_receipt_pdf(payload, page=page)
    receipt.print_count += 1
    receipt.save(update_fields=["print_count"])
    return pdf


def write_sample(path, page="a4"):
    """عينة بلا قاعدة بيانات، للتحقق البصري من اتصال الحروف."""
    payload = {
        "school": "مدرسة عباد الشمس",
        "number": "SS-2026-000123",
        "date": "2026-10-25",
        "family": "أحمد سالم",
        "students": "يوسف أحمد علي سالم، مريم أحمد علي سالم",
        "method": "نقدًا",
        "reference": "",
        "amount": "1200.250",
        "words": amount_in_words("1200.250"),
        "lines": [
            {"student": "يوسف أحمد علي سالم", "year": "2025-2026", "due": "2025-11-01", "amount": "400.000"},
            {"student": "مريم أحمد علي سالم", "year": "2026-2027", "due": "2026-12-01", "amount": "800.250"},
        ],
        "balance_after": "350.000",
        "receiver": "فاطمة المختار",
        "cancelled": False,
        "pending": True,
        "reprint": False,
        "credit_note": "",
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(build_receipt_pdf(payload, page=page))
    return target
