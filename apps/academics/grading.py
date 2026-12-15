"""هيكل التقدير وتوزيع المعلمين. المجاميع اللاحقة تمر من program_total_max."""

from decimal import Decimal, InvalidOperation

from django.db import transaction

from apps.academics.audit import write_audit
from apps.academics.models import (
    AssignmentCopyFlag,
    ClassProgram,
    ClassSection,
    ClassSubject,
    EvaluationItem,
    GradingMonth,
    GradingTerm,
    HomeroomTeacher,
    Mark,
    SchoolSetting,
    Subject,
    TeacherAssignment,
)
from apps.academics.structure_lock import StructureLockError, require_structure_editable
from apps.accounts.models import User

TERM_COUNT_KEY = "grading_term_count"
ABSENCE_SOURCE = "absence"
ABSENCE_INITIAL_NAME = "أيام الغياب"
MONEY = Decimal("0.001")
ZERO = Decimal("0.000")


class GradingError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _money(value):
    return Decimal(value).quantize(MONEY)


def _amount(raw):
    try:
        return _money(str(raw).strip().replace(",", "."))
    except (InvalidOperation, AttributeError):
        raise GradingError("الرقم غير مفهوم.") from None


def term_count_setting():
    row = SchoolSetting.objects.filter(key=TERM_COUNT_KEY).first()
    if row is None or not (row.value or "").strip():
        return None
    try:
        value = int(row.value)
    except ValueError:
        return None
    if value <= 0:
        return None
    return value


def program_total_max(school_class, year, program):
    """مجموع الدرجات النهائية للمواد الرقمية فقط. مواد التقدير لا تدخل.

    أي مجموع لاحق لبرنامج صف في سنة يجب أن يمر من هذه الدالة.
    """
    total = ZERO
    rows = ClassSubject.objects.filter(
        school_class=school_class,
        academic_year=year,
        program=program,
        subject__grading_type=Subject.GradingType.NUMERIC,
    )
    for grade in rows.values_list("final_grade", flat=True):
        if grade is not None:
            total += _money(grade)
    return _money(total)


def marks_over_maximum(class_subject, new_max):
    return Mark.objects.filter(
        class_subject=class_subject,
        state=Mark.State.ENTERED,
        value__gt=new_max,
    ).count()


def _admin(user):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise GradingError("هذا الإجراء للمدير.")


def _admin_or_exams(user):
    if getattr(user, "role", "") not in (User.Role.ADMIN, User.Role.EXAMS):
        raise GradingError("هذا الإجراء للمدير أو منسق الامتحانات.")


@transaction.atomic
def save_term_count(user, raw, request):
    _admin(user)
    raw = (raw or "").strip()
    if not raw:
        stored = ""
    else:
        try:
            value = int(raw)
        except ValueError as exc:
            raise GradingError("عدد الفصول رقم صحيح أكبر من صفر.") from exc
        if value <= 0:
            raise GradingError("عدد الفصول رقم صحيح أكبر من صفر.")
        stored = str(value)
    old = SchoolSetting.objects.filter(key=TERM_COUNT_KEY).first()
    row, _created = SchoolSetting.objects.update_or_create(key=TERM_COUNT_KEY, defaults={"value": stored})
    write_audit(
        user,
        "save_grading_terms",
        "school_settings",
        row.pk,
        old_value={"value": "" if old is None else old.value},
        new_value={"value": stored},
        request=request,
    )
    return stored


@transaction.atomic
def add_term(user, year, name, request):
    _admin(user)
    limit = term_count_setting()
    if limit is None:
        raise GradingError("حدّد عدد الفصول قبل إضافتها.")
    if year.grading_terms.count() >= limit:
        raise GradingError("عدد الفصول بلغ الحد المحفوظ في الإعدادات.")
    name = (name or "").strip()
    if not name:
        raise GradingError("اسم الفصل مطلوب.")
    if year.grading_terms.filter(name=name).exists():
        raise GradingError("اسم الفصل مكرر في هذه السنة.")
    row = GradingTerm.objects.create(academic_year=year, name=name, position=year.grading_terms.count())
    write_audit(user, "save_grading_terms", "grading_terms", row.pk, new_value={"name": name, "year": year.pk}, request=request)
    return row


def _ranges_overlap(start, end, other_start, other_end):
    return start <= other_end and other_start <= end


def _month_problem(year, term, name, start, end, ignore_pk=None):
    if term is None or term.academic_year_id != year.pk:
        return "الشهر يتبع فصلًا واحدًا في السنة نفسها."
    if not name:
        return "اسم الشهر مطلوب."
    if start is None or end is None or start > end:
        return "بداية الشهر قبل نهايته."
    if year.start_date and year.end_date:
        if start < year.start_date or end > year.end_date:
            return "الشهر خارج بداية السنة ونهايتها."
    others = GradingMonth.objects.filter(academic_year=year)
    if ignore_pk:
        others = others.exclude(pk=ignore_pk)
    if others.filter(name=name).exists():
        return "اسم الشهر مكرر في هذه السنة."
    for month in others:
        if _ranges_overlap(start, end, month.start_date, month.end_date):
            return "شهور السنة لا تتداخل."
    return ""


@transaction.atomic
def save_month(user, year, term, name, start, end, month=None, request=None):
    _admin(user)
    if month is not None and month.status == GradingMonth.Status.CLOSED:
        raise GradingError("الشهر مغلق. أعد فتحه قبل التعديل.")
    name = (name or "").strip()
    problem = _month_problem(year, term, name, start, end, None if month is None else month.pk)
    if problem:
        raise GradingError(problem)
    before = None if month is None else {"name": month.name, "start": str(month.start_date), "end": str(month.end_date), "term": month.term_id}
    if month is None:
        month = GradingMonth(academic_year=year, status=GradingMonth.Status.OPEN)
    month.term = term
    month.name = name
    month.start_date = start
    month.end_date = end
    month.academic_year = year
    month.save()
    write_audit(
        user,
        "save_grading_terms",
        "grading_months",
        month.pk,
        old_value=before,
        new_value={"name": name, "start": str(start), "end": str(end), "term": term.pk},
        request=request,
    )
    return month


@transaction.atomic
def close_month(user, month, request, confirm_reason=""):
    _admin_or_exams(user)
    if month.status == GradingMonth.Status.CLOSED:
        raise GradingError("الشهر مغلق.")
    from apps.academics.marks import unapproved_labels

    pending = unapproved_labels(month)
    reason = (confirm_reason or "").strip()
    if pending and not reason:
        raise GradingError("هذه المجموعات لم تُعتمد: " + "، ".join(pending) + ". أكتب سبب الإغلاق للتأكيد.")
    month.status = GradingMonth.Status.CLOSED
    month.save(update_fields=["status"])
    write_audit(
        user,
        "close_grading_month",
        "grading_months",
        month.pk,
        new_value={"status": month.status, "confirm_reason": reason, "pending": pending},
        request=request,
    )
    return month


@transaction.atomic
def reopen_month(user, month, reason, request):
    _admin_or_exams(user)
    reason = (reason or "").strip()
    if not reason:
        raise GradingError("إعادة فتح الشهر تحتاج سببًا.")
    if month.status != GradingMonth.Status.CLOSED:
        raise GradingError("الشهر مفتوح.")
    month.status = GradingMonth.Status.OPEN
    month.save(update_fields=["status"])
    write_audit(
        user,
        "reopen_grading_month",
        "grading_months",
        month.pk,
        old_value={"status": GradingMonth.Status.CLOSED},
        new_value={"status": month.status, "reason": reason},
        request=request,
    )
    return month


def ensure_absence_item(school_class, year):
    row, created = EvaluationItem.objects.get_or_create(
        academic_year=year,
        school_class=school_class,
        source=ABSENCE_SOURCE,
        defaults={"name": ABSENCE_INITIAL_NAME, "show_on_report": True, "position": 0},
    )
    return row, created


@transaction.atomic
def copy_structure(user, source_class, source_year, target_class, target_year, request):
    _admin(user)
    if source_class is None or target_class is None or source_year is None or target_year is None:
        raise GradingError("اختر الصف والسنة المصدر والوجهة.")
    try:
        require_structure_editable(target_year)
    except StructureLockError as exc:
        raise GradingError(exc) from exc
    if ClassSubject.objects.filter(school_class=target_class, academic_year=target_year).exists():
        raise GradingError("هيكل الصف الوجهة فيه مواد. عدّله مباشرة أو افرغه أولًا.")
    links = []
    for link in ClassProgram.objects.filter(school_class=source_class, academic_year=source_year):
        ClassProgram.objects.get_or_create(academic_year=target_year, school_class=target_class, program=link.program)
        links.append(link.program_id)
    copied = []
    for row in ClassSubject.objects.filter(school_class=source_class, academic_year=source_year):
        created = ClassSubject.objects.create(
            academic_year=target_year,
            school_class=target_class,
            program=row.program,
            subject=row.subject,
            final_grade=row.final_grade,
            position=row.position,
            rating_scale=row.rating_scale,
        )
        copied.append(created.pk)
    ensure_absence_item(target_class, target_year)
    for item in EvaluationItem.objects.filter(school_class=source_class, academic_year=source_year).exclude(source=ABSENCE_SOURCE):
        EvaluationItem.objects.create(
            academic_year=target_year,
            school_class=target_class,
            name=item.name,
            rating_scale=item.rating_scale,
            position=item.position,
            show_on_report=item.show_on_report,
        )
    source_absence = EvaluationItem.objects.filter(
        school_class=source_class, academic_year=source_year, source=ABSENCE_SOURCE
    ).first()
    if source_absence is not None:
        EvaluationItem.objects.filter(
            school_class=target_class, academic_year=target_year, source=ABSENCE_SOURCE
        ).update(name=source_absence.name, show_on_report=source_absence.show_on_report)
    write_audit(
        user,
        "copy_grading_structure",
        "class_subjects",
        target_class.pk,
        new_value={"from_year": source_year.pk, "to_year": target_year.pk, "programs": links, "subjects": copied},
        request=request,
    )


def _teacher(user):
    if user is None or not user.has_role(User.Role.TEACHER) or not user.is_active:
        raise GradingError("اختر معلمًا مفعّلًا.")


def other_active_teachers(year, section, subject, teacher):
    return TeacherAssignment.objects.filter(
        academic_year=year,
        section=section,
        subject=subject,
        status=TeacherAssignment.Status.ACTIVE,
    ).exclude(teacher=teacher)


@transaction.atomic
def save_assignment(user, year, section, subject, program, teacher, confirm, request):
    _admin(user)
    _teacher(teacher)
    if section.year_id != year.pk or section.school_class_id is None:
        raise GradingError("الشعبة ليست في هذه السنة.")
    if not ClassSubject.objects.filter(
        academic_year=year,
        school_class=section.school_class,
        program=program,
        subject=subject,
    ).exists():
        raise GradingError("المادة ليست في هيكل هذا الصف والبرنامج.")
    existing = TeacherAssignment.objects.filter(
        academic_year=year,
        section=section,
        subject=subject,
        program=program,
        teacher=teacher,
        status=TeacherAssignment.Status.ACTIVE,
    ).first()
    if existing is not None:
        return existing, ""
    others = other_active_teachers(year, section, subject, teacher)
    if others.exists() and not confirm:
        names = "، ".join((row.teacher.get_full_name() or row.teacher.username) for row in others.select_related("teacher"))
        return None, f"هذه الشعبة والمادة عند معلم آخر: {names}. أكّد الإضافة إن أردت معلمًا ثانيًا."
    row = TeacherAssignment.objects.create(
        academic_year=year,
        school_class=section.school_class,
        section=section,
        subject=subject,
        program=program,
        teacher=teacher,
        status=TeacherAssignment.Status.ACTIVE,
    )
    write_audit(
        user,
        "save_assignment",
        "teacher_assignments",
        row.pk,
        new_value={"teacher": teacher.pk, "section": section.pk, "subject": subject.pk, "program": program.pk, "confirmed_second": bool(confirm)},
        request=request,
    )
    return row, ""


@transaction.atomic
def save_homeroom(user, section, teacher, request):
    _admin(user)
    _teacher(teacher)
    before = HomeroomTeacher.objects.filter(section=section).first()
    row, _created = HomeroomTeacher.objects.update_or_create(
        section=section,
        defaults={"academic_year": section.year, "teacher": teacher},
    )
    write_audit(
        user,
        "save_homeroom",
        "homeroom_teachers",
        row.pk,
        old_value=None if before is None else {"teacher": before.teacher_id},
        new_value={"teacher": teacher.pk, "section": section.pk},
        request=request,
    )
    return row


def needs_reassignment(year):
    return TeacherAssignment.objects.filter(
        academic_year=year,
        status=TeacherAssignment.Status.ACTIVE,
        teacher__is_active=False,
    ).select_related("teacher", "section", "subject", "program")


@transaction.atomic
def reassign_teacher(user, year, source, target, request):
    _admin(user)
    _teacher(target)
    rows = list(
        TeacherAssignment.objects.filter(
            academic_year=year,
            teacher=source,
            status=TeacherAssignment.Status.ACTIVE,
        )
    )
    if not rows:
        raise GradingError("لا توزيعات سارية لهذا المعلم في السنة.")
    moved = []
    for row in rows:
        old = row.teacher_id
        row.teacher = target
        row.save(update_fields=["teacher"])
        moved.append(row.pk)
        write_audit(
            user,
            "reassign_teachers",
            "teacher_assignments",
            row.pk,
            old_value={"teacher": old},
            new_value={"teacher": target.pk, "year": year.pk},
            request=request,
        )
    return moved


@transaction.atomic
def replace_teacher_assignment(user, assignment, target, weekly_classes, class_rate, request):
    _admin(user)
    _teacher(target)
    row = TeacherAssignment.objects.select_for_update().filter(
        pk=assignment.pk,
        status=TeacherAssignment.Status.ACTIVE,
    ).first()
    if row is None:
        raise GradingError("التنسيب غير موجود أو لم يعد ساريًا.")
    if row.teacher_id == target.pk:
        raise GradingError("المعلمة الجديدة هي المعلمة الحالية لهذا التنسيب.")

    try:
        weekly_classes = int(weekly_classes)
    except (TypeError, ValueError):
        raise GradingError("عدد الحصص الأسبوعية يجب أن يكون رقمًا أكبر من صفر.") from None
    if weekly_classes < 1:
        raise GradingError("عدد الحصص الأسبوعية يجب أن يكون رقمًا أكبر من صفر.")

    try:
        class_rate = Decimal(str(class_rate)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise GradingError("سعر الحصة يجب أن يكون رقمًا غير سالب.") from None
    if not class_rate.is_finite() or class_rate < 0:
        raise GradingError("سعر الحصة يجب أن يكون رقمًا غير سالب.")

    already_assigned = TeacherAssignment.objects.filter(
        academic_year=row.academic_year,
        section=row.section,
        subject=row.subject,
        program=row.program,
        teacher=target,
        status=TeacherAssignment.Status.ACTIVE,
    ).exclude(pk=row.pk).exists()
    if already_assigned:
        raise GradingError("المعلمة الجديدة لديها تنسيب ساري لهذه المادة والشعبة.")

    old_values = {
        "teacher": row.teacher_id,
        "weekly_classes": row.weekly_classes,
        "class_rate": str(row.class_rate),
    }
    row.teacher = target
    row.weekly_classes = weekly_classes
    row.class_rate = class_rate
    row.full_clean()
    row.save(update_fields=["teacher", "weekly_classes", "class_rate"])
    write_audit(
        user,
        "replace_teacher_assignment",
        "teacher_assignments",
        row.pk,
        old_value=old_values,
        new_value={
            "teacher": target.pk,
            "weekly_classes": weekly_classes,
            "class_rate": str(class_rate),
        },
        request=request,
    )
    return row


def _section_in_year(year, school_class, name):
    return ClassSection.objects.filter(year=year, school_class=school_class, name=name).first()


def _subject_in_structure(year, school_class, program, subject):
    return ClassSubject.objects.filter(
        academic_year=year,
        school_class=school_class,
        program=program,
        subject=subject,
    ).exists()


@transaction.atomic
def copy_assignments_as_draft(user, source_year, target_year, request):
    _admin(user)
    if source_year.pk == target_year.pk:
        raise GradingError("اختر سنة سابقة مختلفة.")
    AssignmentCopyFlag.objects.filter(target_year=target_year).delete()
    drafted = []
    flagged = []
    rows = TeacherAssignment.objects.filter(
        academic_year=source_year,
        status=TeacherAssignment.Status.ACTIVE,
    ).select_related("section", "subject", "program", "teacher", "school_class")
    for row in rows:
        teacher_name = (row.teacher.get_full_name() or row.teacher.username)
        if not row.teacher.is_active:
            reason = AssignmentCopyFlag.Reason.DISABLED
        elif _section_in_year(target_year, row.school_class, row.section.name) is None:
            reason = AssignmentCopyFlag.Reason.MISSING_SECTION
        elif not _subject_in_structure(target_year, row.school_class, row.program, row.subject):
            reason = AssignmentCopyFlag.Reason.MISSING_SUBJECT
        else:
            reason = ""
        if reason:
            flag = AssignmentCopyFlag.objects.create(
                target_year=target_year,
                school_class=row.school_class,
                section_name=row.section.name,
                subject_name=row.subject.name,
                program_title=row.program.title,
                teacher_name=teacher_name,
                reason=reason,
            )
            flagged.append(flag.pk)
            continue
        section = _section_in_year(target_year, row.school_class, row.section.name)
        draft, created = TeacherAssignment.objects.get_or_create(
            academic_year=target_year,
            section=section,
            subject=row.subject,
            program=row.program,
            teacher=row.teacher,
            status=TeacherAssignment.Status.DRAFT,
            defaults={
                "school_class": row.school_class,
                "weekly_classes": row.weekly_classes,
                "class_rate": row.class_rate,
            },
        )
        if created:
            drafted.append(draft.pk)
    write_audit(
        user,
        "copy_assignment_draft",
        "teacher_assignments",
        target_year.pk,
        new_value={"drafts": drafted, "flags": flagged, "from_year": source_year.pk},
        request=request,
    )
    return drafted, flagged


@transaction.atomic
def confirm_assignment(user, assignment, confirm_second, request):
    _admin(user)
    if assignment.status != TeacherAssignment.Status.DRAFT:
        raise GradingError("التوزيع ليس مسودة.")
    if not assignment.teacher.is_active:
        raise GradingError("المعلم متوقف ويحتاج إعادة توزيع.")
    if not _subject_in_structure(assignment.academic_year, assignment.school_class, assignment.program, assignment.subject):
        raise GradingError("المادة ليست في الهيكل الجديد.")
    others = other_active_teachers(assignment.academic_year, assignment.section, assignment.subject, assignment.teacher)
    if others.exists() and not confirm_second:
        raise GradingError("تأكيد المسودة يضيف معلمًا ثانيًا. أكّد ذلك صراحة.")
    assignment.status = TeacherAssignment.Status.ACTIVE
    assignment.save(update_fields=["status"])
    write_audit(
        user,
        "confirm_assignment",
        "teacher_assignments",
        assignment.pk,
        old_value={"status": TeacherAssignment.Status.DRAFT},
        new_value={"status": assignment.status},
        request=request,
    )
    return assignment


@transaction.atomic
def confirm_all_assignments(user, year, request):
    _admin(user)
    done = []
    for row in TeacherAssignment.objects.filter(academic_year=year, status=TeacherAssignment.Status.DRAFT):
        confirm_assignment(user, row, confirm_second=True, request=request)
        done.append(row.pk)
    write_audit(user, "confirm_assignments", "teacher_assignments", year.pk, new_value={"ids": done}, request=request)
    return done


def coverage_rows(year):
    """شُعب بلا معلم مادة، وشُعب بلا معلم فصل."""
    if year is None:
        return []
    rows = []
    sections = ClassSection.objects.filter(year=year, school_class__isnull=False).select_related("school_class")
    subjects = ClassSubject.objects.filter(academic_year=year).select_related("program", "subject", "school_class")
    by_class = {}
    for item in subjects:
        by_class.setdefault(item.school_class_id, []).append(item)
    active = {
        (row.section_id, row.subject_id, row.program_id)
        for row in TeacherAssignment.objects.filter(
            academic_year=year,
            status=TeacherAssignment.Status.ACTIVE,
            teacher__is_active=True,
        )
    }
    homerooms = set(
        HomeroomTeacher.objects.filter(academic_year=year, teacher__is_active=True).values_list("section_id", flat=True)
    )
    for section in sections:
        for item in by_class.get(section.school_class_id, []):
            if (section.pk, item.subject_id, item.program_id) not in active:
                rows.append(
                    [
                        section.school_class.name,
                        section.name,
                        item.program.title,
                        item.subject.name,
                        "بلا معلم مادة",
                    ]
                )
        if section.pk not in homerooms:
            rows.append([section.school_class.name, section.name, "—", "—", "بلا معلم فصل"])
    return rows


def coverage_count(year):
    return len(coverage_rows(year))


def teacher_sections(user):
    return ClassSection.objects.filter(
        teacher_assignments__teacher=user,
        teacher_assignments__status=TeacherAssignment.Status.ACTIVE,
    ).distinct()


def teacher_can_see_section(user, section):
    return TeacherAssignment.objects.filter(
        teacher=user,
        section=section,
        status=TeacherAssignment.Status.ACTIVE,
    ).exists()


def visible_students(user, section):
    from apps.students.models import Student

    if not teacher_can_see_section(user, section):
        return Student.objects.none()
    return Student.objects.filter(status=Student.Status.ACTIVE, section=section).order_by("given_name", "id")
