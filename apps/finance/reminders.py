"""تذكير الأرصدة. المبالغ تُؤخذ من family_balance و student_balance فقط."""

import csv
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
from urllib.parse import quote

from django.core.mail import send_mail
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from apps.academics.models import SchoolSetting
from apps.academics.profile import get_profile, school_today, school_zone
from apps.students.models import Family
from apps.students.phones import contact_choice

from .balances import cheques_count_only_when_cleared, family_balance, open_installments, student_balance
from .models import InstallmentReminder, ReminderLog, ReminderTemplate
from .receipts import draw_rtl, _ensure_font

MONEY = Decimal("0.001")
ZERO = Decimal("0.000")
DEFAULTS = {
    "whatsapp_country_code": "218",
    "reminder_quiet_days": "7",
    "reminder_email_enabled": "0",
    "reminder_email_days_before": "3",
    "reminder_email_days_after": "1",
}


def default_template_body():
    return (
        "السلام عليكم ورحمة الله،\n"
        "أهلاً بعائلة {family_name}،\n"
        "نود تذكيركم بوجود قسط لم يتم تخليصه.\n"
        "المبلغ المتبقي: {remaining_balance} د.ل\n"
        "شاكرين لكم تعاونكم.\n"
        f"{get_profile().name_ar}"
    )
SAMPLE = {
    "family_name": "سالم",
    "remaining_balance": "150.000",
    "overdue_amount": "40.000",
    "next_installment_amount": "40.000",
    "next_due_date": "2026-11-01",
    "students_list": "يوسف، مريم",
}


def reminder_setting(key):
    row = SchoolSetting.objects.filter(key=key).first()
    if row is None or row.value == "":
        return DEFAULTS[key]
    return row.value


def quiet_days():
    raw = reminder_setting("reminder_quiet_days")
    if str(raw).isdigit():
        return int(raw)
    return int(DEFAULTS["reminder_quiet_days"])


def _days(key):
    raw = reminder_setting(key)
    if str(raw).isdigit():
        return int(raw)
    return int(DEFAULTS[key])


def money_text(amount):
    return f"{Decimal(amount).quantize(MONEY):.3f}"


def current_template():
    row = ReminderTemplate.objects.order_by("id").first()
    if row is None:
        row = ReminderTemplate.objects.create(body=default_template_body())
    return row


def render_message(template, values):
    text = template or ""
    for key, value in values.items():
        text = text.replace("{" + key + "}", "" if value is None else str(value))
    return text


def covered_by_pending(balance):
    """المتبقي الظاهر كله ينتظر تحصيل صك، لذلك لا يُذكَّر إلا عند طلب إظهاره."""
    if not cheques_count_only_when_cleared():
        return False
    return balance.remaining > 0 and balance.pending_cheques >= balance.remaining


def age_bucket(due, today):
    if due is None or due >= today:
        return ""
    days = (today - due).days
    if days <= 30:
        return "1–30"
    if days <= 60:
        return "31–60"
    if days <= 90:
        return "61–90"
    return "أكثر من 90"


def owing_names(family):
    names = []
    for child in family.children.all():
        if student_balance(child).remaining > 0:
            names.append(child.given_name)
    return "، ".join(names)


def students_for_reminder(family):
    """أسماء الأبناء المدينين مع الصف. المبلغ يبقى من student_balance."""
    parts = []
    children = family.children.select_related("school_class").order_by("given_name", "id")
    for child in children:
        if student_balance(child).remaining <= 0:
            continue
        class_name = child.school_class.name if child.school_class_id else "بدون صف"
        parts.append(f"{child.full_name} ({class_name})")
    return "، ".join(parts)


def _installment_name(item):
    if not item or not item.get("installment_id"):
        return "القسط المستحق"
    from .models import Installment

    row = Installment.objects.select_related("line__fee_item").filter(pk=item["installment_id"]).first()
    if row is None:
        return "القسط المستحق"
    if row.line_id and row.line.fee_item_id and row.line.fee_item.name:
        return row.line.fee_item.name
    if row.line_id and (row.line.description or "").strip():
        return row.line.description.strip()
    return f"القسط {row.sequence}"


def _focus_installment(balance):
    if balance.overdue_amount > 0 and balance.oldest_open:
        return balance.oldest_open
    return balance.next_installment


def _payment_instructions():
    profile = get_profile()
    parts = [part.strip() for part in (profile.phones, profile.address) if (part or "").strip()]
    if parts:
        return "للسداد: " + " — ".join(parts)
    return "للسداد يرجى مراجعة إدارة الحسابات في المدرسة."


def official_reminder_message(family, balance=None):
    """نص تذكير مهذب. المبالغ من family_balance وstudent_balance فقط."""
    balance = family_balance(family) if balance is None else balance
    profile = get_profile()
    focus = _focus_installment(balance)
    due = "—" if focus is None else focus["due_date"].isoformat()
    amount = money_text(ZERO if focus is None else focus["amount"])
    guardian = f"{family.father_name} {family.family_name}".strip()
    students = students_for_reminder(family) or "—"
    return "\n".join(
        [
            "السلام عليكم ورحمة الله وبركاته،",
            f"الأسرة الكريمة: {guardian}",
            f"تذكير من {profile.name_ar}.",
            f"الأبناء: {students}",
            f"القسط: {_installment_name(focus)}",
            f"المبلغ: {amount} د.ل",
            f"تاريخ الاستحقاق: {due}",
            f"إجمالي المتبقي على الأسرة: {money_text(balance.remaining)} د.ل",
            _payment_instructions(),
            "شاكرين لكم تعاونكم.",
        ]
    )


def message_values(family, balance):
    upcoming = balance.next_installment or balance.oldest_open
    due = "" if upcoming is None else upcoming["due_date"].isoformat()
    amount = ZERO if upcoming is None else upcoming["amount"]
    return {
        "family_name": family.family_name,
        "remaining_balance": money_text(balance.remaining),
        "overdue_amount": money_text(balance.overdue_amount),
        "next_installment_amount": money_text(amount),
        "next_due_date": due,
        "students_list": owing_names(family),
    }


def message_for(family, balance=None, template=None):
    balance = family_balance(family) if balance is None else balance
    template = current_template().body if template is None else template
    return render_message(template, message_values(family, balance))


def whatsapp_url(family, balance=None):
    choice = contact_choice(family)
    if not choice["valid"]:
        return ""
    balance = family_balance(family) if balance is None else balance
    text = official_reminder_message(family, balance)
    return "https://wa.me/" + choice["number"] + "?text=" + quote(text, safe="")


def _minimum(raw):
    text = (raw or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        return Decimal(text).quantize(MONEY)
    except InvalidOperation:
        return None


def _last_sent(family):
    return (
        ReminderLog.objects.filter(family=family, status__in=("sent", "opened"))
        .order_by("-created_at", "-id")
        .first()
    )


def _contacted_on(log):
    if log is None:
        return None
    return log.created_at.astimezone(school_zone()).date()


def reminder_rows(params, today=None):
    """عائلات رصيدها أكبر من صفر. الصك الذي يغطي المتبقي يُستبعد ما لم يُطلب إظهاره."""
    today = today or school_today()
    include_pending = params.get("include_pending") == "1"
    overdue_only = params.get("scope") == "overdue"
    class_id = (params.get("class") or "").strip()
    minimum = _minimum(params.get("minimum"))
    quiet = params.get("quiet") == "1"
    limit = quiet_days()
    families = Family.objects.all().order_by("family_name", "father_name", "id")
    if class_id.isdigit():
        from apps.students.models import Student

        families = families.filter(
            children__school_class_id=int(class_id),
            children__status=Student.Status.ACTIVE,
        ).distinct()
    rows = []
    for family in families:
        balance = family_balance(family, today)
        if balance.remaining <= 0:
            continue
        covered = covered_by_pending(balance)
        if covered and not include_pending:
            continue
        if overdue_only and balance.overdue_amount <= 0:
            continue
        if minimum is not None and balance.remaining < minimum:
            continue
        last = _last_sent(family)
        contacted = _contacted_on(last)
        if quiet and contacted is not None and (today - contacted).days < limit:
            continue
        choice = contact_choice(family)
        oldest = None if balance.oldest_open is None else balance.oldest_open["due_date"]
        rows.append({
            "family": family,
            "balance": balance,
            "remaining": money_text(balance.remaining),
            "prior": money_text(balance.prior_remaining),
            "current": money_text(balance.current_remaining),
            "overdue": money_text(balance.overdue_amount),
            "oldest": "" if oldest is None else oldest.isoformat(),
            "bucket": age_bucket(oldest, today),
            "covered": covered,
            "choice": choice,
            "phone": choice["number"],
            "phone_label": choice["label"],
            "valid": choice["valid"],
            "last": contacted,
            "recent": contacted is not None and (today - contacted).days < limit,
            "url": whatsapp_url(family, balance) if choice["valid"] else "",
        })
    return rows


def recently_contacted(family, today=None):
    today = today or school_today()
    contacted = _contacted_on(_last_sent(family))
    if contacted is None:
        return False
    return (today - contacted).days < quiet_days()


def reminders_csv(rows):
    response_rows = []
    for row in rows:
        response_rows.append([
            row["family"].father_name + " " + row["family"].family_name,
            row["remaining"],
            row["prior"],
            row["current"],
            row["overdue"],
            row["oldest"],
            row["bucket"],
            row["phone_label"],
            row["phone"],
            "" if row["last"] is None else row["last"].isoformat(),
            "صك قيد التحصيل" if row["covered"] else "",
        ])
    return response_rows


def reminders_csv_response(rows):
    from django.http import HttpResponse

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="reminders.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow([
        "العائلة", "المتبقي", "متأخرات سنوات سابقة", "متبقي السنة الحالية",
        "المتأخر", "أقدم استحقاق", "الشريحة", "مصدر الرقم", "الرقم", "آخر تواصل", "الصك",
    ])
    for line in reminders_csv(rows):
        writer.writerow(line)
    return response


def reminders_pdf(rows):
    _ensure_font()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=landscape(A4))
    width, height = landscape(A4)
    margin = 12 * mm

    def header(y):
        draw_rtl(pdf, f"تذكير الأرصدة - {get_profile().name_ar}", width - margin, y, 14)
        return y - 8 * mm

    y = header(height - margin)
    if not rows:
        draw_rtl(pdf, "لا عائلات في هذه التصفية.", width - margin, y, 11)
    for row in rows:
        flag = " - صك قيد التحصيل" if row["covered"] else ""
        text = (
            f"{row['family'].father_name} {row['family'].family_name}"
            f" - المتبقي {row['remaining']}"
            f" - سنوات سابقة {row['prior']}"
            f" - السنة الحالية {row['current']}"
            f" - المتأخر {row['overdue']}"
            f" - {row['oldest'] or '-'} {row['bucket']}"
            f" - {row['phone']}"
            f"{flag}"
        )
        draw_rtl(pdf, text, width - margin, y, 9)
        y -= 6 * mm
        if y < margin + 10 * mm:
            pdf.showPage()
            y = header(height - margin)
    pdf.save()
    return buffer.getvalue()


def send_scheduled_emails():
    """بريد قبل الاستحقاق وبعده. لا يُرسل إذا كانت القناة مقفلة، ولا يكرر نفس القسط."""
    if reminder_setting("reminder_email_enabled") != "1":
        return 0
    today = school_today()
    before = today + timedelta(days=_days("reminder_email_days_before"))
    after = today - timedelta(days=_days("reminder_email_days_after"))
    sent = 0
    families = Family.objects.exclude(parent_email="").order_by("id")
    for family in families:
        balance = family_balance(family, today)
        if balance.remaining <= 0 or covered_by_pending(balance):
            continue
        text = message_for(family, balance)
        for installment, room in open_installments(family, today):
            if room <= 0:
                continue
            if installment.due_date == before:
                kind = InstallmentReminder.Kind.BEFORE
            elif installment.due_date == after:
                kind = InstallmentReminder.Kind.AFTER
            else:
                continue
            if InstallmentReminder.objects.filter(installment=installment, kind=kind).exists():
                continue
            send_mail(
                f"تذكير قسط — {get_profile().name_ar}",
                text,
                None,
                [family.parent_email],
                fail_silently=False,
            )
            InstallmentReminder.objects.create(installment=installment, kind=kind)
            ReminderLog.objects.create(
                family=family,
                channel=ReminderLog.Channel.EMAIL,
                message=text,
                remaining_amount=balance.remaining,
                contacted_by=None,
                status="sent",
            )
            sent += 1
    return sent
