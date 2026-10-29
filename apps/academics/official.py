"""ورقة التقييم الشهري الرسمية. المواد والأشهر ثابتة كما في ورقة المدرسة."""

from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from django.db import transaction

from apps.academics.audit import write_audit
from apps.academics.marks import approve_set, editable_items
from apps.academics.models import (
    ClassSection,
    ClassSubject,
    EvaluationItem,
    EvaluationMark,
    EvaluationSet,
    GradingMonth,
    GradingTerm,
    Mark,
    MarkSet,
    Program,
    RatingLabel,
    RatingScale,
    Subject,
)
from apps.academics.profile import NAME_AR, get_profile
from apps.academics.sheets import SheetError, publish_section
from apps.accounts.models import User
from apps.students.attendance import attendance_summary
from apps.students.models import Enrollment, Student
from apps.students.phones import normalize_phone

MINISTRY_TITLE = "تقرير المنهج الوزاري"
INTERNATIONAL_TITLE = "International Curriculum Report"
BEHAVIOR_TITLE = "التقييم السلوكي والحضور"
SIGN_TITLE = "الاعتمادات والتوقيعات"
RATING_WORDS = ("ممتاز", "جيد جدًا", "جيد", "مقبول")
BEHAVIOR_ROWS = (
    ("عدد أيام الغياب", "absence"),
    ("المشاركة في الحصة", "rating"),
    ("كتابة الواجبات", "rating"),
    ("السلوك", "rating"),
)
MINISTRY = (
    ("التربية الإسلامية", Decimal("12")),
    ("اللغة العربية", Decimal("24")),
    ("اللغة الإنجليزية", Decimal("12")),
    ("الرياضيات", Decimal("20")),
    ("الحاسوب", Decimal("4")),
    ("القرآن", None),
)
INTERNATIONAL = (
    ("English World", Decimal("30")),
    ("Jolly phonics", Decimal("10")),
    ("Math", Decimal("10")),
    ("Italian", Decimal("10")),
)
MONTHS = (
    ("أكتوبر", 10, 31, "October"),
    ("نوفمبر", 11, 30, "November"),
    ("ديسمبر", 12, 31, "December"),
    ("يناير", 1, 31, "January"),
    ("فبراير", 2, 28, "February"),
    ("مارس", 3, 31, "March"),
    ("أبريل", 4, 30, "April"),
    ("مايو", 5, 31, "May"),
    ("يونيو", 6, 30, "June"),
)
SIGNS = ("الإدارة المدرسية", "منسقة الامتحانات", "ولي الأمر")
LIBYA = ("دولة ليبيا", "وزارة التربية والتعليم")


class OfficialError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def year_label(year):
    raw = (year.name or "").replace("–", "-").replace("/", "-")
    parts = [part.strip() for part in raw.split("-") if part.strip()]
    if len(parts) >= 2:
        return f"{parts[0]} / {parts[1]}"
    return raw.strip()


def school_lines():
    profile = get_profile()
    arabic = (getattr(profile, "name_ar", "") or "").strip() or NAME_AR
    english = (getattr(profile, "name_en", "") or "").strip() or "Sunflower School"
    if english.upper() == "SUNFLOWER SCHOOL":
        english = "Sunflower School"
    return arabic, english


def _program(title, direction, position, show_total):
    row = Program.objects.filter(title=title).order_by("id").first()
    if row is None:
        return Program.objects.create(title=title, direction=direction, position=position, show_total=show_total)
    changed = []
    if row.direction != direction:
        row.direction = direction
        changed.append("direction")
    if row.show_total != show_total:
        row.show_total = show_total
        changed.append("show_total")
    if changed:
        row.save(update_fields=changed)
    return row


def _subject(name):
    row = Subject.objects.filter(name=name, grading_type=Subject.GradingType.NUMERIC).order_by("id").first()
    if row is None:
        row = Subject.objects.create(name=name, grading_type=Subject.GradingType.NUMERIC, is_active=True)
    return row


def _scale():
    scale = RatingScale.objects.filter(name=BEHAVIOR_TITLE).order_by("id").first()
    if scale is None:
        scale = RatingScale.objects.create(name=BEHAVIOR_TITLE)
    for position, text in enumerate(RATING_WORDS):
        RatingLabel.objects.get_or_create(scale=scale, text=text, defaults={"position": position})
    return scale


def _months(year):
    term = GradingTerm.objects.filter(academic_year=year).order_by("position", "id").first()
    if term is None:
        term = GradingTerm.objects.create(academic_year=year, name="الأول", position=0)
    rows = []
    for name, month_no, last, english in MONTHS:
        row = GradingMonth.objects.filter(academic_year=year, name=name).first()
        if row is None:
            actual_year = year.start_year if month_no >= 8 else year.start_year + 1
            row = GradingMonth.objects.create(
                academic_year=year,
                term=term,
                name=name,
                start_date=date(actual_year, month_no, 1),
                end_date=date(actual_year, month_no, last),
            )
        rows.append(row)
    return rows


def _section(year, school_class):
    row = ClassSection.objects.filter(year=year, school_class=school_class).order_by("id").first()
    if row is None:
        row = ClassSection.objects.create(year=year, school_class=school_class, name="أ")
    return row


@transaction.atomic
def prepare_official(year, school_class):
    """يربط مواد الورقة الرسمية بالصف والسنة. لا يغيّر موادًا أخرى."""
    if year is None or school_class is None:
        raise OfficialError("اختر السنة والصف.")
    ministry = _program(MINISTRY_TITLE, Program.Direction.RTL, 0, True)
    international = _program(INTERNATIONAL_TITLE, Program.Direction.LTR, 1, False)
    for position, (name, maximum) in enumerate(MINISTRY):
        _link(year, school_class, ministry, name, maximum, position)
    for position, (name, maximum) in enumerate(INTERNATIONAL):
        _link(year, school_class, international, name, maximum, position)
    scale = _scale()
    for position, (name, source) in enumerate(BEHAVIOR_ROWS):
        if source == "absence":
            row = EvaluationItem.objects.filter(
                academic_year=year, school_class=school_class, source="absence"
            ).first()
            if row is None:
                EvaluationItem.objects.create(
                    academic_year=year,
                    school_class=school_class,
                    name=name,
                    source="absence",
                    position=position,
                    show_on_report=True,
                )
            elif row.name != name or row.position != position:
                row.name = name
                row.position = position
                row.show_on_report = True
                row.save(update_fields=["name", "position", "show_on_report"])
            continue
        row = EvaluationItem.objects.filter(academic_year=year, school_class=school_class, name=name).first()
        if row is None:
            EvaluationItem.objects.create(
                academic_year=year,
                school_class=school_class,
                name=name,
                rating_scale=scale,
                position=position,
                show_on_report=True,
            )
        elif row.rating_scale_id != scale.pk:
            row.rating_scale = scale
            row.position = position
            row.save(update_fields=["rating_scale", "position"])
    _months(year)
    section = _section(year, school_class)
    missing = Enrollment.objects.filter(
        academic_year=year, school_class=school_class, section__isnull=True
    ).exclude(status=Enrollment.Status.REVERTED)
    student_ids = list(missing.values_list("student_id", flat=True))
    missing.update(section=section)
    Student.objects.filter(pk__in=student_ids, section__isnull=True).update(section=section)


def _link(year, school_class, program, name, maximum, position):
    subject = _subject(name)
    row = ClassSubject.objects.filter(
        academic_year=year, school_class=school_class, program=program, subject=subject
    ).first()
    if row is None:
        ClassSubject.objects.create(
            academic_year=year,
            school_class=school_class,
            program=program,
            subject=subject,
            final_grade=maximum,
            position=position,
        )
        return
    changed = []
    if row.final_grade != maximum:
        row.final_grade = maximum
        changed.append("final_grade")
    if row.position != position:
        row.position = position
        changed.append("position")
    if changed:
        row.save(update_fields=changed)


def class_roster(school_class, year):
    return list(
        Enrollment.objects.filter(
            academic_year=year,
            school_class=school_class,
            status=Enrollment.Status.ACTIVE,
            student__status=Student.Status.ACTIVE,
        )
        .select_related("student", "student__family", "section")
        .order_by("student__given_name", "student_id")
    )


def official_month(year, month_id):
    """شهر من السنة المختارة. لا يُقفل الاختيار على أكتوبر/نوفمبر."""
    if year is None or not str(month_id or "").isdigit():
        return None
    return GradingMonth.objects.filter(academic_year=year, pk=int(month_id)).first()


def entry_choices(school_class, year):
    choices = []
    for title, rows in ((MINISTRY_TITLE, MINISTRY), (INTERNATIONAL_TITLE, INTERNATIONAL)):
        program = Program.objects.filter(title=title).order_by("id").first()
        if program is None:
            continue
        for name, maximum in rows:
            row = (
                ClassSubject.objects.filter(
                    academic_year=year, school_class=school_class, program=program, subject__name=name
                )
                .select_related("subject")
                .first()
            )
            if row is None:
                continue
            choices.append(
                {
                    "key": f"s-{row.pk}",
                    "name": name,
                    "maximum": maximum,
                    "kind": "number",
                    "row": row,
                }
            )
    for name, source in BEHAVIOR_ROWS:
        if source == "absence":
            continue
        item = EvaluationItem.objects.filter(academic_year=year, school_class=school_class, name=name).first()
        if item is None:
            continue
        choices.append({"key": f"e-{item.pk}", "name": name, "maximum": None, "kind": "rating", "item": item})
    return choices


def _shown(value):
    if value is None:
        return ""
    text = format(Decimal(value).quantize(Decimal("0.001")), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _mark_value(student, subject_row, month):
    if subject_row is None or month is None:
        return None
    mark = Mark.objects.filter(student=student, class_subject=subject_row, month=month, state=Mark.State.ENTERED).first()
    return None if mark is None else mark.value


def paper_for(student, school_class, year):
    months = []
    for name, _month_no, _last, english in MONTHS:
        months.append(GradingMonth.objects.filter(academic_year=year, name=name).first())
    ministry_program = Program.objects.filter(title=MINISTRY_TITLE).order_by("id").first()
    international_program = Program.objects.filter(title=INTERNATIONAL_TITLE).order_by("id").first()

    def subject_rows(program, catalog):
        built = []
        month_sums = [Decimal("0")] * len(months)
        seen = [False] * len(months)
        final_sum = Decimal("0")
        for name, maximum in catalog:
            row = None
            if program is not None:
                row = ClassSubject.objects.filter(
                    academic_year=year, school_class=school_class, program=program, subject__name=name
                ).first()
            cells = []
            for index, month in enumerate(months):
                value = _mark_value(student, row, month)
                cells.append(_shown(value))
                if value is not None:
                    month_sums[index] += value
                    seen[index] = True
            if maximum is not None:
                final_sum += maximum
            built.append({"name": name, "final": "" if maximum is None else _shown(maximum), "cells": cells})
        return built, month_sums, seen, final_sum

    ministry, sums, seen, final_sum = subject_rows(ministry_program, MINISTRY)
    international, _unused_sums, _unused_seen, _unused_final = subject_rows(international_program, INTERNATIONAL)
    behavior = []
    for name, source in BEHAVIOR_ROWS:
        cells = []
        for month in months:
            if month is None:
                cells.append("")
                continue
            if source == "absence":
                cells.append(str(attendance_summary(student, (month.start_date, month.end_date))["absent"]))
                continue
            mark = (
                EvaluationMark.objects.filter(
                    student=student,
                    item__name=name,
                    item__school_class=school_class,
                    item__academic_year=year,
                    month=month,
                )
                .select_related("rating_label")
                .first()
            )
            cells.append("" if mark is None or mark.rating_label_id is None else mark.rating_label.text)
        behavior.append({"name": name, "cells": cells})
    arabic, english = school_lines()
    return {
        "school_ar": arabic,
        "school_en": english,
        "libya": LIBYA,
        "title": "تقرير تقييم شهري",
        "year_label": year_label(year),
        "student_name": student.full_name,
        "class_name": school_class.name,
        "months": [item[0] for item in MONTHS],
        "english_months": [item[3] for item in MONTHS],
        "ministry_title": MINISTRY_TITLE,
        "ministry": ministry,
        "ministry_total_final": _shown(final_sum),
        "ministry_totals": [_shown(amount) if flag else "" for amount, flag in zip(sums, seen)],
        "international_title": INTERNATIONAL_TITLE,
        "international": international,
        "behavior_title": BEHAVIOR_TITLE,
        "behavior": behavior,
        "sign_title": SIGN_TITLE,
        "signs": SIGNS,
    }


def entry_lines(enrollments, month, choice):
    lines = []
    for enrollment in enrollments:
        student = enrollment.student
        grade = ""
        note = ""
        if choice["kind"] == "number":
            mark = Mark.objects.filter(student=student, class_subject=choice["row"], month=month).first()
            if mark is not None and mark.state == Mark.State.ENTERED and mark.value is not None:
                grade = _shown(mark.value)
            if mark is not None:
                note = mark.note
        else:
            mark = EvaluationMark.objects.filter(student=student, item=choice["item"], month=month).select_related("rating_label").first()
            if mark is not None and mark.rating_label_id is not None:
                grade = mark.rating_label.text
            if mark is not None:
                note = mark.note
        lines.append({"student": student, "grade": grade, "note": note})
    return lines


def _parse_number(raw, maximum, student_name):
    text = (raw or "").strip().replace("٫", ".").replace(",", ".")
    if not text:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise OfficialError(f"{student_name}: الدرجة رقم.") from exc
    if amount < 0:
        raise OfficialError(f"{student_name}: الدرجة لا تكون سالبة.")
    if amount.as_tuple().exponent < -3:
        raise OfficialError(f"{student_name}: الدرجة حتى ثلاثة أرقام عشرية.")
    amount = amount.quantize(Decimal("0.001"))
    if maximum is not None and amount > maximum:
        raise OfficialError(f"{student_name}: الدرجة أكبر من الدرجة النهائية.")
    return amount


@transaction.atomic
def save_entry(user, enrollments, month, choice, posted, request):
    if month is None or month.status != GradingMonth.Status.OPEN:
        raise OfficialError("الشهر مغلق.")
    by_id = {row.student_id: row for row in enrollments}
    default_section = _section(month.academic_year, enrollments[0].school_class) if enrollments else None
    for student_id, grade, note in posted:
        enrollment = by_id.get(student_id)
        if enrollment is None:
            raise OfficialError("طالب خارج هذا الصف.")
        note = (note or "").strip()
        if len(note) > 200:
            raise OfficialError("الملاحظة أطول من الحد.")
        student = enrollment.student
        section = enrollment.section or default_section
        if choice["kind"] == "number":
            locked = MarkSet.objects.filter(
                section=section, class_subject=choice["row"], month=month, status=MarkSet.Status.APPROVED
            ).exists()
            if locked:
                raise OfficialError("هذه الدرجات معتمدة.")
            amount = _parse_number(grade, choice["maximum"], student.full_name)
            existing = Mark.objects.filter(student=student, class_subject=choice["row"], month=month).first()
            if amount is None:
                if existing is not None:
                    existing.delete()
                continue
            mark, _created = Mark.objects.update_or_create(
                student=student,
                class_subject=choice["row"],
                month=month,
                defaults={"state": Mark.State.ENTERED, "value": amount, "rating_label": None, "note": note},
            )
            write_audit(
                user,
                "save_mark",
                "marks",
                mark.pk,
                new_value={"value": str(amount), "note": note},
                request=request,
            )
            continue
        locked = EvaluationSet.objects.filter(section=section, month=month, status=EvaluationSet.Status.APPROVED).exists()
        if locked:
            raise OfficialError("هذا التقويم معتمد.")
        word = (grade or "").strip()
        existing = EvaluationMark.objects.filter(student=student, item=choice["item"], month=month).first()
        if not word:
            if existing is not None:
                existing.delete()
            continue
        label = RatingLabel.objects.filter(scale=choice["item"].rating_scale, text=word).first()
        if label is None:
            raise OfficialError(f"{student.full_name}: التقدير ليس من قائمة السلوك.")
        mark, _created = EvaluationMark.objects.update_or_create(
            student=student,
            item=choice["item"],
            month=month,
            defaults={"rating_label": label, "note": note},
        )
        write_audit(user, "save_evaluation", "evaluation_marks", mark.pk, new_value={"label": word, "note": note}, request=request)


@transaction.atomic
def publish_class(user, school_class, year, month, request):
    if not user.has_role(User.Role.ADMIN, User.Role.EXAMS):
        raise OfficialError("اعتماد الصحيفة للمدير ومنسقة الامتحانات.")
    if month is None or month.academic_year_id != year.pk:
        raise OfficialError("اختر شهراً من السنة الدراسية النشطة.")
    sections = list(ClassSection.objects.filter(year=year, school_class=school_class))
    if not sections:
        raise OfficialError("لا شعبة لهذا الصف.")
    subjects = list(ClassSubject.objects.filter(academic_year=year, school_class=school_class))
    if not subjects:
        raise OfficialError("مواد الصحيفة غير جاهزة.")
    try:
        for section in sections:
            for subject in subjects:
                row, _created = MarkSet.objects.get_or_create(section=section, class_subject=subject, month=month)
                if row.status != MarkSet.Status.APPROVED:
                    approve_set(user, row, request)
            if editable_items(section, month):
                evaluation, _created = EvaluationSet.objects.get_or_create(section=section, month=month)
                if evaluation.status != EvaluationSet.Status.APPROVED:
                    approve_set(user, evaluation, request)
            publish_section(user, section, month, request)
    except SheetError as exc:
        raise OfficialError(exc.message) from exc


def whatsapp_links(enrollments, month):
    from apps.academics.sheets import notice_text

    rows = []
    for enrollment in enrollments:
        student = enrollment.student
        family = student.family
        number, valid = normalize_phone(
            "" if family is None else (family.whatsapp_number or family.father_phone or "")
        )
        try:
            text = notice_text(student, month)
        except SheetError:
            text = f"ولي الأمر، صحيفة {student.full_name} لشهر {month.name} جاهزة في بوابة المدرسة."
        link = ""
        if valid and number:
            link = "https://wa.me/" + number + "?text=" + quote(text)
        rows.append({"student": student, "link": link})
    return rows
