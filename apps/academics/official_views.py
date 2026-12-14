"""شاشات إدخال ورقة التقييم الشهري ومعاينتها."""

from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render

from apps.academics.models import AcademicYear, GradingMonth, SchoolClass
from apps.academics.official import (
    RATING_WORDS,
    OfficialError,
    class_roster,
    entry_choices,
    entry_lines,
    official_month,
    paper_for,
    prepare_official,
    publish_class,
    save_entry,
    whatsapp_links,
)
from apps.academics.official_pdf import render_papers
from apps.accounts.models import User
from apps.finance.billing import current_academic_year


def _classes():
    return SchoolClass.objects.filter(is_active=True).order_by("sort_order", "id")


def _years():
    return AcademicYear.objects.order_by("-start_year", "-id")


def _selected_year(raw):
    """السنة المختارة، وإلا السنة الدراسية النشطة. الدرجات تبقى مربوطة بسنتها."""
    if str(raw or "").isdigit():
        row = AcademicYear.objects.filter(pk=int(raw)).first()
        if row is not None:
            return row
    return current_academic_year()


def _selected_class(year, raw):
    if year is None or not str(raw or "").isdigit():
        return None
    return SchoolClass.objects.filter(pk=int(raw), is_active=True).first()


def _months(year):
    if year is None:
        return []
    return list(GradingMonth.objects.filter(academic_year=year).order_by("start_date", "id"))


# الأدوار التي ترى كل مواد الصف. المعلم لا يراها إلا موادّه المسندة.
GRADE_FULL_ROLES = (User.Role.ADMIN, User.Role.EXAMS, User.Role.REGISTRAR)


def _visible_choices(user, year, school_class, choices):
    """كل المواد للإدارة، ومواد المعلم المسندة فقط. أدوار الموظف تُجمع لا تُستبدل."""
    if year is None or school_class is None or user.has_role(*GRADE_FULL_ROLES):
        return choices
    from apps.academics.models import HomeroomTeacher, TeacherAssignment

    assigned = set(
        TeacherAssignment.objects.filter(
            teacher=user,
            academic_year=year,
            school_class=school_class,
            status=TeacherAssignment.Status.ACTIVE,
        ).values_list("subject_id", flat=True)
    )
    is_homeroom = HomeroomTeacher.objects.filter(
        teacher=user,
        academic_year=year,
        section__school_class=school_class,
    ).exists()
    return [
        item
        for item in choices
        if (item["kind"] == "number" and item["row"].subject_id in assigned)
        or (item["kind"] == "rating" and is_homeroom)
    ]


def class_subjects_json(request):
    """يرجع مواد الصف كـ JSON للاستخدام في AJAX."""
    year = _selected_year(request.GET.get("year"))
    school_class = _selected_class(year, request.GET.get("school_class"))
    if year is None or school_class is None:
        return JsonResponse({"choices": []})

    # تجهيز مواد الورقة عند طلب الإدارة حتى لا تبقى القائمة فارغة.
    current = current_academic_year()
    if current is not None and year.pk == current.pk and request.user.has_role(*GRADE_FULL_ROLES):
        try:
            prepare_official(year, school_class)
        except OfficialError:
            pass

    choices = _visible_choices(request.user, year, school_class, entry_choices(school_class, year))
    return JsonResponse({"choices": [{"key": c["key"], "name": c["name"]} for c in choices]})


def grade_entry(request):
    current = current_academic_year()
    year = _selected_year(request.POST.get("year") or request.GET.get("year"))
    school_class = _selected_class(year, request.POST.get("school_class") or request.GET.get("school_class"))
    error = ""
    if (
        school_class is not None
        and year is not None
        and current is not None
        and year.pk == current.pk
        and request.user.has_role(*GRADE_FULL_ROLES)
    ):
        try:
            prepare_official(year, school_class)
        except OfficialError as exc:
            error = exc.message
    months = _months(year)
    month = official_month(year, request.POST.get("month") or request.GET.get("month"))
    choices = (
        []
        if school_class is None or year is None
        else _visible_choices(request.user, year, school_class, entry_choices(school_class, year))
    )
    selected = (request.POST.get("subject") or request.GET.get("subject") or "").strip()
    choice = next((row for row in choices if row["key"] == selected), None)
    roster = [] if school_class is None or year is None else class_roster(school_class, year)
    if request.method == "POST" and request.POST.get("action") == "save":
        if choice is None or month is None:
            error = error or "اختر الصف والشهر والمادة."
        else:
            posted = []
            for enrollment in roster:
                posted.append(
                    (
                        enrollment.student_id,
                        request.POST.get(f"grade-{enrollment.student_id}") or "",
                        request.POST.get(f"note-{enrollment.student_id}") or "",
                    )
                )
            try:
                save_entry(request.user, roster, month, choice, posted, request)
            except OfficialError as exc:
                error = exc.message
            else:
                return redirect(
                    f"{request.path}?year={year.pk}&school_class={school_class.pk}&month={month.pk}&subject={choice['key']}"
                )
    lines = [] if choice is None or month is None else entry_lines(roster, month, choice)
    return render(
        request,
        "grading/official_entry.html",
        {
            "active": "grade_entry",
            "show_tabs": False,
            "year": year,
            "current_year": current,
            "years": _years(),
            "classes": _classes(),
            "school_class": school_class,
            "months": months,
            "month": month,
            "choices": choices,
            "choice": choice,
            "lines": lines,
            "ratings": RATING_WORDS,
            "error": error,
        },
    )


def monthly_sheet(request):
    year = current_academic_year()
    school_class = _selected_class(year, request.POST.get("school_class") or request.GET.get("school_class"))
    error = ""
    notice = ""
    if school_class is not None and year is not None:
        try:
            prepare_official(year, school_class)
        except OfficialError as exc:
            error = exc.message
    months = _months(year)
    month = official_month(year, request.POST.get("month") or request.GET.get("month"))
    roster = [] if school_class is None or year is None else class_roster(school_class, year)
    if request.method == "POST" and request.POST.get("action") == "publish":
        try:
            publish_class(request.user, school_class, year, month, request)
        except OfficialError as exc:
            error = exc.message
        else:
            notice = "اعتُمدت الصحيفة وظهرت في بوابة ولي الأمر."
    papers = [paper_for(row.student, school_class, year) for row in roster] if school_class is not None and year is not None else []
    if request.GET.get("export") == "pdf" and papers:
        payload = render_papers(papers)
        response = HttpResponse(payload, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="monthly-{school_class.pk}.pdf"'
        return response
    links = whatsapp_links(roster, month) if month is not None and roster else []
    return render(
        request,
        "grading/official_monthly.html",
        {
            "active": "monthly",
            "show_tabs": False,
            "year": year,
            "classes": _classes(),
            "school_class": school_class,
            "months": months,
            "month": month,
            "papers": papers,
            "links": links,
            "error": error,
            "notice": notice,
        },
    )