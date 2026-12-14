"""لوحات الدخول. المال من رصيد العائلة وملخص الصندوق، والحضور من ملخص الحضور."""

from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.models import SchoolClass, SchoolSetting
from apps.academics.profile import school_now, school_today
from apps.accounts.models import LoginLock, User
from apps.accounts.security import LOCK_AFTER
from apps.finance.balances import ZERO, _money, family_balance
from apps.finance.billing import current_academic_year
from apps.finance.models import Payment
from apps.finance.treasury import (
    TreasuryError,
    day_is_closed,
    treasury_summary,
    unclosed_school_days,
)
from apps.students.attendance import attendance_summary, is_school_day, roster
from apps.students.models import AbsenceNotice, Student

ATTENTION_KEY = "overdue_attention_amount"
BUCKETS = ("1-30", "31-60", "61-90", "90+")
BUCKET_LABELS = {
    "1-30": "1–30",
    "31-60": "31–60",
    "61-90": "61–90",
    "90+": "أكثر من 90",
}
_MONTHS = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)


def attention_amount():
    row = SchoolSetting.objects.filter(key=ATTENTION_KEY).first()
    if row is None or not (row.value or "").strip():
        return None
    try:
        return _money(row.value)
    except Exception:
        return None


def save_attention_amount(user, raw, request):
    if getattr(user, "role", None) != User.Role.ADMIN:
        raise TreasuryError("حد التنبيه للمدير فقط.")
    text = (raw or "").strip()
    old = SchoolSetting.objects.filter(key=ATTENTION_KEY).first()
    old_value = old.value if old else ""
    if not text:
        if old is not None:
            old.delete()
        write_audit(
            user,
            "overdue_attention",
            "school_settings",
            0,
            old_value={"value": old_value},
            new_value={"value": ""},
            request=request,
        )
        return None
    amount = _money(text)
    if amount < ZERO:
        raise TreasuryError("حد التنبيه لا يكون سالبًا.")
    row, _created = SchoolSetting.objects.update_or_create(
        key=ATTENTION_KEY,
        defaults={"value": str(amount)},
    )
    write_audit(
        user,
        "overdue_attention",
        "school_settings",
        row.pk,
        old_value={"value": old_value},
        new_value={"value": str(amount)},
        request=request,
    )
    return amount


def _month_period(day):
    start = day.replace(day=1)
    if start.month == 12:
        end = date(start.year, 12, 31)
    else:
        end = date(start.year, start.month + 1, 1) - timedelta(days=1)
    return start, end


def _families():
    from apps.students.models import Family

    return Family.objects.filter(children__isnull=False).distinct()


def family_figures(today=None):
    """كل أسرة مرة واحدة من family_balance. الشريحة من أقدم قسط متأخر."""
    today = today or school_today()
    rows = []
    buckets = {key: ZERO for key in BUCKETS}
    total = ZERO
    pending = ZERO
    for family in _families():
        balance = family_balance(family, today)
        pending = _money(pending + balance.pending_cheques)
        if balance.overdue_amount <= ZERO:
            continue
        oldest = balance.oldest_open or {}
        due = oldest.get("due_date")
        if due is None or due >= today:
            bucket = "90+"
        else:
            days = (today - due).days
            if days <= 30:
                bucket = "1-30"
            elif days <= 60:
                bucket = "31-60"
            elif days <= 90:
                bucket = "61-90"
            else:
                bucket = "90+"
        amount = balance.overdue_amount
        total = _money(total + amount)
        buckets[bucket] = _money(buckets[bucket] + amount)
        rows.append(
            {
                "family": family,
                "name": f"{family.father_name} {family.family_name}",
                "overdue": amount,
                "bucket": bucket,
                "bucket_label": BUCKET_LABELS[bucket],
                "due": due,
                "pending": balance.pending_cheques,
            }
        )
    rows.sort(key=lambda item: (-item["overdue"], item["name"]))
    return {"rows": rows, "buckets": buckets, "total": total, "pending": pending}


def _section_rows(today):
    rows = []
    absent_students = []
    absent_count = 0
    marked = 0
    notices = set(
        AbsenceNotice.objects.filter(day=today).values_list("student_id", flat=True)
    )
    for school_class in SchoolClass.objects.filter(is_active=True).order_by("name", "id"):
        students, sections = roster(school_class, None)
        groups = list(sections) if sections.exists() else [None]
        for section in groups:
            group_students, _ignored = roster(school_class, section)
            people = list(group_students)
            if not people and section is None and sections.exists():
                continue
            if not people:
                continue
            done = 0
            absent_here = 0
            for student in people:
                summary = attendance_summary(student, (today, today))
                marks = summary["present"] + summary["absent"] + summary["late"] + summary["excused"]
                if marks:
                    done += 1
                    marked += 1
                if summary["absent"]:
                    absent_here += summary["absent"]
                    absent_count += summary["absent"]
                    absent_students.append(
                        {
                            "student": student,
                            "name": student.full_name,
                            "section": section.name if section is not None else school_class.name,
                            "notified": student.pk in notices,
                        }
                    )
            rows.append(
                {
                    "class_name": school_class.name,
                    "section_name": section.name if section is not None else "—",
                    "students": len(people),
                    "marked": done,
                    "complete": done == len(people),
                    "absent": absent_here,
                }
            )
    rate = None
    if marked:
        rate = (Decimal(absent_count) / Decimal(marked) * Decimal(100)).quantize(Decimal("0.1"))
    return {
        "sections": rows,
        "absent_count": absent_count,
        "marked": marked,
        "rate": rate,
        "absences": absent_students,
        "school_day": is_school_day(today),
    }


def _chart_months(today):
    points = []
    month = today.month
    year = today.year
    for _index in range(6):
        points.append((year, month))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    points.reverse()
    built = []
    highest = ZERO
    for year, month in points:
        start, end = _month_period(date(year, month, 1))
        summary = treasury_summary((start, end))
        built.append(
            {
                "label": _MONTHS[month - 1],
                "income": summary["income_total"],
                "expense": summary["expense_total"],
            }
        )
        if summary["income_total"] > highest:
            highest = summary["income_total"]
        if summary["expense_total"] > highest:
            highest = summary["expense_total"]
    for index, row in enumerate(built):
        if highest <= ZERO:
            row["income_h"] = 0
            row["expense_h"] = 0
        else:
            row["income_h"] = int((row["income"] / highest) * 100)
            row["expense_h"] = int((row["expense"] / highest) * 100)
        row["x"] = 16 + index * 58
        row["income_y"] = 120 - row["income_h"]
        row["expense_y"] = 120 - row["expense_h"]
    return built


def _class_chart(summary):
    rows = [row for row in summary["income_by_class"]]
    highest = max((row["total"] for row in rows), default=ZERO)
    bars = []
    for index, row in enumerate(rows):
        height = 0 if highest <= ZERO else int((row["total"] / highest) * 100)
        bars.append(
            {
                "name": row["name"],
                "total": row["total"],
                "height": height,
                "x": 16 + index * 48,
                "y": 120 - height,
            }
        )
    return bars


def _closing_status(today):
    if not is_school_day(today):
        return "ليس يوم دراسة"
    if day_is_closed(today):
        return "اليوم مقفل"
    return "اليوم مفتوح"


def _enrollments(today):
    start, end = _month_period(today)
    start_at = school_now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start_at.month == 12:
        next_month = start_at.replace(year=start_at.year + 1, month=1)
    else:
        next_month = start_at.replace(month=start_at.month + 1)
    return Student.objects.filter(created_at__gte=start_at, created_at__lt=next_month).count(), start, end


def admin_context():
    today = school_today()
    month_start, month_end = _month_period(today)
    today_summary = treasury_summary(today)
    month_summary = treasury_summary((month_start, month_end))
    aging = family_figures(today)
    limit = attention_amount()
    watched = []
    if limit is not None:
        watched = [row for row in aging["rows"] if row["overdue"] >= limit]
    unclosed = unclosed_school_days(today)
    enrollment_count, _start, _end = _enrollments(today)
    attendance = _section_rows(today)
    current_year = current_academic_year()

    return {
        "current_year": current_year.name if current_year else "2026-2027",
        "academic_year": current_year,
        "active_students": Student.objects.filter(status=Student.Status.ACTIVE).count(),
        "active_families": Student.objects.filter(status=Student.Status.ACTIVE, family__isnull=False)
        .values("family_id")
        .distinct()
        .count(),
        "new_enrollments": enrollment_count,
        "today_summary": today_summary,
        "month_summary": month_summary,
        "aging": aging,
        "bucket_rows": [
            {"key": key, "label": BUCKET_LABELS[key], "total": aging["buckets"][key]} for key in BUCKETS
        ],
        "pending_cheques": aging["pending"],
        "attendance": attendance,
        "attention_limit": limit,
        "attention_families": watched,
        "locked_count": LoginLock.objects.filter(
            kind=LoginLock.Kind.ACCOUNT,
            failures__gte=LOCK_AFTER,
            locked_until__gt=timezone.now(),
        ).count(),
        "bounced_count": Payment.objects.filter(
            status=Payment.Status.VALID,
            method=Payment.Method.CHEQUE,
            cheque_status=Payment.ChequeStatus.BOUNCED,
        ).count(),
        "unclosed_days": unclosed,
        "closing_status": _closing_status(today),
        "month_bars": _chart_months(today),
        "class_bars": _class_chart(month_summary),
        "open_withdrawals": _open_withdrawals(),
        "coverage_gap_count": _coverage_gap_count(),
        "missing_mark_settings": _missing_mark_settings(),
        "late_mark_rows": _late_mark_rows(),
        **_sheet_counts(),
    }


def _coverage_gap_count():
    from apps.academics.grading import coverage_count
    from apps.finance.billing import current_academic_year

    return coverage_count(current_academic_year())


def _missing_mark_settings():
    from apps.academics.marks import missing_settings

    return missing_settings()


def _late_mark_rows():
    """تجميع تنبيهات رصد الدرجات المتأخرة لكل فصل وشهر بنظافة وبدون None."""
    from apps.academics.marks import late_rows

    raw = late_rows()
    grouped = {}
    for r in raw:
        month = r.get("month") if isinstance(r, dict) else getattr(r, "month", "")

        # قراءة اسم الصف بدون None
        s_class = r.get("class_name") or r.get("school_class") if isinstance(r, dict) else getattr(r, "class_name", getattr(r, "school_class", ""))
        s_class = "" if str(s_class).lower() in ("none", "") else str(s_class)

        # قراءة اسم الشعبة بدون None
        sec = r.get("section_name") or r.get("section") if isinstance(r, dict) else getattr(r, "section_name", getattr(r, "section", ""))
        sec = "" if str(sec).lower() in ("none", "—", "") else str(sec)

        key = (str(month), s_class, sec)
        if key not in grouped:
            grouped[key] = {
                "month": month,
                "school_class": s_class,
                "section": sec,
                "count": 0,
                "links": [],
            }
        data = grouped[key]
        data["count"] += 1
        link = r.get("link", "") if isinstance(r, dict) else getattr(r, "link", "")
        subject = r.get("subject", "") if isinstance(r, dict) else getattr(r, "subject", "")
        if link and not any(item["url"] == link for item in data["links"]):
            data["links"].append({"url": link, "subject": subject})

    summary_rows = []
    for (m, c, s), data in grouped.items():
        count = data["count"]
        # تجهيز النص النظيف
        parts = [p for p in (c, s) if p and p != "None"]
        class_str = " / ".join(parts) if parts else "الفصل"
        summary_rows.append(
            {
                "month": m,
                "school_class": c,
                "section": s,
                "count": count,
                "link": data["links"][0]["url"] if data["links"] else "",
                "links": data["links"],
                "display_text": f"تسليم درجات متأخر — شهر {m} ({class_str}) : يوجد {count} مواد بانتظار الرصد",
            }
        )
    return summary_rows


def finance_context():
    today = school_today()
    summary = treasury_summary(today)
    figures = family_figures(today)
    unclosed = unclosed_school_days(today)
    return {
        "today_summary": summary,
        "pending_cheques": figures["pending"],
        "unclosed_days": unclosed,
        "closing_status": _closing_status(today),
        "overdue_total": figures["total"],
        "overdue_rows": _overdue_rows(figures["rows"]),
        "open_withdrawals": _open_withdrawals(),
    }


def _overdue_rows(rows):
    from apps.students.phones import contact_choice

    ready = []
    for row in rows:
        choice = contact_choice(row["family"])
        ready.append(
            {
                "pk": row["family"].pk,
                "name": row["name"],
                "overdue": row["overdue"],
                "ready": choice["valid"],
            }
        )
    return ready


def registrar_context():
    today = school_today()
    attendance = _section_rows(today)
    recent = Student.objects.select_related("school_class", "section").order_by("-created_at", "-id")[:8]
    return {
        "attendance": attendance,
        "recent": recent,
        "open_withdrawals": _open_withdrawals(),
        **_sheet_counts(),
    }


def _sheet_counts():
    from apps.academics.sheets import sheet_counts

    return sheet_counts()


def _open_withdrawals():
    from apps.students.withdrawal import open_case_count

    return open_case_count()