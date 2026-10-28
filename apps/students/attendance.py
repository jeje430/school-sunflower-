"""حساب الحضور. العلامة المحفوظة فقط هي التي تُحسب، واليوم الفارغ ليس غيابًا."""

from datetime import date, timedelta
from urllib.parse import quote

from django.db import transaction
from django.utils import timezone

from apps.academics.models import AttendanceTemplate, ExcuseReason, Holiday, SchoolSetting
from apps.academics.profile import format_when, school_today
from apps.finance.reminders import render_message
from apps.students.models import AbsenceNotice, AttendanceMark, Student
from apps.students.phones import contact_choice

DAYS_KEY = "school_days"
WINDOW_KEY = "attendance_edit_days"
THRESHOLD_KEY = "attendance_absence_threshold"
DEFAULT_DAYS = "sun,mon,tue,wed,thu"
DEFAULT_WINDOW = 7
DEFAULT_THRESHOLD = 3
DAY_ORDER = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_LABELS = {
    "sun": "الأحد",
    "mon": "الإثنين",
    "tue": "الثلاثاء",
    "wed": "الأربعاء",
    "thu": "الخميس",
    "fri": "الجمعة",
    "sat": "السبت",
}
DEFAULT_TEMPLATE = "ولي أمر {family_name}، نفيدكم بغياب {student_name} بتاريخ {date}."


class AttendanceError(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(message)


def school_day_names():
    row = SchoolSetting.objects.filter(key=DAYS_KEY).first()
    raw = DEFAULT_DAYS if row is None or not (row.value or "").strip() else row.value
    chosen = [part.strip() for part in raw.split(",") if part.strip() in DAY_LABELS]
    return chosen or DEFAULT_DAYS.split(",")


def is_school_day(day):
    if DAY_ORDER[day.weekday()] not in school_day_names():
        return False
    return not Holiday.objects.filter(start_date__lte=day, end_date__gte=day).exists()


def edit_window_days():
    row = SchoolSetting.objects.filter(key=WINDOW_KEY).first()
    try:
        value = int(row.value) if row is not None else DEFAULT_WINDOW
    except (TypeError, ValueError):
        value = DEFAULT_WINDOW
    return min(max(value, 0), 90)


def absence_threshold():
    row = SchoolSetting.objects.filter(key=THRESHOLD_KEY).first()
    try:
        value = int(row.value) if row is not None else DEFAULT_THRESHOLD
    except (TypeError, ValueError):
        value = DEFAULT_THRESHOLD
    return min(max(value, 0), 31)


def absence_template():
    row = AttendanceTemplate.objects.order_by("id").first()
    if row is None:
        row = AttendanceTemplate.objects.create(body=DEFAULT_TEMPLATE)
    return row


def month_bounds(year, month):
    start = date(year, month, 1)
    if month == 12:
        end = date(year, 12, 31)
    else:
        end = date(year, month + 1, 1) - timedelta(days=1)
    return start, end


def period_bounds(period):
    if isinstance(period, tuple):
        return period
    if isinstance(period, date):
        return month_bounds(period.year, period.month)
    raise AttendanceError("الفترة غير معروفة.")


def attendance_summary(student, period):
    """العدّاد الوحيد. اليوم بلا علامة لا يدخل في الغياب."""
    start, end = period_bounds(period)
    marks = AttendanceMark.objects.filter(student=student, day__gte=start, day__lte=end)
    counts = {status: 0 for status, _label in AttendanceMark.Status.choices}
    absence_dates = []
    for mark in marks.order_by("day", "id"):
        counts[mark.status] = counts.get(mark.status, 0) + 1
        if mark.status == AttendanceMark.Status.ABSENT:
            absence_dates.append(mark.day)
    return {
        "present": counts[AttendanceMark.Status.PRESENT],
        "absent": counts[AttendanceMark.Status.ABSENT],
        "late": counts[AttendanceMark.Status.LATE],
        "excused": counts[AttendanceMark.Status.EXCUSED],
        "absence_dates": absence_dates,
        "start": start,
        "end": end,
    }


def edit_problem(user, day, today=None, reason=""):
    today = today or school_today()
    if day > today:
        return "لا يُسجَّل حضور ليوم لم يأتِ بعد."
    if not is_school_day(day):
        return "هذا اليوم ليس يوم دراسة."
    if (today - day).days <= edit_window_days():
        return ""
    if getattr(user, "role", "") == "admin":
        if not (reason or "").strip():
            return "تعديل يوم أقدم من المهلة يحتاج سببًا."
        return ""
    return "تعديل هذا اليوم للمدير فقط."


def roster(school_class, section, whole_class=False):
    from apps.academics.models import ClassSection

    sections = ClassSection.objects.filter(school_class=school_class).order_by("name", "id")
    students = Student.objects.filter(status=Student.Status.ACTIVE, school_class=school_class)
    if sections.exists():
        if section is None and not whole_class:
            students = students.none()
        elif section is not None:
            students = students.filter(section=section)
    return students.select_related("school_class", "section").order_by("given_name", "id"), sections


def absence_streaks(students, day):
    """أيام الغياب المتتالية حتى اليوم. اليوم بلا علامة لا يقطع السلسلة السابقة."""
    students = list(students)
    if not students:
        return {}
    start = day - timedelta(days=45)
    found = {}
    marks = AttendanceMark.objects.filter(student__in=students, day__gte=start, day__lte=day).values_list(
        "student_id", "day", "status"
    )
    for student_id, mark_day, status in marks:
        found.setdefault(student_id, {})[mark_day] = status
    names = set(school_day_names())
    holidays = list(Holiday.objects.filter(start_date__lte=day, end_date__gte=start))

    def school(cursor):
        if DAY_ORDER[cursor.weekday()] not in names:
            return False
        return not any(item.start_date <= cursor <= item.end_date for item in holidays)

    streaks = {}
    for student in students:
        marks_for = found.get(student.pk, {})
        streak = 0
        cursor = day
        for _ in range(50):
            if cursor < start:
                break
            if not school(cursor):
                cursor -= timedelta(days=1)
                continue
            status = marks_for.get(cursor)
            if status == AttendanceMark.Status.ABSENT:
                streak += 1
                cursor -= timedelta(days=1)
                continue
            if cursor == day and status is None:
                cursor -= timedelta(days=1)
                continue
            break
        streaks[student.pk] = streak
    return streaks


def month_absence_register(students, year, month):
    """غياب الشهر من العلامات المحفوظة: العدد والتواريخ والملاحظات."""
    start, end = month_bounds(year, month)
    marks = (
        AttendanceMark.objects.filter(
            student__in=students,
            day__gte=start,
            day__lte=end,
            status=AttendanceMark.Status.ABSENT,
        )
        .select_related("reason")
        .order_by("day", "id")
    )
    grouped = {}
    for mark in marks:
        bucket = grouped.setdefault(mark.student_id, {"dates": [], "notes": []})
        bucket["dates"].append(mark.day)
        note = (mark.note or "").strip()
        if note and note not in bucket["notes"]:
            bucket["notes"].append(note)
        if mark.reason_id and mark.reason.name not in bucket["notes"]:
            bucket["notes"].append(mark.reason.name)
    rows = []
    for student in students:
        found = grouped.get(student.pk, {"dates": [], "notes": []})
        count = len(found["dates"])
        rows.append(
            {
                "student": student,
                "count": count,
                "dates": found["dates"],
                "notes": " — ".join(found["notes"]),
                "repeat": count >= 3,
                "review_day": None if not found["dates"] else found["dates"][-1],
            }
        )
    return rows


def sync_monthly_absence(student, day):
    """عدد أيام الغياب في الشهر يُكتب على الصحيفة إن كانت موجودة."""
    from apps.academics.models import MonthlyReport

    count = attendance_summary(student, day)["absent"]
    MonthlyReport.objects.filter(student=student, year=day.year, month=day.month).update(absence_days=count)


def _payload(mark):
    return {
        "day": mark.day.isoformat(),
        "status": mark.status,
        "note": mark.note,
        "reason_id": mark.reason_id,
    }


@transaction.atomic
def save_register(user, day, students, posted, request, edit_reason=""):
    problem = edit_problem(user, day, reason=edit_reason)
    if problem:
        raise AttendanceError(problem)
    from apps.academics.audit import write_audit

    mark_all = posted.get("mark_all") == "present"
    allowed = {status for status, _label in AttendanceMark.Status.choices}
    changed = 0
    for student in students:
        raw = (posted.get(f"status-{student.pk}") or "").strip()
        if not raw and mark_all:
            raw = AttendanceMark.Status.PRESENT
        if not raw:
            continue
        if raw not in allowed:
            raise AttendanceError("حالة الحضور غير معروفة.")
        note = (posted.get(f"note-{student.pk}") or "").strip()
        reason_id = (posted.get(f"reason-{student.pk}") or "").strip()
        reason = None
        if raw == AttendanceMark.Status.EXCUSED and reason_id.isdigit():
            reason = ExcuseReason.objects.filter(pk=int(reason_id)).first()
        existing = AttendanceMark.objects.filter(student=student, day=day).first()
        before = None if existing is None else _payload(existing)
        if existing is None:
            mark = AttendanceMark(
                student=student,
                day=day,
                status=raw,
                note=note,
                reason=reason,
                recorded_by=user,
            )
            mark.save()
        else:
            if existing.status == raw and existing.note == note and existing.reason_id == (None if reason is None else reason.pk):
                continue
            existing.status = raw
            existing.note = note
            existing.reason = reason
            existing.recorded_by = user
            existing.save(update_fields=["status", "note", "reason", "recorded_by", "updated_at"])
            mark = existing
        after = _payload(mark)
        if (edit_reason or "").strip():
            after["edit_reason"] = edit_reason.strip()
        write_audit(
            user,
            "attendance_mark",
            "attendance_marks",
            mark.pk,
            old_value=before,
            new_value=after,
            request=request,
        )
        sync_monthly_absence(student, day)
        changed += 1
    return changed


def absence_link(family, student, day, template):
    choice = contact_choice(family)
    if not choice["valid"]:
        return "", choice
    text = render_message(
        template,
        {
            "family_name": family.family_name,
            "student_name": student.full_name,
            "date": format_when(day),
        },
    )
    return "https://wa.me/" + choice["number"] + "?text=" + quote(text), choice


def mark_notified(user, student, day):
    mark = AttendanceMark.objects.filter(student=student, day=day, status=AttendanceMark.Status.ABSENT).first()
    if mark is None:
        raise AttendanceError("لا يُعلَّم الإبلاغ إلا على غياب محفوظ.")
    notice, created = AbsenceNotice.objects.get_or_create(
        student=student,
        day=day,
        defaults={"notified_by": user, "notified_at": timezone.now()},
    )
    return notice, created
