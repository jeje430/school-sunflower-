"""شاشات هيكل التقدير وتوزيع المعلمين. لا إدخال درجات هنا."""

from datetime import datetime

from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render

from apps.academics.grading import (
    GradingError,
    add_term,
    close_month,
    confirm_all_assignments,
    confirm_assignment,
    copy_assignments_as_draft,
    copy_structure,
    coverage_count,
    ensure_absence_item,
    needs_reassignment,
    program_total_max,
    reassign_teacher,
    reopen_month,
    save_assignment,
    save_homeroom,
    save_month,
    save_term_count,
    teacher_can_see_section,
    teacher_sections,
    term_count_setting,
    visible_students,
    marks_over_maximum,
)
from apps.academics.models import (
    AcademicYear,
    AssignmentCopyFlag,
    ClassProgram,
    ClassSection,
    ClassSubject,
    EvaluationItem,
    GradingMonth,
    GradingTerm,
    HomeroomTeacher,
    Program,
    RatingLabel,
    RatingScale,
    SchoolClass,
    Subject,
    TeacherAssignment,
)
from apps.accounts.models import User
from apps.finance.billing import current_academic_year
from apps.students.models import Student

from apps.academics.audit import write_audit


def _years():
    return AcademicYear.objects.order_by("-start_year", "-id")


def _classes():
    return SchoolClass.objects.filter(is_active=True).order_by("sort_order", "id")


def _year_from(raw):
    if str(raw).isdigit():
        return AcademicYear.objects.filter(pk=int(raw)).first()
    return current_academic_year()


def _date(raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None


def _shell(active, **extra):
    extra["active"] = active
    return extra


def home(request):
    year = current_academic_year()
    return render(
        request,
        "grading/home.html",
        _shell("grading", year=year, gaps=coverage_count(year), term_count=term_count_setting()),
    )


def programs(request):
    error = ""
    if request.method == "POST":
        title = (request.POST.get("title") or "").strip()
        direction = request.POST.get("direction") or Program.Direction.RTL
        if direction not in Program.Direction.values:
            direction = Program.Direction.RTL
        if not title:
            error = "اسم البرنامج مطلوب."
        else:
            row = Program.objects.create(
                title=title,
                direction=direction,
                show_total=request.POST.get("show_total") == "1",
                position=Program.objects.count(),
            )
            write_audit(request.user, "save_program", "programs", row.pk, new_value={"title": title, "direction": direction}, request=request)
            return redirect("grading:grading_programs")
    return render(request, "grading/programs.html", _shell("grading", rows=Program.objects.all(), error=error))


def subjects(request):
    error = ""
    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        kind = request.POST.get("grading_type") or ""
        if not name or kind not in Subject.GradingType.values:
            error = "اسم المادة ونوع التقدير مطلوبان."
        else:
            row = Subject.objects.create(name=name, grading_type=kind, is_active=request.POST.get("is_active") != "0")
            write_audit(request.user, "save_subject", "subjects", row.pk, new_value={"name": name, "grading_type": kind}, request=request)
            return redirect("grading:grading_subjects")
    return render(request, "grading/subjects.html", _shell("grading", rows=Subject.objects.all(), error=error))


def scales(request):
    error = ""
    if request.method == "POST" and request.POST.get("action") == "scale":
        name = (request.POST.get("name") or "").strip()
        if not name:
            error = "اسم السلم مطلوب."
        else:
            row = RatingScale.objects.create(name=name)
            write_audit(request.user, "save_scale", "rating_scales", row.pk, new_value={"name": name}, request=request)
            return redirect("grading:grading_scales")
    if request.method == "POST" and request.POST.get("action") == "label":
        scale = get_object_or_404(RatingScale, pk=request.POST.get("scale") or 0)
        text = (request.POST.get("text") or "").strip()
        if not text:
            error = "التسمية مطلوبة."
        else:
            value = (request.POST.get("value") or "").strip()
            row = RatingLabel.objects.create(
                scale=scale,
                text=text,
                position=scale.labels.count(),
                value=value or None,
            )
            write_audit(request.user, "save_scale", "rating_labels", row.pk, new_value={"text": text, "scale": scale.pk}, request=request)
            return redirect("grading:grading_scales")
    return render(
        request,
        "grading/scales.html",
        _shell("grading", rows=RatingScale.objects.prefetch_related("labels"), error=error),
    )


def structure(request):
    year = _year_from(request.GET.get("year"))
    school_class = SchoolClass.objects.filter(pk=request.GET.get("class") or 0).first()
    rows = []
    totals = []
    if year is not None and school_class is not None:
        rows = ClassSubject.objects.filter(academic_year=year, school_class=school_class).select_related("program", "subject", "rating_scale")
        for program in Program.objects.filter(class_links__academic_year=year, class_links__school_class=school_class).distinct():
            totals.append({"program": program, "total": program_total_max(school_class, year, program)})
    return render(
        request,
        "grading/structure.html",
        _shell(
            "grading",
            years=_years(),
            classes=_classes(),
            year=year,
            school_class=school_class,
            rows=rows,
            totals=totals,
            programs=Program.objects.all(),
            subjects=Subject.objects.filter(is_active=True),
            scales=RatingScale.objects.all(),
            links=ClassProgram.objects.filter(academic_year=year, school_class=school_class) if year and school_class else [],
            error=request.GET.get("error", ""),
            warning=request.GET.get("warning", ""),
        ),
    )


def structure_save(request):
    if request.method != "POST":
        return redirect("grading:grading_structure")
    year = get_object_or_404(AcademicYear, pk=request.POST.get("year") or 0)
    school_class = get_object_or_404(SchoolClass, pk=request.POST.get("class") or 0)
    program = get_object_or_404(Program, pk=request.POST.get("program") or 0)
    subject = get_object_or_404(Subject, pk=request.POST.get("subject") or 0)
    ClassProgram.objects.get_or_create(academic_year=year, school_class=school_class, program=program)
    final = (request.POST.get("final_grade") or "").strip()
    scale = RatingScale.objects.filter(pk=request.POST.get("scale") or 0).first()
    if subject.grading_type == Subject.GradingType.NUMERIC and not final:
        return redirect(f"/grading/structure/?year={year.pk}&class={school_class.pk}&error=الدرجة النهائية مطلوبة للمادة الرقمية.")
    row = ClassSubject.objects.filter(academic_year=year, school_class=school_class, program=program, subject=subject).first()
    warning = ""
    if row is not None and final:
        from apps.academics.grading import _amount

        try:
            new_max = _amount(final)
        except GradingError as exc:
            return redirect(f"/grading/structure/?year={year.pk}&class={school_class.pk}&error={exc.message}")
        count = marks_over_maximum(row, new_max)
        if count:
            warning = f"تحذير: {count} درجة مُدخلة أعلى من الحد الجديد. التغيير مسموح ولم تُمس الدرجات."
        row.final_grade = new_max
        row.rating_scale = scale
        row.save(update_fields=["final_grade", "rating_scale"])
    else:
        from apps.academics.grading import _amount

        grade = None
        if final:
            try:
                grade = _amount(final)
            except GradingError as exc:
                return redirect(f"/grading/structure/?year={year.pk}&class={school_class.pk}&error={exc.message}")
        row = ClassSubject.objects.create(
            academic_year=year,
            school_class=school_class,
            program=program,
            subject=subject,
            final_grade=grade,
            rating_scale=scale,
            position=ClassSubject.objects.filter(academic_year=year, school_class=school_class).count(),
        )
    write_audit(
        request.user,
        "save_class_subject",
        "class_subjects",
        row.pk,
        new_value={"subject": subject.pk, "final_grade": str(row.final_grade or ""), "warning": warning},
        request=request,
    )
    return redirect(f"/grading/structure/?year={year.pk}&class={school_class.pk}&warning={warning}")


def structure_copy(request):
    if request.method != "POST":
        return redirect("grading:grading_structure")
    try:
        copy_structure(
            request.user,
            SchoolClass.objects.filter(pk=request.POST.get("source_class") or 0).first(),
            AcademicYear.objects.filter(pk=request.POST.get("source_year") or 0).first(),
            SchoolClass.objects.filter(pk=request.POST.get("target_class") or 0).first(),
            AcademicYear.objects.filter(pk=request.POST.get("target_year") or 0).first(),
            request,
        )
    except GradingError as exc:
        target = request.POST.get("target_year") or ""
        school_class = request.POST.get("target_class") or ""
        return redirect(f"/grading/structure/?year={target}&class={school_class}&error={exc.message}")
    return redirect(f"/grading/structure/?year={request.POST.get('target_year')}&class={request.POST.get('target_class')}")


def evaluations(request):
    year = _year_from(request.GET.get("year") or request.POST.get("year"))
    school_class = SchoolClass.objects.filter(pk=(request.GET.get("class") or request.POST.get("class") or 0)).first()
    error = ""
    if school_class is not None and year is not None:
        ensure_absence_item(school_class, year)
    if request.method == "POST" and school_class and year:
        item = EvaluationItem.objects.filter(pk=request.POST.get("item") or 0, academic_year=year, school_class=school_class).first()
        if item is None:
            name = (request.POST.get("name") or "").strip()
            if not name:
                error = "اسم البند مطلوب."
            else:
                item = EvaluationItem.objects.create(
                    academic_year=year,
                    school_class=school_class,
                    name=name,
                    rating_scale=RatingScale.objects.filter(pk=request.POST.get("scale") or 0).first(),
                    position=EvaluationItem.objects.filter(academic_year=year, school_class=school_class).count(),
                )
                write_audit(request.user, "save_evaluation_item", "evaluation_items", item.pk, new_value={"name": name}, request=request)
                return redirect(f"/grading/evaluations/?year={year.pk}&class={school_class.pk}")
        else:
            if item.source != "absence":
                item.name = (request.POST.get("name") or item.name).strip()
            else:
                renamed = (request.POST.get("name") or "").strip()
                if renamed:
                    item.name = renamed
            item.show_on_report = request.POST.get("show_on_report") == "1"
            item.save()
            write_audit(
                request.user,
                "save_evaluation_item",
                "evaluation_items",
                item.pk,
                new_value={"name": item.name, "show_on_report": item.show_on_report},
                request=request,
            )
            return redirect(f"/grading/evaluations/?year={year.pk}&class={school_class.pk}")
    rows = []
    if school_class and year:
        rows = EvaluationItem.objects.filter(academic_year=year, school_class=school_class).select_related("rating_scale")
    return render(
        request,
        "grading/evaluations.html",
        _shell("grading", years=_years(), classes=_classes(), year=year, school_class=school_class, rows=rows, scales=RatingScale.objects.all(), error=error),
    )


def terms(request):
    year = _year_from(request.GET.get("year"))
    months = GradingMonth.objects.filter(academic_year=year).select_related("term") if year else []
    return render(
        request,
        "grading/terms.html",
        _shell(
            "grading",
            years=_years(),
            year=year,
            terms=GradingTerm.objects.filter(academic_year=year) if year else [],
            months=months,
            term_count=term_count_setting(),
            error=request.GET.get("error", ""),
            can_edit=request.user.role == User.Role.ADMIN,
        ),
    )


def terms_save(request):
    if request.method != "POST":
        return redirect("grading:grading_terms")
    year = get_object_or_404(AcademicYear, pk=request.POST.get("year") or 0)
    try:
        if "term_count" in request.POST and request.POST.get("action") == "count":
            save_term_count(request.user, request.POST.get("term_count"), request)
        elif request.POST.get("action") == "term":
            add_term(request.user, year, request.POST.get("name"), request)
        else:
            term = get_object_or_404(GradingTerm, pk=request.POST.get("term") or 0, academic_year=year)
            month = GradingMonth.objects.filter(pk=request.POST.get("month") or 0, academic_year=year).first()
            save_month(
                request.user,
                year,
                term,
                request.POST.get("name"),
                _date(request.POST.get("start")),
                _date(request.POST.get("end")),
                month=month,
                request=request,
            )
    except GradingError as exc:
        return redirect(f"/grading/terms/?year={year.pk}&error={exc.message}")
    return redirect(f"/grading/terms/?year={year.pk}")


def month_close(request, pk):
    month = get_object_or_404(GradingMonth, pk=pk)
    if request.method != "POST":
        return redirect(f"/grading/terms/?year={month.academic_year_id}")
    try:
        close_month(request.user, month, request, request.POST.get("confirm_reason"))
    except GradingError as exc:
        return redirect(f"/grading/terms/?year={month.academic_year_id}&error={exc.message}")
    return redirect(f"/grading/terms/?year={month.academic_year_id}")


def month_reopen(request, pk):
    month = get_object_or_404(GradingMonth, pk=pk)
    if request.method != "POST":
        return redirect(f"/grading/terms/?year={month.academic_year_id}")
    try:
        reopen_month(request.user, month, request.POST.get("reason"), request)
    except GradingError as exc:
        return redirect(f"/grading/terms/?year={month.academic_year_id}&error={exc.message}")
    return redirect(f"/grading/terms/?year={month.academic_year_id}")


def assignments(request):
    year = _year_from(request.GET.get("year"))
    section = ClassSection.objects.filter(pk=request.GET.get("section") or 0, year=year).select_related("school_class").first() if year else None
    subjects = []
    if section is not None and section.school_class_id:
        subjects = ClassSubject.objects.filter(academic_year=year, school_class=section.school_class).select_related("subject", "program")
    return render(
        request,
        "grading/assignments.html",
        _shell(
            "grading",
            years=_years(),
            year=year,
            sections=ClassSection.objects.filter(year=year).select_related("school_class") if year else [],
            section=section,
            subjects=subjects,
            teachers=User.objects.with_role(User.Role.TEACHER).order_by("first_name", "id"),
            rows=TeacherAssignment.objects.filter(academic_year=year).select_related("teacher", "section", "subject", "program") if year else [],
            drafts=TeacherAssignment.objects.filter(academic_year=year, status=TeacherAssignment.Status.DRAFT).select_related("teacher", "section", "subject") if year else [],
            flags=AssignmentCopyFlag.objects.filter(target_year=year) if year else [],
            needs=needs_reassignment(year) if year else [],
            homerooms=HomeroomTeacher.objects.filter(academic_year=year).select_related("section", "teacher") if year else [],
            error=request.GET.get("error", ""),
            warning=request.GET.get("warning", ""),
        ),
    )


def assignment_save(request):
    if request.method != "POST":
        return redirect("grading:grading_assignments")
    year = get_object_or_404(AcademicYear, pk=request.POST.get("year") or 0)
    section = get_object_or_404(ClassSection, pk=request.POST.get("section") or 0)
    try:
        _row, warning = save_assignment(
            request.user,
            year,
            section,
            get_object_or_404(Subject, pk=request.POST.get("subject") or 0),
            get_object_or_404(Program, pk=request.POST.get("program") or 0),
            get_object_or_404(User, pk=request.POST.get("teacher") or 0),
            request.POST.get("confirm") == "1",
            request,
        )
    except GradingError as exc:
        return redirect(f"/grading/assignments/?year={year.pk}&section={section.pk}&error={exc.message}")
    return redirect(f"/grading/assignments/?year={year.pk}&section={section.pk}&warning={warning}")


def assignment_copy(request):
    if request.method != "POST":
        return redirect("grading:grading_assignments")
    target = get_object_or_404(AcademicYear, pk=request.POST.get("target_year") or 0)
    source = get_object_or_404(AcademicYear, pk=request.POST.get("source_year") or 0)
    try:
        copy_assignments_as_draft(request.user, source, target, request)
    except GradingError as exc:
        return redirect(f"/grading/assignments/?year={target.pk}&error={exc.message}")
    return redirect(f"/grading/assignments/?year={target.pk}")


def assignment_confirm(request, pk):
    row = get_object_or_404(TeacherAssignment, pk=pk)
    if request.method != "POST":
        return redirect(f"/grading/assignments/?year={row.academic_year_id}")
    try:
        confirm_assignment(request.user, row, request.POST.get("confirm") == "1", request)
    except GradingError as exc:
        return redirect(f"/grading/assignments/?year={row.academic_year_id}&error={exc.message}")
    return redirect(f"/grading/assignments/?year={row.academic_year_id}")


def assignment_confirm_all(request):
    if request.method != "POST":
        return redirect("grading:grading_assignments")
    year = get_object_or_404(AcademicYear, pk=request.POST.get("year") or 0)
    try:
        confirm_all_assignments(request.user, year, request)
    except GradingError as exc:
        return redirect(f"/grading/assignments/?year={year.pk}&error={exc.message}")
    return redirect(f"/grading/assignments/?year={year.pk}")


def reassign(request):
    year = _year_from(request.GET.get("year") or request.POST.get("year"))
    source = User.objects.with_role(User.Role.TEACHER).filter(pk=(request.GET.get("source") or request.POST.get("source") or 0)).first()
    target = User.objects.with_role(User.Role.TEACHER).filter(pk=(request.GET.get("target") or request.POST.get("target") or 0)).first()
    preview = []
    if year and source:
        preview = TeacherAssignment.objects.filter(academic_year=year, teacher=source, status=TeacherAssignment.Status.ACTIVE).select_related("section", "subject")
    error = ""
    if request.method == "POST":
        try:
            reassign_teacher(request.user, year, source, target, request)
        except GradingError as exc:
            error = exc.message
        else:
            return redirect(f"/grading/assignments/?year={year.pk}")
    return render(
        request,
        "grading/reassign.html",
        _shell(
            "grading",
            years=_years(),
            year=year,
            teachers=User.objects.with_role(User.Role.TEACHER).order_by("first_name"),
            source=source,
            target=target,
            preview=preview,
            error=error,
        ),
    )


def homeroom(request):
    if request.method != "POST":
        return redirect("grading:grading_assignments")
    section = get_object_or_404(ClassSection, pk=request.POST.get("section") or 0)
    try:
        save_homeroom(request.user, section, get_object_or_404(User, pk=request.POST.get("teacher") or 0), request)
    except GradingError as exc:
        return redirect(f"/grading/assignments/?year={section.year_id}&error={exc.message}")
    return redirect(f"/grading/assignments/?year={section.year_id}&section={section.pk}")


def my_classes(request):
    if not request.user.has_role(User.Role.TEACHER):
        return HttpResponseForbidden("هذه الصفحة للمعلم.")
    rows = (
        TeacherAssignment.objects.filter(teacher=request.user, status=TeacherAssignment.Status.ACTIVE)
        .select_related("section", "section__school_class", "subject", "program", "academic_year")
        .order_by("academic_year_id", "section_id")
    )
    year_ids = {row.academic_year_id for row in rows}
    months = GradingMonth.objects.filter(status=GradingMonth.Status.OPEN, academic_year_id__in=year_ids)
    return render(request, "grading/my_classes.html", _shell("classes", rows=rows, open_months=months))


def my_section(request, pk):
    if not request.user.has_role(User.Role.TEACHER):
        return HttpResponseForbidden("هذه الصفحة للمعلم.")
    section = get_object_or_404(ClassSection, pk=pk)
    if not teacher_can_see_section(request.user, section):
        from django.http import Http404

        raise Http404()
    students = visible_students(request.user, section)
    return render(request, "grading/my_section.html", _shell("classes", section=section, students=students))


def my_student(request, pk):
    if not request.user.has_role(User.Role.TEACHER):
        return HttpResponseForbidden("هذه الصفحة للمعلم.")
    student = get_object_or_404(Student, pk=pk, status=Student.Status.ACTIVE)
    if student.section_id is None or not teacher_can_see_section(request.user, student.section):
        from django.http import Http404

        raise Http404()
    return render(
        request,
        "grading/my_student.html",
        _shell("classes", student=student, section=student.section),
    )
