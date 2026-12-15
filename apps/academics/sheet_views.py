"""شاشات نشر الصحيفة والطباعة. ولي الأمر له مساراته في بوابة الأهل."""

from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from apps.academics.models import AcademicYear, ClassSection, GradingMonth, ReportSnapshot, SchoolClass
from apps.academics.sheet_pdf import blank_sheet, render_pdf, render_png
from apps.academics.sheets import (
    CAP_KEY,
    PORTAL_KEY,
    SheetError,
    batch_cap,
    current_snapshots,
    history_snapshots,
    load_template,
    mark_notified,
    notify_rows,
    pending_rows,
    portal_base,
    preview_section,
    publish_section,
    reissue_students,
    save_template,
    sheet_context,
    yearly_sheet,
)
from apps.students.models import Student


def _pdf_response(sheets, filename):
    payload = render_pdf(sheets)
    response = HttpResponse(payload, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def sheets_home(request):
    months = GradingMonth.objects.select_related("academic_year").order_by("start_date", "id")
    sections = ClassSection.objects.filter(school_class__isnull=False).select_related("school_class", "year")
    return render(
        request,
        "grading/sheets_home.html",
        {"active": "sheets", "months": months, "sections": sections},
    )


def sheet_template(request):
    template = load_template()
    error = ""
    if request.method == "POST":
        try:
            save_template(request.user, request.POST, request)
        except SheetError as exc:
            error = exc.message
        else:
            return redirect("grading:grading_sheet_template")
        template = load_template()
    from apps.academics.models import ReportNoticeTemplate, SchoolSetting

    notice = ReportNoticeTemplate.objects.order_by("id").first()
    return render(
        request,
        "grading/sheet_template.html",
        {
            "active": "sheets",
            "template": template,
            "error": error,
            "notice": "" if notice is None else notice.body,
            "portal_base": SchoolSetting.objects.filter(key=PORTAL_KEY).values_list("value", flat=True).first() or "",
            "batch_cap": SchoolSetting.objects.filter(key=CAP_KEY).values_list("value", flat=True).first() or "",
            "portal_ok": portal_base() or "",
        },
    )


def publish(request, section_id, month_id):
    section = get_object_or_404(ClassSection.objects.select_related("school_class", "year"), pk=section_id)
    month = get_object_or_404(GradingMonth, pk=month_id, academic_year=section.year)
    error = ""
    if request.method == "POST":
        try:
            publish_section(request.user, section, month, request)
        except SheetError as exc:
            error = exc.message
        else:
            return redirect("grading:grading_sheet_publish", section_id=section.pk, month_id=month.pk)
    try:
        page = preview_section(section, month)
    except SheetError as exc:
        raise Http404(exc.message) from exc
    return render(
        request,
        "grading/sheet_publish.html",
        {"active": "sheets", "section": section, "month": month, "page": page, "error": error},
    )


def staff_sheet(request, pk):
    student = get_object_or_404(Student.objects.select_related("school_class", "family"), pk=pk)
    sheet = yearly_sheet(student)
    if sheet is None:
        raise Http404()
    month_id = request.GET.get("month")
    history = []
    if str(month_id).isdigit():
        month = GradingMonth.objects.filter(pk=int(month_id)).first()
        if month is not None:
            history = history_snapshots(student, month)
    return render(
        request,
        "grading/sheet_page.html",
        {"active": "sheets", "history": history, "student": student, **sheet_context(sheet)},
    )


def staff_pdf(request, pk):
    student = get_object_or_404(Student, pk=pk)
    sheet = yearly_sheet(student)
    if sheet is None:
        raise Http404()
    return _pdf_response([sheet], f"sheet-{student.pk}.pdf")


def reissue_student(request, pk):
    if request.method != "POST":
        return redirect("grading:grading_sheet_student", pk=pk)
    student = get_object_or_404(Student, pk=pk)
    snapshot = current_snapshots(student, ReportSnapshot.ReportType.MONTHLY)
    month = get_object_or_404(GradingMonth, pk=request.POST.get("month"))
    current = next((row for row in snapshot if row.month_id == month.pk), None)
    if current is None:
        raise Http404()
    try:
        reissue_students(request.user, [student], current.section, month, request.POST.get("reason"), request)
    except SheetError as exc:
        return redirect(f"/grading/sheets/student/{student.pk}/?error={exc.message}")
    return redirect("grading:grading_sheet_student", pk=student.pk)


def reissue_section(request, section_id, month_id):
    section = get_object_or_404(ClassSection, pk=section_id)
    month = get_object_or_404(GradingMonth, pk=month_id)
    if request.method != "POST":
        return redirect("grading:grading_sheet_publish", section_id=section.pk, month_id=month.pk)
    students = [row.student for row in ReportSnapshot.objects.filter(section=section, month=month, is_current=True).select_related("student")]
    try:
        reissue_students(request.user, students, section, month, request.POST.get("reason"), request)
    except SheetError as exc:
        return redirect(f"/grading/sheets/publish/{section.pk}/{month.pk}/?error={exc.message}")
    return redirect("grading:grading_sheet_publish", section_id=section.pk, month_id=month.pk)


def batch_pdf(request, section_id, year_id):
    section = get_object_or_404(ClassSection, pk=section_id, year_id=year_id)
    cap = batch_cap()
    if cap is None:
        return HttpResponse("حد صفحات الدفعة غير محفوظ.", status=400)
    students = []
    seen = set()
    rows = (
        ReportSnapshot.objects.filter(section=section, is_current=True, month__academic_year_id=year_id)
        .select_related("student")
        .order_by("student__given_name", "student_id")
    )
    for row in rows:
        if row.student_id in seen:
            continue
        seen.add(row.student_id)
        students.append(row.student)
    students = students[:cap]
    sheets = [yearly_sheet(student) for student in students]
    sheets = [sheet for sheet in sheets if sheet is not None]
    if not sheets:
        raise Http404()
    return _pdf_response(sheets, f"sheets-{section.pk}.pdf")


def blank_pdf(request, year_id, class_id):
    year = get_object_or_404(AcademicYear, pk=year_id)
    school_class = get_object_or_404(SchoolClass, pk=class_id)
    try:
        sheet = blank_sheet(school_class, year)
    except SheetError as exc:
        raise Http404(exc.message) from exc
    return _pdf_response([sheet], f"blank-{school_class.pk}.pdf")


def pending(request):
    school_class = None
    month = None
    if str(request.GET.get("class") or "").isdigit():
        school_class = SchoolClass.objects.filter(pk=int(request.GET["class"])).first()
    if str(request.GET.get("month") or "").isdigit():
        month = GradingMonth.objects.filter(pk=int(request.GET["month"])).first()
    return render(
        request,
        "grading/sheet_pending.html",
        {
            "active": "sheets",
            "rows": pending_rows(school_class, month),
            "classes": SchoolClass.objects.all(),
            "months": GradingMonth.objects.order_by("start_date", "id"),
            "chosen_class": school_class,
            "chosen_month": month,
        },
    )


def notify(request):
    month = None
    if str(request.GET.get("month") or request.POST.get("month") or "").isdigit():
        month = GradingMonth.objects.filter(pk=int(request.GET.get("month") or request.POST.get("month"))).first()
    error = ""
    if request.method == "POST" and month is not None:
        snapshot = ReportSnapshot.objects.filter(pk=request.POST.get("snapshot"), month=month, is_current=True).first()
        if snapshot is None:
            raise Http404()
        try:
            mark_notified(request.user, snapshot, request)
        except SheetError as exc:
            error = exc.message
        else:
            return redirect(f"/grading/sheets/notify/?month={month.pk}")
    rows, problem = ([], "") if month is None else notify_rows(month)
    return render(
        request,
        "grading/sheet_notify.html",
        {
            "active": "sheets",
            "months": GradingMonth.objects.order_by("start_date", "id"),
            "month": month,
            "rows": rows,
            "problem": problem or error,
        },
    )
