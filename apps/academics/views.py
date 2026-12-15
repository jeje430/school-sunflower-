"""صحيفة الطالب الشهرية، وتعريف السنة والصفوف والشعب."""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.db.models.deletion import ProtectedError
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.accounts.views import _admin_or_login, forbid_unless_admin
from apps.finance.billing import current_academic_year
from apps.students.models import Student

from .audit import write_audit
from .grading import GradingError, replace_teacher_assignment, save_assignment
from .official import OfficialError, seed_default_subjects
from .structure_lock import (
    StructureLockError,
    has_marks,
    relock_structure,
    require_structure_editable,
    structure_is_locked,
    unlock_structure,
)
from .models import (
    AcademicYear,
    ClassProgram,
    ClassFee,
    ClassSection,
    ClassSubject,
    MonthlyReport,
    Program,
    ReportStructureLock,
    RatingLabel,
    RatingScale,
    ReportLine,
    SchoolClass,
    Subject,
    TeacherAssignment,
)
from .profile import school_now

MONTHS = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)
BLANK_ROWS = 4
DEFAULT_SUBJECT_RATING_SCALE = "التقدير العام"
DEFAULT_SUBJECT_RATING_LABELS = ("ممتاز", "جيد جدًا", "جيد", "مقبول")


def _default_subject_rating_scale():
    scale, _created = RatingScale.objects.get_or_create(name=DEFAULT_SUBJECT_RATING_SCALE)
    if not scale.labels.exists():
        RatingLabel.objects.bulk_create(
            [
                RatingLabel(scale=scale, text=text, position=position)
                for position, text in enumerate(DEFAULT_SUBJECT_RATING_LABELS)
            ]
        )
    return scale


def _month_choices(today):
    """شهور السنة الحالية والتي قبلها، بلا قائمة وهمية."""
    choices = []
    for year in (today.year, today.year - 1):
        for number, name in enumerate(MONTHS, start=1):
            choices.append((f"{year}-{number:02d}", f"{name} {year}"))
    return choices


def _parse_period(value):
    if not value or "-" not in value:
        return None
    year_text, month_text = value.split("-", 1)
    if not (year_text.isdigit() and month_text.isdigit()):
        return None
    year = int(year_text)
    month = int(month_text)
    if month < 1 or month > 12:
        return None
    return year, month


def _lines_for(report):
    """أربعة أسطر على الأقل. الأسطر المحفوظة تُعرض، والباقي فارغ للكتابة."""
    saved = list(report.lines.all()) if report is not None else []
    rows = [{"subject": line.subject, "score": line.score} for line in saved]
    while len(rows) < BLANK_ROWS:
        rows.append({"subject": "", "score": ""})
    return rows

from .views_monthly_report import monthly_report  # noqa: F401
@login_required
def monthly_report(request):
    blocked = _admin_or_login(request)
    if blocked:
        return blocked

    today = school_now()
    students = Student.objects.order_by("given_name", "father_name", "family_name")
    period = _parse_period(request.POST.get("period") or request.GET.get("period", ""))
    student_id = request.POST.get("student") or request.GET.get("student", "")
    student = students.filter(pk=student_id).first() if str(student_id).isdigit() else None
    report = None
    if student is not None and period is not None:
        report = MonthlyReport.objects.filter(
            student=student, year=period[0], month=period[1]
        ).first()

    counted = _recorded_absence(student, period)
    error = ""
    if request.method == "POST":
        if student is None or period is None:
            error = "اختر الطالب والشهر قبل الحفظ."
            rows = _lines_for(None)
        else:
            rows = _posted_rows(request)
            report = _save_report(
                student=student,
                period=period,
                rows=rows,
                absence=counted,
                notes=request.POST.get("notes", "").strip(),
                publish=request.POST.get("action") == "publish",
            )
            if report.status == MonthlyReport.Status.PUBLISHED:
                messages.success(request, "نُشرت الصحيفة. إشعار البريد لولي الأمر يُرسل لاحقًا.")
            else:
                messages.success(request, "حُفظت الصحيفة كمسودة.")
            return redirect(
                f"{request.path}?student={student.pk}&period={period[0]}-{period[1]:02d}"
            )
    else:
        rows = _lines_for(report)

    return render(
        request,
        "academics/report.html",
        {
            "active": "reports",
            "students": students,
            "months": _month_choices(today),
            "student_id": str(student.pk) if student else "",
            "period": f"{period[0]}-{period[1]:02d}" if period else "",
            "rows": rows,
            "absence_days": counted if student is not None and period is not None else "",
            "notes": report.notes if report else "",
            "report": report,
            "error": error,
        },
    )


def _posted_rows(request):
    subjects = request.POST.getlist("subject")
    scores = request.POST.getlist("score")
    count = max(len(subjects), len(scores), BLANK_ROWS)
    rows = []
    for index in range(count):
        subject = subjects[index].strip() if index < len(subjects) else ""
        score = scores[index].strip() if index < len(scores) else ""
        rows.append({"subject": subject, "score": score})
    return rows


def _classes():
    """الصفوف من الجدول. إذا كان الجدول فارغًا لا نعرض أسماء مكتوبة في الكود."""
    return list(SchoolClass.objects.filter(is_active=True))


def _money_or_blank(value):
    value = (value or "").strip().replace(",", ".")
    if value == "":
        return None, True
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None, False
    if amount < 0:
        return None, False
    return amount, True


def _capacity(value):
    value = (value or "").strip()
    if value == "":
        return None, True
    if not value.isdigit() or int(value) < 1:
        return None, False
    return int(value), True


@login_required
def school_years(request):
    """يختار المدير سنة، ثم يضع سعر كل صف ويضيف الشعب بالسعة التي يريدها."""
    blocked = forbid_unless_admin(request)
    if blocked:
        return blocked
    error = ""
    if request.method == "POST":
        error = _handle_year_post(request)
        if error == "":
            year_id = request.POST.get("year", "")
            return redirect(f"{request.path}?year={year_id}" if year_id else request.path)

    years = AcademicYear.objects.all()
    selected_id = request.GET.get("year", "")
    selected = years.filter(pk=selected_id).first() if str(selected_id).isdigit() else None
    if selected is None:
        selected = years.first()
    classes = _classes()
    rows = []
    if selected is not None:
        fees = {item.school_class_id: item for item in selected.class_fees.all()}
        sections = {}
        for section in selected.sections.select_related("school_class"):
            sections.setdefault(section.school_class_id, []).append(section)
        for item in classes:
            fee = fees.get(item.pk)
            enrolled = Student.objects.filter(registration_year=selected.start_year)
            if item.legacy_code:
                enrolled = enrolled.filter(
                    Q(school_class=item) | Q(school_class__isnull=True, grade=item.legacy_code)
                )
            else:
                enrolled = enrolled.filter(school_class=item)
            rows.append({
                "code": item.pk,
                "label": item.name,
                "amount": "" if fee is None else fee.tuition_amount,
                "sections": sections.get(item.pk, []),
                "student_count": enrolled.count(),
            })
    return render(
        request,
        "academics/years.html",
        {
            "active": "years",
            "years": years,
            "selected": selected,
            "rows": rows,
            "classes": classes,
            "error": error,
        },
    )


def _handle_year_post(request):
    action = request.POST.get("action", "")
    if action == "add_year":
        return _add_year(request)
    year = AcademicYear.objects.filter(pk=request.POST.get("year", "")).first()
    if year is None:
        return "اختر السنة أولًا."
    if action.startswith("add:"):
        section_error = _prepare_section(request, action.split(":", 1)[1])
        if section_error:
            return section_error
    price_error = _save_prices(request, year)
    if action.startswith("add:"):
        _add_section(request, year, action.split(":", 1)[1])
        return price_error
    if action.startswith("delete:"):
        section_id = action.split(":", 1)[1]
        ClassSection.objects.filter(pk=section_id, year=year).delete()
        if price_error == "":
            messages.success(request, "حُذفت الشعبة.")
        return price_error
    if price_error == "":
        messages.success(request, "حُفظت أسعار الصفوف.")
    return price_error


def _add_year(request):
    name = request.POST.get("name", "").strip()
    start = request.POST.get("start_year", "").strip()
    if not name:
        return "اكتب اسم السنة، مثل 2026-2027."
    if not start.isdigit():
        return "سنة البداية رقم، مثل 2026."
    if AcademicYear.objects.filter(name=name).exists():
        return "هذه السنة مسجّلة مسبقًا."
    year = AcademicYear.objects.create(name=name, start_year=int(start))
    write_audit(
        request.user,
        "add_year",
        "academic_years",
        year.pk,
        {"name": year.name, "start_year": year.start_year},
        request=request,
    )
    request.POST = request.POST.copy()
    request.POST["year"] = str(year.pk)
    messages.success(request, f"أُضيفت السنة {year.name}.")
    return ""


def _save_prices(request, year):
    for item in _classes():
        amount, ok = _money_or_blank(request.POST.get(f"price_{item.pk}", ""))
        if not ok:
            return "سعر الصف يجب أن يكون رقمًا، أو اتركه فارغًا."
        current = ClassFee.objects.filter(academic_year=year, school_class=item).first()
        before = None if current is None else str(current.tuition_amount)
        if amount is None:
            if current is not None:
                current.delete()
                from apps.finance.sync import retire_class_fee

                retire_class_fee(year, item)
                write_audit(
                    request.user,
                    "clear_class_fee",
                    "class_fees",
                    item.pk,
                    {"year": year.pk, "class": item.name, "before": before},
                    request=request,
                )
            continue
        fee, _created = ClassFee.objects.update_or_create(
            academic_year=year,
            school_class=item,
            defaults={"tuition_amount": amount},
        )
        from apps.finance.sync import mirror_class_fee

        mirror_class_fee(year, item, amount)
        if before != str(amount):
            write_audit(
                request.user,
                "set_class_fee",
                "class_fees",
                fee.pk,
                {"year": year.name, "class": item.name, "before": before, "after": str(amount)},
                request=request,
            )
    return ""


def _prepare_section(request, class_id):
    if not SchoolClass.objects.filter(pk=class_id, is_active=True).exists():
        return "الصف غير معروف."
    name = request.POST.get(f"new_name_{class_id}", "").strip()
    _capacity_value, ok = _capacity(request.POST.get(f"new_capacity_{class_id}", ""))
    if not name:
        return "اكتب اسم الشعبة، مثل أ أو مجموعة الصباح."
    if not ok:
        return "السعة رقم أكبر من صفر، أو اتركها فارغة إذا ما تبي حد."
    return ""


def _add_section(request, year, class_id):
    school_class = SchoolClass.objects.filter(pk=class_id, is_active=True).first()
    if school_class is None:
        return "الصف غير معروف."
    name = request.POST.get(f"new_name_{class_id}", "").strip()
    capacity, _ok = _capacity(request.POST.get(f"new_capacity_{class_id}", ""))
    if ClassSection.objects.filter(year=year, school_class=school_class, name=name).exists():
        return "هذه الشعبة موجودة في نفس الصف."
    ClassSection.objects.create(
        year=year,
        school_class=school_class,
        grade=school_class.legacy_code or "",
        name=name,
        capacity=capacity,
    )
    messages.success(request, f"أُضيفت الشعبة {name}.")
    return ""


def _recorded_absence(student, period):
    if student is None or period is None:
        return 0
    from datetime import date

    from apps.students.attendance import attendance_summary

    return attendance_summary(student, date(period[0], period[1], 1))["absent"]


def _absence(value):
    value = (value or "").strip()
    if value == "":
        return 0
    if not value.isdigit():
        return None
    return int(value)


def _save_report(student, period, rows, absence, notes, publish):
    report, _created = MonthlyReport.objects.get_or_create(
        student=student,
        year=period[0],
        month=period[1],
    )
    report.absence_days = absence
    report.notes = notes
    if publish:
        report.status = MonthlyReport.Status.PUBLISHED
        report.published_at = timezone.now()
    else:
        report.status = MonthlyReport.Status.DRAFT
        report.published_at = None
    report.save()
    report.lines.all().delete()
    position = 1
    for row in rows:
        if not row["subject"] and not row["score"]:
            continue
        ReportLine.objects.create(
            report=report,
            position=position,
            subject=row["subject"],
            score=row["score"],
        )
        position += 1
    return report


@login_required
def subject_list_view(request):
    blocked = forbid_unless_admin(request)
    if blocked:
        return blocked

    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create_subject":
            name = (request.POST.get("name") or "").strip()
            grading_type = request.POST.get("grading_type") or ""
            if not name or len(name) > 160:
                error = "اكتب اسم المادة، بحد أقصى 160 حرفًا."
            elif grading_type not in Subject.GradingType.values:
                error = "اختر نوع تقدير صحيحًا."
            elif Subject.objects.filter(name__iexact=name).exists():
                error = "هذه المادة موجودة مسبقًا."
            else:
                with transaction.atomic():
                    subject = Subject.objects.create(name=name, grading_type=grading_type)
                    write_audit(
                        request.user,
                        "create_subject",
                        "subjects",
                        subject.pk,
                        new_value={"name": subject.name, "grading_type": subject.grading_type},
                        request=request,
                    )
                messages.success(request, "تمت إضافة المادة.")
                return redirect("academics:subject_list")
        elif action == "assign_subject_classes":
            subject_id = (request.POST.get("subject") or "").strip()
            year_id = (request.POST.get("year") or "").strip()
            program_id = (request.POST.get("program") or "").strip()
            class_ids = request.POST.getlist("school_classes")
            subject = Subject.objects.filter(pk=subject_id, is_active=True).first() if subject_id.isdigit() else None
            year = AcademicYear.objects.filter(pk=year_id).first() if year_id.isdigit() else None
            program = Program.objects.filter(pk=program_id).first() if program_id.isdigit() else None
            classes = list(SchoolClass.objects.filter(pk__in=class_ids, is_active=True).order_by("sort_order", "id"))
            if subject is None or year is None or program is None or not classes or len(classes) != len(set(class_ids)):
                error = "اختر مادة وسنة وبرنامجًا وصفًا واحدًا على الأقل."
            else:
                try:
                    require_structure_editable(year)
                    grades = {}
                    if subject.grading_type == Subject.GradingType.NUMERIC:
                        for school_class in classes:
                            raw_grade = (request.POST.get(f"final_grade_{school_class.pk}") or "").strip()
                            try:
                                grade = Decimal(raw_grade.replace(",", ".")).quantize(Decimal("0.001"))
                            except (InvalidOperation, AttributeError):
                                error = f"أدخل الدرجة النهائية لصف {school_class.name}."
                                break
                            if not grade.is_finite() or grade <= 0:
                                error = f"الدرجة النهائية لصف {school_class.name} يجب أن تكون أكبر من صفر."
                                break
                            grades[school_class.pk] = grade
                    if error:
                        raise StructureLockError(error)
                    with transaction.atomic():
                        changed = []
                        for school_class in classes:
                            row = ClassSubject.objects.filter(
                                academic_year=year,
                                school_class=school_class,
                                program=program,
                                subject=subject,
                            ).first()
                            old_grade = None if row is None else row.final_grade
                            if row is None:
                                position = (
                                    ClassSubject.objects.filter(
                                        academic_year=year,
                                        school_class=school_class,
                                        program=program,
                                    ).aggregate(max_position=Max("position"))["max_position"]
                                )
                                row = ClassSubject.objects.create(
                                    academic_year=year,
                                    school_class=school_class,
                                    program=program,
                                    subject=subject,
                                    final_grade=grades.get(school_class.pk),
                                    rating_scale=(
                                        _default_subject_rating_scale()
                                        if subject.grading_type == Subject.GradingType.RATING
                                        else None
                                    ),
                                    position=0 if position is None else position + 1,
                                )
                                ClassProgram.objects.get_or_create(
                                    academic_year=year,
                                    school_class=school_class,
                                    program=program,
                                )
                                changed.append((row, old_grade))
                            elif subject.grading_type == Subject.GradingType.NUMERIC:
                                new_grade = grades[school_class.pk]
                                if old_grade != new_grade:
                                    row.final_grade = new_grade
                                    row.save(update_fields=["final_grade"])
                                    changed.append((row, old_grade))
                        for row, old_grade in changed:
                            write_audit(
                                request.user,
                                "save_class_subject",
                                "class_subjects",
                                row.pk,
                                old_value={"final_grade": None if old_grade is None else str(old_grade)},
                                new_value={
                                    "year": year.pk,
                                    "school_class": row.school_class_id,
                                    "program": program.pk,
                                    "subject": subject.pk,
                                    "final_grade": None if row.final_grade is None else str(row.final_grade),
                                },
                                request=request,
                            )
                except StructureLockError as exc:
                    error = str(exc)
                except (IntegrityError, ValidationError) as exc:
                    error = " ".join(exc.messages) if isinstance(exc, ValidationError) else "تعذّر حفظ تنسيب المادة."
                else:
                    messages.success(request, "تم حفظ المادة للصفوف المختارة.")
                    return redirect("academics:subject_list")
        elif action == "seed_default_subjects":
            year_id = (request.POST.get("year") or "").strip()
            class_id = (request.POST.get("school_class") or "").strip()
            year = AcademicYear.objects.filter(pk=year_id).first() if year_id.isdigit() else None
            school_class = (
                SchoolClass.objects.filter(pk=class_id, is_active=True).first() if class_id.isdigit() else None
            )
            try:
                require_structure_editable(year)
                before = 0 if year is None or school_class is None else ClassSubject.objects.filter(
                    academic_year=year, school_class=school_class
                ).count()
                seed_default_subjects(year, school_class)
                after = ClassSubject.objects.filter(academic_year=year, school_class=school_class).count()
                write_audit(
                    request.user,
                    "seed_default_subjects",
                    "class_subjects",
                    f"{year.pk}:{school_class.pk}",
                    new_value={"added": after - before},
                    request=request,
                )
            except (StructureLockError, OfficialError) as exc:
                error = str(exc) if isinstance(exc, StructureLockError) else exc.message
            else:
                messages.success(request, f"أُضيفت {after - before} مادة افتراضية ناقصة دون تغيير المواد الموجودة.")
                return redirect("academics:subject_list")
        elif action == "unlock_structure":
            year_id = (request.POST.get("structure_year") or "").strip()
            year = AcademicYear.objects.filter(pk=year_id).first() if year_id.isdigit() else None
            try:
                unlock_structure(
                    request.user,
                    year,
                    request.POST.get("reason"),
                    request.POST.get("confirmation"),
                    request,
                )
            except StructureLockError as exc:
                error = str(exc)
            else:
                messages.success(request, "فُتح هيكل الدرجات لهذه السنة. أعد قفله يدويًا بعد الانتهاء.")
                return redirect("academics:subject_list")
        elif action == "relock_structure":
            year_id = (request.POST.get("structure_year") or "").strip()
            year = AcademicYear.objects.filter(pk=year_id).first() if year_id.isdigit() else None
            try:
                relock_structure(request.user, year, request)
            except StructureLockError as exc:
                error = str(exc)
            else:
                messages.success(request, "أُعيد قفل هيكل الدرجات.")
                return redirect("academics:subject_list")
        elif action == "replace_teacher":
            assignment_id = (request.POST.get("assignment") or "").strip()
            teacher_id = (request.POST.get("teacher") or "").strip()
            assignment = (
                TeacherAssignment.objects.filter(
                    pk=assignment_id,
                    status=TeacherAssignment.Status.ACTIVE,
                ).first()
                if assignment_id.isdigit()
                else None
            )
            teacher = (
                User.objects.filter(
                    pk=teacher_id,
                    role=User.Role.TEACHER,
                    is_active=True,
                ).first()
                if teacher_id.isdigit()
                else None
            )
            if assignment is None or teacher is None:
                error = "اختر تنسيبًا ساريًا ومعلمة مفعّلة."
            else:
                try:
                    weekly_classes = int(request.POST.get("weekly_classes") or "")
                except ValueError:
                    weekly_classes = 0
                try:
                    class_rate = Decimal(
                        (request.POST.get("class_rate") or "").strip().replace(",", ".")
                    ).quantize(Decimal("0.01"))
                except (InvalidOperation, AttributeError):
                    class_rate = None

                if weekly_classes < 1:
                    error = "عدد الحصص الأسبوعية يجب أن يكون رقمًا أكبر من صفر."
                elif class_rate is None or not class_rate.is_finite() or class_rate < 0:
                    error = "سعر الحصة يجب أن يكون رقمًا غير سالب."
                else:
                    try:
                        replace_teacher_assignment(
                            request.user,
                            assignment,
                            teacher,
                            weekly_classes,
                            class_rate,
                            request,
                        )
                    except GradingError as exc:
                        error = exc.message
                    except (IntegrityError, ValidationError) as exc:
                        error = (
                            " ".join(exc.messages)
                            if isinstance(exc, ValidationError)
                            else "تعذّر استبدال المعلمة."
                        )
                    else:
                        messages.success(request, "تم استبدال المعلمة وتحديث الحصص وسعر الحصة.")
                        return redirect("academics:subject_list")
        elif action == "assign_teacher":
            subject_id = (request.POST.get("subject") or "").strip()
            year_id = (request.POST.get("year") or "").strip()
            class_id = (request.POST.get("school_class") or "").strip()
            section_name = (request.POST.get("section") or "").strip()
            program_id = (request.POST.get("program") or "").strip()
            teacher_id = (request.POST.get("teacher") or "").strip()
            subject = Subject.objects.filter(pk=subject_id, is_active=True).first() if subject_id.isdigit() else None
            year = AcademicYear.objects.filter(pk=year_id).first() if year_id.isdigit() else None
            school_class = (
                SchoolClass.objects.filter(pk=class_id, is_active=True).first() if class_id.isdigit() else None
            )
            section = (
                ClassSection.objects.filter(
                    year=year,
                    school_class=school_class,
                    name=section_name,
                ).first()
                if year is not None and school_class is not None and section_name
                else None
            )
            program = Program.objects.filter(pk=program_id).first() if program_id.isdigit() else None
            teacher = (
                User.objects.filter(
                    pk=teacher_id,
                    role=User.Role.TEACHER,
                    is_active=True,
                ).first()
                if teacher_id.isdigit()
                else None
            )

            if any(value is None for value in (subject, year, school_class, program, teacher)):
                error = "اختر مادة وسنة وصفًا وشعبة وبرنامجًا ومعلمًا مفعّلًا."
            elif not section_name:
                error = "اكتب اسم الشعبة."
            elif section is None:
                error = "الشعبة غير موجودة لهذا الصف والسنة. أضيفيها أولًا من صفحة السنوات الدراسية والصفوف."
            else:
                try:
                    weekly_classes = int(request.POST.get("weekly_classes") or "")
                except ValueError:
                    weekly_classes = 0
                if weekly_classes < 1:
                    error = "عدد الحصص الأسبوعية يجب أن يكون رقمًا أكبر من صفر."

                try:
                    class_rate = Decimal(
                        (request.POST.get("class_rate") or "0").strip().replace(",", ".")
                    ).quantize(Decimal("0.01"))
                except (InvalidOperation, AttributeError):
                    class_rate = None
                if not error and (class_rate is None or not class_rate.is_finite() or class_rate < 0):
                    error = "سعر الحصة يجب أن يكون رقمًا غير سالب."

                class_subject = None
                final_grade = None
                rating_scale = None
                if not error:
                    class_subject = ClassSubject.objects.filter(
                        academic_year=year,
                        school_class=school_class,
                        program=program,
                        subject=subject,
                    ).first()
                    if class_subject is None and subject.grading_type == Subject.GradingType.NUMERIC:
                        try:
                            final_grade = Decimal(
                                (request.POST.get("final_grade") or "").strip().replace(",", ".")
                            ).quantize(Decimal("0.001"))
                        except (InvalidOperation, AttributeError):
                            final_grade = None
                        if final_grade is None or not final_grade.is_finite() or final_grade <= 0:
                            error = "أدخل الدرجة النهائية للمادة، ويجب أن تكون أكبر من صفر."
                    elif class_subject is None:
                        rating_scale = None
                    elif class_subject is not None and (
                        (
                            subject.grading_type == Subject.GradingType.NUMERIC
                            and class_subject.final_grade is None
                        )
                        or (
                            subject.grading_type == Subject.GradingType.RATING
                            and class_subject.rating_scale_id is None
                        )
                    ):
                        error = "هيكل المادة في هذا الصف غير مكتمل. أكمل الدرجة النهائية أو سلم التقدير أولًا."
                    if class_subject is None and not error:
                        try:
                            require_structure_editable(year)
                        except StructureLockError as exc:
                            error = str(exc)

                if not error:
                    try:
                        with transaction.atomic():
                            if class_subject is None:
                                if subject.grading_type == Subject.GradingType.RATING:
                                    rating_scale = _default_subject_rating_scale()
                                last_position = (
                                    ClassSubject.objects.filter(
                                        academic_year=year,
                                        school_class=school_class,
                                        program=program,
                                    )
                                    .aggregate(max_position=Max("position"))["max_position"]
                                )
                                class_subject = ClassSubject(
                                    academic_year=year,
                                    school_class=school_class,
                                    program=program,
                                    subject=subject,
                                    final_grade=final_grade,
                                    rating_scale=rating_scale,
                                    position=0 if last_position is None else last_position + 1,
                                )
                                class_subject.full_clean()
                                class_subject.save()

                            previous = TeacherAssignment.objects.filter(
                                academic_year=year,
                                section=section,
                                subject=subject,
                                program=program,
                                teacher=teacher,
                                status=TeacherAssignment.Status.ACTIVE,
                            ).first()
                            assignment, assignment_error = save_assignment(
                                request.user,
                                year,
                                section,
                                subject,
                                program,
                                teacher,
                                request.POST.get("confirm_second_teacher") == "1",
                                request,
                            )
                            if assignment_error:
                                raise GradingError(assignment_error)
                            if assignment is None:
                                raise GradingError("تعذّر حفظ تنسيب المعلم.")

                            old_values = None if previous is None else {
                                "weekly_classes": previous.weekly_classes,
                                "class_rate": str(previous.class_rate),
                            }
                            new_values = {
                                "weekly_classes": weekly_classes,
                                "class_rate": str(class_rate),
                            }
                            if old_values != new_values:
                                assignment.weekly_classes = weekly_classes
                                assignment.class_rate = class_rate
                                assignment.full_clean()
                                assignment.save(update_fields=["weekly_classes", "class_rate"])
                                write_audit(
                                    request.user,
                                    "update_teacher_assignment_compensation",
                                    "teacher_assignments",
                                    assignment.pk,
                                    old_value=old_values,
                                    new_value=new_values,
                                    request=request,
                                )
                    except GradingError as exc:
                        error = exc.message
                    except (IntegrityError, ValidationError) as exc:
                        error = (
                            " ".join(exc.messages)
                            if isinstance(exc, ValidationError)
                            else "تعذّر حفظ تنسيب المعلم."
                        )
                    else:
                        messages.success(request, "تم تنسيب المعلم وحفظ الحصص وسعر الحصة.")
                        return redirect("academics:subject_list")
        else:
            error = "تعذّر تحديد الإجراء المطلوب."

    structure_year = current_academic_year()
    if structure_year is None and request.GET.get("structure_year", "").isdigit():
        structure_year = AcademicYear.objects.filter(pk=request.GET.get("structure_year")).first()
    structure_lock = (
        None
        if structure_year is None
        else ReportStructureLock.objects.filter(academic_year=structure_year).first()
    )
    attempts_used = 0 if structure_lock is None else structure_lock.unlock_attempts_used
    return render(
        request,
        "academics/subjects.html",
        {
            "active": "subjects",
            "error": error,
            "form_data": request.POST if error else {},
            "grading_types": Subject.GradingType.choices,
            "subjects": Subject.objects.order_by("name", "id"),
            "years": AcademicYear.objects.all(),
            "classes": SchoolClass.objects.filter(is_active=True),
            "sections": ClassSection.objects.filter(school_class__isnull=False).select_related(
                "year", "school_class"
            ),
            "programs": Program.objects.all(),
            "teachers": User.objects.filter(role=User.Role.TEACHER, is_active=True).order_by(
                "first_name", "last_name", "username"
            ),
            "structure_year": structure_year,
            "structure_locked": structure_is_locked(structure_year),
            "structure_has_marks": has_marks(structure_year),
            "unlock_attempts_used": attempts_used,
            "unlock_attempts_left": max(0, 3 - attempts_used),
            "assignments": TeacherAssignment.objects.filter(
                status=TeacherAssignment.Status.ACTIVE
            ).select_related(
                "academic_year", "school_class", "section", "subject", "program", "teacher"
            ),
        },
    )


@login_required
@require_POST
def delete_subject_view(request, pk):
    blocked = forbid_unless_admin(request)
    if blocked:
        return blocked
    subject = Subject.objects.filter(pk=pk).first()
    if subject is None:
        messages.error(request, "المادة غير موجودة.")
        return redirect("academics:subject_list")
    if subject.class_subjects.exists() or subject.teacher_assignments.exists():
        messages.error(request, "لا يمكن حذف مادة مرتبطة بهيكل دراسي أو تنسيب معلم.")
        return redirect("academics:subject_list")
    try:
        with transaction.atomic():
            subject.delete()
            write_audit(
                request.user,
                "delete_subject",
                "subjects",
                subject.pk,
                old_value={"name": subject.name, "grading_type": subject.grading_type},
                request=request,
            )
    except ProtectedError:
        messages.error(request, "لا يمكن حذف مادة مستخدمة في سجلات دراسية.")
    else:
        messages.success(request, "تم حذف المادة غير المستخدمة.")
    return redirect("academics:subject_list")
