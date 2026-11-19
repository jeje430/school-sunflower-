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

from . import fees
from .models import Payment
from .words import amount_in_words
from apps.academics.profile import apply_digits, format_when, get_profile, logo_file, stamp_file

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
    return (
        0x0621 <= code <= 0x0652
        or 0x0660 <= code <= 0x0669
        or 0x0671 <= code <= 0x06D3
    )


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


def _remaining_by_student(payment):
    """متبقي كل طالب في الأسرة، وهو الرصيد بعد الدفعة عند الطباعة."""
    from .balances import student_balance

    rows = []
    for student in payment.family.children.order_by("id"):
        balance = student_balance(student)
        if balance.charged <= 0:
            continue
        rows.append({"name": student.full_name, "remaining": balance.remaining})
    return rows


def receipt_payload(receipt, reprint=False):
    payment = receipt.payment
    lines = []
    names = []
    for row in payment.allocations.filter(is_reversal=False).select_related(
        "installment__invoice__student",
        "installment__invoice__academic_year",
        "installment__line__fee_item__fee_type",
    ):
        student_name = row.installment.invoice.student.full_name
        if student_name not in names:
            names.append(student_name)
        kind = fees.installment_kind(row.installment)
        lines.append(
            {
                "student": student_name,
                "due": format_when(row.installment.due_date),
                "year": row.installment.invoice.academic_year.name,
                "amount": apply_digits(f"{row.amount:.3f}"),
                "kind": kind,
                "label": fees.statement_label(kind, student_name),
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
    from .balances import family_balance

    family_now = family_balance(payment.family)
    profile = get_profile()
    return {
        "school": profile.name_ar,
        "school_en": profile.name_en,
        "address": profile.address,
        "phones": profile.phones,
        "footer": profile.receipt_footer,
        "logo": str(logo_file(profile) or ""),
        "stamp": str(stamp_file(profile) or ""),
        "number": apply_digits(receipt.number),
        "date": format_when(payment.payment_date),
        "family": f"{payment.family.father_name} {payment.family.family_name}",
        "students": "، ".join(names) if names else "رصيد دائن للعائلة",
        "method": payment.get_method_display(),
        "reference": reference,
        "amount": apply_digits(f"{payment.amount:.3f}"),
        "words": amount_in_words(payment.amount),
        "lines": lines,
        "remaining": [
            {"name": row["name"], "amount": apply_digits(f"{row['remaining']:.3f}")}
            for row in _remaining_by_student(payment)
        ],
        "family_remaining": apply_digits(f"{family_now.remaining:.3f}"),
        "balance_after": apply_digits(f"{receipt.balance_after:.3f}"),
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
    logo = payload.get("logo") or ""
    logo_size = 26 * mm
    if logo and Path(logo).is_file():
        try:
            pdf.drawImage(
                logo,
                width - margin - logo_size,
                y - logo_size + 4 * mm,
                width=logo_size,
                height=logo_size,
                mask="auto",
                preserveAspectRatio=True,
            )
        except OSError:
            logo = ""
    else:
        logo = ""
    name_right = width - margin - (logo_size + 3 * mm if logo else 0)
    pdf.setFillColorRGB(0, 0, 0)
    draw_rtl(pdf, payload["school"], name_right, y, 16)
    y -= 6 * mm
    if payload.get("school_en"):
        draw_rtl(pdf, payload["school_en"], name_right, y, 11)
        y -= 5 * mm
    if logo:
        y = min(y, height - margin - logo_size - 2 * mm)
    for part in (payload.get("address") or "").splitlines():
        if part.strip():
            draw_rtl(pdf, part.strip(), width - margin, y, 10)
            y -= 5 * mm
    for part in (payload.get("phones") or "").splitlines():
        if part.strip():
            draw_rtl(pdf, part.strip(), width - margin, y, 10)
            y -= 5 * mm
    y -= 3 * mm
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
    draw_rtl(pdf, "التوزيع على البنود", width - margin, y, 12)
    y -= 6 * mm
    if payload["lines"]:
        for row in payload["lines"]:
            text = f"{row['amount']} د.ل {row['label']}"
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
    remaining = payload.get("remaining") or []
    if remaining:
        y -= 1 * mm
        draw_rtl(pdf, "المتبقي لكل طالب", width - margin, y, 12)
        y -= 6 * mm
        for row in remaining:
            draw_rtl(pdf, f"{row['name']} - {row['amount']} د.ل", width - margin, y, 10)
            y -= 5.5 * mm
    if payload.get("family_remaining"):
        line("إجمالي المتبقي للأسرة", f"{payload['family_remaining']} د.ل")
    line("المتبقي بعد الدفعة", f"{payload['balance_after']} د.ل")
    line("استلمها", payload["receiver"])
    if payload.get("pending"):
        draw_rtl(pdf, "الصك بانتظار التحصيل من المصرف، والمبلغ محسوب في الرصيد.", width - margin, y, 11)
        y -= 6 * mm
    if payload.get("cancelled"):
        draw_rtl(pdf, "ملغى", width - margin, y, 12)
    stamp = payload.get("stamp") or ""
    if stamp and Path(stamp).is_file():
        try:
            pdf.drawImage(
                stamp,
                margin,
                margin,
                width=22 * mm,
                height=16 * mm,
                mask="auto",
                preserveAspectRatio=True,
            )
        except OSError:
            pass
    if payload.get("footer"):
        draw_rtl(pdf, payload["footer"], width - margin, margin + 6 * mm, 9)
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
    """عينة للتحقق البصري. الاسم والشعار من بيانات المدرسة، بلا أرقام مخزّنة."""
    from apps.academics.profile import NAME_AR, NAME_EN, bundled_logo

    logo = bundled_logo()
    payload = {
        "school": NAME_AR,
        "school_en": NAME_EN,
        "address": "طرابلس",
        "phones": "0910000000",
        "footer": "شكرًا لكم",
        "logo": str(logo or ""),
        "stamp": "",
        "number": "SS-2026-000123",
        "date": "25/10/2026",
        "family": "أحمد سالم",
        "students": "يوسف أحمد علي سالم، مريم أحمد علي سالم",
        "method": "نقدًا",
        "reference": "",
        "amount": "1200.250",
        "words": amount_in_words("1200.250"),
        "lines": [
            {"student": "يوسف أحمد علي سالم", "year": "2025-2026", "due": "01/11/2025", "amount": "400.000"},
            {"student": "مريم أحمد علي سالم", "year": "2026-2027", "due": "01/12/2026", "amount": "800.250"},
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


def build_voucher_pdf(payload):
    """سند صرف. اسم المستلم وصلته وخط التوقيع ظاهرة دائمًا."""
    _ensure_font()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    margin = 16 * mm
    y = height - margin
    logo = payload.get("logo") or ""
    if logo and Path(logo).is_file():
        try:
            pdf.drawImage(logo, width - margin - 22 * mm, y - 18 * mm, width=22 * mm, height=22 * mm, mask="auto", preserveAspectRatio=True)
        except OSError:
            logo = ""
    draw_rtl(pdf, payload.get("school") or "", width - margin, y, 16)
    y -= 7 * mm
    if payload.get("school_en"):
        draw_rtl(pdf, payload["school_en"], width - margin, y, 11)
        y -= 6 * mm
    stamps = [payload.get("title") or "سند صرف"]
    if payload.get("reprint"):
        stamps.append("نسخة")
    if payload.get("cancelled"):
        stamps.append("ملغى")
    draw_rtl(pdf, " - ".join(stamps), width - margin, y, 12)
    y -= 8 * mm

    def line(label, value):
        nonlocal y
        draw_rtl(pdf, f"{label}: {value}", width - margin, y, 12)
        y -= 7 * mm

    line("رقم السند", payload.get("number") or "")
    line("تاريخ الصرف", payload.get("date") or "")
    line("وقت التسجيل", payload.get("recorded") or "")
    line("العائلة", payload.get("family") or "")
    line("الطالب", payload.get("student") or "")
    line("المستلم", payload.get("payee_name") or "")
    line("صلة المستلم بالطالب", payload.get("payee_relation") or "")
    line("طريقة الصرف", payload.get("method") or "")
    if payload.get("reference"):
        line("المرجع", payload["reference"])
    line("المبلغ", f"{payload.get('amount') or ''} د.ل")
    line("بالحروف", payload.get("words") or "")
    if payload.get("approver"):
        line("اعتمده", payload["approver"])
    y -= 8 * mm
    draw_rtl(pdf, "التوقيع: ____________________", width - margin, y, 12)
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
