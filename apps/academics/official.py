"""أدوات رصد الدرجات وتجهيز الصحائف الرسمية."""
import calendar

from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from django.db import transaction

from apps.academics.audit import write_audit
from apps.academics.marks import absent_counts_as_zero, approve_set, editable_items, student_month_summary
from apps.academics.models import (
    ClassSection,
    ClassSubject,
    ClassReportSettings,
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
    ReportFinalDecision,
    ReportSnapshot,
    Subject,
)
from apps.academics.profile import NAME_AR, get_profile, logo_url
from apps.academics.sheets import (
    SheetError,
    load_template,
    programs_for,
    publish_section,
    section_ready,
    template_payload,
)
from apps.academics.structure_lock import record_first_mark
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


def _section(year, school_class):
    row = ClassSection.objects.filter(year=year, school_class=school_class).order_by("id").first()
    if row is None:
        row = ClassSection.objects.create(year=year, school_class=school_class, name="أ")
    return row


CALENDAR_MONTHS = (
    (1, "يناير"),
    (2, "فبراير"),
    (3, "مارس"),
    (4, "أبريل"),
    (5, "مايو"),
    (6, "يونيو"),
    (7, "يوليو"),
    (8, "أغسطس"),
    (9, "سبتمبر"),
    (10, "أكتوبر"),
    (11, "نوفمبر"),
    (12, "ديسمبر"),
)


def ensure_year_months(year):
    if year is None:
        return []
    existing = list(GradingMonth.objects.filter(academic_year=year))
    existing_nums = {row.start_date.month for row in existing}
    existing_names = {row.name for row in existing}
    term = GradingTerm.objects.filter(academic_year=year).order_by("position", "id").first()
    if term is None:
        term = GradingTerm.objects.create(academic_year=year, name="الأول", position=0)
    for month_no, name in CALENDAR_MONTHS:
        if month_no in existing_nums or name in existing_names:
            continue
        actual_year = year.start_year if month_no >= 9 else year.start_year + 1
        last_day = calendar.monthrange(actual_year, month_no)[1]
        GradingMonth.objects.create(
            academic_year=year,
            term=term,
            name=name,
            start_date=date(actual_year, month_no, 1),
            end_date=date(actual_year, month_no, last_day),
        )
    return sorted(
        GradingMonth.objects.filter(academic_year=year),
        key=lambda row: (row.start_date.month, row.id),
    )

@transaction.atomic
def prepare_official(year, school_class):
    """يجهّز بيانات الرصد المساندة دون إنشاء مواد أو تعديل هيكل الصف."""
    if year is None or school_class is None:
        raise OfficialError("اختر السنة والصف.")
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
    if not GradingMonth.objects.filter(academic_year=year).exists():
        raise OfficialError("أضف أشهر السنة من إعداد الفصول والشهور قبل الرصد.")
    section = _section(year, school_class)
    missing = Enrollment.objects.filter(
        academic_year=year, school_class=school_class, section__isnull=True
    ).exclude(status=Enrollment.Status.REVERTED)
    student_ids = list(missing.values_list("student_id", flat=True))
    missing.update(section=section)
    Student.objects.filter(pk__in=student_ids, section__isnull=True).update(section=section)


@transaction.atomic
def seed_default_subjects(year, school_class):
    """إضافة المواد الافتراضية الناقصة اختياريًا دون تعديل تخصيص موجود."""
    if year is None or school_class is None:
        raise OfficialError("اختر السنة والصف.")
    for title, direction, position, show_total, catalog in (
        (MINISTRY_TITLE, Program.Direction.RTL, 0, True, MINISTRY),
        (INTERNATIONAL_TITLE, Program.Direction.LTR, 1, False, INTERNATIONAL),
    ):
        program = _program(title, direction, position, show_total)
        for subject_position, (name, maximum) in enumerate(catalog):
            subject = _subject(name)
            ClassSubject.objects.get_or_create(
                academic_year=year,
                school_class=school_class,
                program=program,
                subject=subject,
                defaults={"final_grade": maximum, "position": subject_position},
            )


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
    if school_class is None or year is None:
        return []
    choices = []
    rows = (
        ClassSubject.objects.filter(academic_year=year, school_class=school_class)
        .select_related("subject", "program", "rating_scale")
        .prefetch_related("rating_scale__labels")
        .order_by("program__position", "program_id", "position", "id")
    )
    for row in rows:
        rating = row.subject.grading_type == Subject.GradingType.RATING
        choices.append(
            {
                "key": f"s-{row.pk}",
                "name": row.subject.name,
                "maximum": row.final_grade,
                "kind": "rating" if rating else "number",
                "row": row,
                "ratings": (
                    [
                        {"value": label.text, "text": label.text}
                        for label in row.rating_scale.labels.order_by("position", "id")
                    ]
                    if rating and row.rating_scale_id
                    else []
                ),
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


def _report_months(year, report_type, month=None, term=None):
    if report_type == ReportSnapshot.ReportType.MONTHLY:
        if month is None or month.academic_year_id != year.pk:
            raise OfficialError("اختر شهرًا من السنة الدراسية المحددة.")
        return [month]
    if report_type == ReportSnapshot.ReportType.MIDTERM:
        if term is None or term.academic_year_id != year.pk:
            raise OfficialError("اختر فترة من السنة الدراسية المحددة.")
        rows = list(GradingMonth.objects.filter(academic_year=year, term=term).order_by("start_date", "id"))
        if not rows:
            raise OfficialError("لا توجد أشهر مضافة لهذه الفترة.")
        return rows
    if report_type == ReportSnapshot.ReportType.FINAL:
        rows = list(GradingMonth.objects.filter(academic_year=year).order_by("start_date", "id"))
        if not rows:
            raise OfficialError("لا توجد أشهر مضافة لهذه السنة.")
        return rows
    raise OfficialError("نوع الصحيفة غير معروف.")


def report_types_for(school_class, year):
    config = ClassReportSettings.objects.filter(school_class=school_class, academic_year=year).first()
    if config is None:
        return list(ReportSnapshot.ReportType.values)
    return [value for value in config.enabled_types if value in ReportSnapshot.ReportType.values]


def _mark_display(mark, absent_zero):
    if mark is None:
        return ""
    if mark.state == Mark.State.ENTERED:
        if mark.rating_label_id:
            return mark.rating_label.text
        return _shown(mark.value)
    if mark.state == Mark.State.ABSENT:
        return "0" if absent_zero else "غائب"
    if mark.state == Mark.State.EXEMPT:
        return "معفى"
    return ""


def _numeric_result(student, subject_row, months, absent_zero):
    if subject_row.final_grade is None:
        return None, Decimal("0"), Decimal("0")
    total = Decimal("0")
    maximum = Decimal("0")
    marks = {
        row.month_id: row
        for row in Mark.objects.filter(student=student, class_subject=subject_row, month__in=months)
        .select_related("rating_label")
    }
    for month in months:
        mark = marks.get(month.pk)
        state = "" if mark is None else mark.state
        if state in (Mark.State.EXEMPT, Mark.State.ABSENT) and (state == Mark.State.EXEMPT or not absent_zero):
            continue
        maximum += subject_row.final_grade
        if state == Mark.State.ENTERED and mark.value is not None:
            total += mark.value
    result = None if maximum == 0 else (total * subject_row.final_grade / maximum).quantize(Decimal("0.001"))
    return result, total, maximum


def _overall_result(student, school_class, year, months):
    earned = Decimal("0")
    possible = Decimal("0")
    programs = programs_for(school_class, year)
    for month in months:
        for program in programs:
            summary = student_month_summary(student, month, program)
            if summary["total"] is None or summary["maximum"] is None:
                continue
            earned += summary["total"]
            possible += summary["maximum"]
    percentage = None if possible <= 0 else (earned * Decimal("100") / possible).quantize(Decimal("0.01"))
    return earned, possible, percentage


def paper_for(student, school_class, year, report_type=ReportSnapshot.ReportType.MONTHLY, month=None, term=None, selected_months=None):
    months = list(selected_months) if selected_months else _report_months(year, report_type, month, term)
    template = load_template()
    if template is None:
        raise OfficialError("قالب الصحيفة غير محفوظ.")
    template_data = template_payload(template)
    absent_zero = absent_counts_as_zero()
    numeric_rows = ClassSubject.objects.filter(
        academic_year=year,
        school_class=school_class,
        subject__grading_type=Subject.GradingType.NUMERIC,
    ).exists()
    if numeric_rows and absent_zero is None:
        raise OfficialError("إعداد احتساب الغياب في الدرجات غير محفوظ.")

    profile = get_profile()
    enrollment = (
        Enrollment.objects.filter(student=student, academic_year=year, school_class=school_class)
        .exclude(status=Enrollment.Status.REVERTED)
        .select_related("section")
        .first()
    )
    section_name = "" if enrollment is None or enrollment.section is None else enrollment.section.name
    columns = [
        {"name": month_row.name, "months": [month_row]}
        for month_row in months
    ]
    if report_type == ReportSnapshot.ReportType.FINAL:
        columns = [
            {
                "name": term_row.name,
                "months": [item for item in months if item.term_id == term_row.pk],
            }
            for term_row in GradingTerm.objects.filter(academic_year=year).order_by("position", "id")
        ]

    program_tables = []
    for program in programs_for(school_class, year):
        table_rows = []
        subject_rows = (
            ClassSubject.objects.filter(academic_year=year, school_class=school_class, program=program)
            .select_related("subject", "rating_scale")
            .order_by("position", "id")
        )
        for subject_row in subject_rows:
            rating = subject_row.subject.grading_type == Subject.GradingType.RATING
            marks = {
                row.month_id: row
                for row in Mark.objects.filter(
                    student=student,
                    class_subject=subject_row,
                    month__in=months,
                ).select_related("rating_label")
            }
            cells = []
            if report_type == ReportSnapshot.ReportType.FINAL:
                for column in columns:
                    if rating:
                        choices = [marks[item.pk].rating_label.text for item in column["months"] if item.pk in marks and marks[item.pk].rating_label_id]
                        cells.append(choices[-1] if choices else "")
                    else:
                        result, _total, _maximum = _numeric_result(student, subject_row, column["months"], absent_zero)
                        cells.append(_shown(result))
            else:
                for month_row in months:
                    cells.append(_mark_display(marks.get(month_row.pk), absent_zero))
            result, _total, _maximum = _numeric_result(student, subject_row, months, absent_zero) if not rating else (None, Decimal("0"), Decimal("0"))
            notes = []
            for month_row in months:
                mark = marks.get(month_row.pk)
                if mark is not None and mark.note and mark.note not in notes:
                    notes.append(mark.note)
            table_rows.append(
                {
                    "name": subject_row.subject.name,
                    "final": _shown(subject_row.final_grade),
                    "cells": cells,
                    "period_grade": _shown(result),
                    "rating": "",
                    "note": "؛ ".join(notes),
                    "is_rating": rating,
                    "rating_scale": "" if subject_row.rating_scale_id is None else subject_row.rating_scale.name,
                }
            )
        program_tables.append(
            {
                "title": program.title,
                "direction": program.direction,
                "show_total": program.show_total,
                "rows": table_rows,
            }
        )

    behavior = []
    if template.show_evaluation:
        items = EvaluationItem.objects.filter(
            academic_year=year,
            school_class=school_class,
            show_on_report=True,
        ).order_by("position", "id")
        for item in items:
            cells = []
            for month_row in months:
                if item.source == "absence":
                    cells.append(str(attendance_summary(student, (month_row.start_date, month_row.end_date))["absent"]))
                    continue
                mark = (
                    EvaluationMark.objects.filter(student=student, item=item, month=month_row)
                    .select_related("rating_label")
                    .first()
                )
                cells.append("" if mark is None or mark.rating_label_id is None else mark.rating_label.text)
            behavior.append({"name": item.name, "cells": cells})

    attendance = {"present": 0, "absent": 0, "late": 0, "excused": 0}
    if months:
        summary = attendance_summary(student, (min(item.start_date for item in months), max(item.end_date for item in months)))
        attendance = {key: summary[key] for key in attendance}
    total, maximum, percentage = _overall_result(student, school_class, year, months)
    decision = ""
    decision_value = ""
    decision_subjects = ""
    if report_type == ReportSnapshot.ReportType.FINAL and percentage is not None:
        if percentage >= Decimal("50"):
            decision = "ناجح"
        else:
            stored = ReportFinalDecision.objects.filter(student=student, academic_year=year).first()
            decision = "قرار إداري مطلوب" if stored is None else stored.get_decision_display()
            decision_value = "" if stored is None else stored.decision
            decision_subjects = "" if stored is None else stored.second_round_subjects
    year_label_text = year_label(year)
    type_labels = {
        ReportSnapshot.ReportType.MONTHLY: "شهرية",
        ReportSnapshot.ReportType.MIDTERM: "نصفية",
        ReportSnapshot.ReportType.FINAL: "نهائية",
    }
    period_label = (
        month.name
        if report_type == ReportSnapshot.ReportType.MONTHLY and month is not None
        else term.name
        if report_type == ReportSnapshot.ReportType.MIDTERM and term is not None
        else "العام الدراسي"
    )
    family = student.family
    guardian_name = ""
    if family is not None:
        guardian_name = " ".join(
            value for value in (family.father_name, family.grandfather_name, family.family_name) if value
        )
    arabic, english = school_lines()
    return {
        "report_type": report_type,
        "report_type_label": type_labels[report_type],
        "period_label": period_label,
        "school_ar": arabic,
        "school_en": english,
        "logo_url": logo_url(profile),
        "header_lines": template_data["header_lines"],
        "title": f"{template_data['title']} — {type_labels[report_type]}",
        "year_label": year_label_text,
        "student_name": student.full_name,
        "student_number": student.number,
        "guardian_name": guardian_name,
        "class_name": school_class.name,
        "section_name": section_name,
        "template": template_data,
        "columns": [column["name"] for column in columns],
        "month_names": [month_row.name for month_row in months],
        "program_tables": program_tables,
        "behavior_title": template_data["evaluation_title"],
        "behavior": behavior,
        "total": f"{_shown(total)} / {_shown(maximum)}",
        "percentage": "" if percentage is None else _shown(percentage),
        "overall_rating": "",
        "attendance": attendance,
        "decision": decision,
        "decision_value": decision_value,
        "decision_subjects": decision_subjects,
        "show_evaluation": template.show_evaluation,
        "show_average": template.show_average,
        "show_rank": template.show_rank,
        "signatures": [
            template.signoff_homeroom,
            template.signoff_registrar,
            template.signoff_admin,
            template.signoff_parent,
        ],
        "sign_title": SIGN_TITLE,
    }


def entry_lines(enrollments, month, choice):
    lines = []
    for enrollment in enrollments:
        student = enrollment.student
        grade = ""
        note = ""
        if "row" in choice:
            mark = Mark.objects.filter(student=student, class_subject=choice["row"], month=month).first()
            if mark is not None and mark.state == Mark.State.ENTERED:
                if choice["kind"] == "rating" and mark.rating_label_id:
                    grade = mark.rating_label.text
                elif mark.value is not None:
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
        if "row" in choice and choice["kind"] == "number":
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
        if "row" in choice:
            locked = MarkSet.objects.filter(
                section=section, class_subject=choice["row"], month=month, status=MarkSet.Status.APPROVED
            ).exists()
            if locked:
                raise OfficialError("هذه الدرجات معتمدة.")
            word = (grade or "").strip()
            existing = Mark.objects.filter(student=student, class_subject=choice["row"], month=month).first()
            if not word:
                if existing is not None:
                    existing.delete()
                continue
            label = RatingLabel.objects.filter(scale=choice["row"].rating_scale, text=word).first()
            if label is None:
                raise OfficialError(f"{student.full_name}: التقدير ليس من سلم المادة.")
            mark, _created = Mark.objects.update_or_create(
                student=student,
                class_subject=choice["row"],
                month=month,
                defaults={
                    "state": Mark.State.ENTERED,
                    "value": None,
                    "rating_label": label,
                    "note": note,
                },
            )
            record_first_mark(month.academic_year)
            write_audit(
                user,
                "save_mark",
                "marks",
                mark.pk,
                new_value={"rating": label.text, "note": note},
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
        record_first_mark(month.academic_year)
        write_audit(user, "save_evaluation", "evaluation_marks", mark.pk, new_value={"label": word, "note": note}, request=request)


@transaction.atomic
def publish_class(
    user,
    school_class,
    year,
    month,
    request,
    report_type=ReportSnapshot.ReportType.MONTHLY,
    term=None,
):
    if not user.has_role(User.Role.ADMIN, User.Role.EXAMS):
        raise OfficialError("اعتماد الصحيفة للمدير ومنسقة الامتحانات.")
    if report_type not in report_types_for(school_class, year):
        raise OfficialError("نوع الصحيفة غير مفعّل لهذا الصف والسنة.")
    months = _report_months(year, report_type, month, term)
    sections = list(ClassSection.objects.filter(year=year, school_class=school_class))
    if not sections:
        raise OfficialError("لا شعبة لهذا الصف.")
    subjects = list(ClassSubject.objects.filter(academic_year=year, school_class=school_class))
    if not subjects:
        raise OfficialError("مواد الصحيفة غير جاهزة.")
    try:
        if report_type == ReportSnapshot.ReportType.MONTHLY:
            for section in sections:
                for subject in subjects:
                    row, _created = MarkSet.objects.get_or_create(
                        section=section,
                        class_subject=subject,
                        month=month,
                    )
                    if row.status != MarkSet.Status.APPROVED:
                        approve_set(user, row, request)
                if editable_items(section, month):
                    evaluation, _created = EvaluationSet.objects.get_or_create(section=section, month=month)
                    if evaluation.status != EvaluationSet.Status.APPROVED:
                        approve_set(user, evaluation, request)
                created = publish_section(user, section, month, request)
                template = load_template()
                for snapshot in created:
                    paper = paper_for(
                        snapshot.student,
                        school_class,
                        year,
                        report_type=report_type,
                        month=month,
                    )
                    snapshot.payload = {**snapshot.payload, "official_paper": paper}
                    snapshot.template_version = 1 if template is None else template.version
                    snapshot.save(update_fields=["payload", "template_version"])
        else:
            for section in sections:
                for month_row in months:
                    for subject in subjects:
                        row, _created = MarkSet.objects.get_or_create(
                            section=section,
                            class_subject=subject,
                            month=month_row,
                        )
                        if row.status != MarkSet.Status.APPROVED:
                            approve_set(user, row, request)
                    if editable_items(section, month_row):
                        evaluation, _created = EvaluationSet.objects.get_or_create(section=section, month=month_row)
                        if evaluation.status != EvaluationSet.Status.APPROVED:
                            approve_set(user, evaluation, request)
                    if not section_ready(section, month_row):
                        raise OfficialError(f"الشعبة {section.name}: لا يمكن نشر الفترة قبل اكتمال الاعتماد.")
                roster = [
                    item
                    for item in class_roster(school_class, year)
                    if item.section_id == section.pk
                ]
                if not roster:
                    continue
                for enrollment in roster:
                    existing = ReportSnapshot.objects.filter(
                        student=enrollment.student,
                        report_type=report_type,
                        term=term if report_type == ReportSnapshot.ReportType.MIDTERM else None,
                        academic_year=year if report_type == ReportSnapshot.ReportType.FINAL else None,
                        is_current=True,
                    ).first()
                    if existing is not None:
                        raise OfficialError("هذه الصحيفة منشورة بالفعل. لا تُعدّل النسخة المنشورة.")
                    paper = paper_for(
                        enrollment.student,
                        school_class,
                        year,
                        report_type=report_type,
                        term=term,
                    )
                    if (
                        report_type == ReportSnapshot.ReportType.FINAL
                        and paper["percentage"]
                        and Decimal(paper["percentage"]) < Decimal("50")
                        and not paper["decision_value"]
                    ):
                        raise OfficialError(
                            f"{enrollment.student.full_name}: حددي الدور الثاني أو الرسوب قبل نشر الصحيفة النهائية."
                        )
                    template = load_template()
                    ReportSnapshot.objects.create(
                        student=enrollment.student,
                        section=section,
                        report_type=report_type,
                        academic_year=year,
                        term=term if report_type == ReportSnapshot.ReportType.MIDTERM else None,
                        month=None,
                        version=1,
                        is_current=True,
                        payload={"official_paper": paper},
                        template_version=1 if template is None else template.version,
                        published_by=user,
                    )
    except SheetError as exc:
        raise OfficialError(exc.message) from exc
    write_audit(
        user,
        "publish_official_reports",
        "report_snapshots",
        f"{school_class.pk}:{year.pk}",
        new_value={
            "report_type": report_type,
            "month": None if month is None else month.pk,
            "term": None if term is None else term.pk,
            "sections": [row.pk for row in sections],
        },
        request=request,
    )


@transaction.atomic
def save_final_decision(user, student, school_class, year, decision, subjects, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise OfficialError("القرار النهائي للمدير فقط.")
    if decision not in ReportFinalDecision.Decision.values:
        raise OfficialError("اختر قرارًا صحيحًا.")
    if decision == ReportFinalDecision.Decision.SECOND_ROUND and not (subjects or "").strip():
        raise OfficialError("حددي مواد الدور الثاني.")
    months = _report_months(year, ReportSnapshot.ReportType.FINAL)
    if ReportSnapshot.objects.filter(
        student=student,
        academic_year=year,
        report_type=ReportSnapshot.ReportType.FINAL,
        is_current=True,
    ).exists():
        raise OfficialError("الصحيفة النهائية منشورة وثابتة. استخدمي إعادة إصدار رسمية لتعديل القرار.")
    percentage = _overall_result(student, school_class, year, months)[2]
    if percentage is None or percentage >= Decimal("50"):
        raise OfficialError("القرار اليدوي متاح فقط لمن كانت نسبته أقل من 50٪.")
    subjects = (subjects or "").strip()
    existing = ReportFinalDecision.objects.filter(student=student, academic_year=year).first()
    old = (
        None
        if existing is None
        else {"decision": existing.decision, "second_round_subjects": existing.second_round_subjects}
    )
    row, _created = ReportFinalDecision.objects.update_or_create(
        student=student,
        academic_year=year,
        defaults={
            "school_class": school_class,
            "decision": decision,
            "second_round_subjects": subjects if decision == ReportFinalDecision.Decision.SECOND_ROUND else "",
            "updated_by": user,
        },
    )
    write_audit(
        user,
        "save_report_final_decision",
        "report_final_decisions",
        row.pk,
        old_value=old,
        new_value={
            "decision": row.decision,
            "second_round_subjects": row.second_round_subjects,
            "student": student.pk,
            "academic_year": year.pk,
        },
        request=request,
    )
    return row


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
