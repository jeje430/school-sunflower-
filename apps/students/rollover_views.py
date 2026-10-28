"""إغلاق السنة وفتح سنة جديدة. التأكيد للمدير، وقرارات الترفيع للتسجيل أيضًا."""

from datetime import datetime

from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render

from apps.academics.models import ClassSection, ClassStep, SchoolClass, SchoolSetting
from apps.accounts.models import User
from apps.finance.billing import default_plan, generate_invoices
from apps.finance.models import Invoice
from apps.students.attendance import DAYS_KEY, school_day_names

from .enrollment import (
    CONFIRM_PHRASE,
    RolloverError,
    apply_bulk,
    arrears_policy,
    confirm_rollover,
    copy_year_setup,
    correct_enrollment,
    decision_counts,
    ensure_decisions,
    latest_confirmed,
    open_draft,
    ensure_standard_sequence,
    open_rollover,
    previous_year_balances,
    progression_counts,
    run_year_rollover,
    save_arrears_policy,
    save_class_sequence,
    save_decisions,
    standard_preview,
    undo_rollover,
)
from .models import Enrollment, PromotionDecision


def _date(raw):
    try:
        return datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _ladder(classes, steps):
    by_class = {step.school_class_id: step for step in steps}
    ordered_steps = sorted(steps, key=lambda step: (step.position, step.pk))
    ordered = sorted(
        classes,
        key=lambda item: (
            by_class[item.pk].position if item.pk in by_class else 10**9,
            item.sort_order,
            item.pk,
        ),
    )
    rows = []
    for item in ordered:
        step = by_class.get(item.pk)
        next_value = ""
        if step and step.is_final:
            next_value = "final"
        elif step:
            nxt = next((other for other in ordered_steps if other.position > step.position), None)
            next_value = str(nxt.school_class_id) if nxt else "final"
        rows.append({"item": item, "next": next_value, "is_final": next_value == "final"})
    return rows


def _home_context(request, error=""):
    draft = open_draft()
    confirmed = latest_confirmed()
    if draft is not None:
        ensure_decisions(draft)
    if getattr(request.user, "role", "") == User.Role.ADMIN:
        try:
            ensure_standard_sequence(request.user, request)
        except RolloverError as exc:
            error = error or exc.message
    classes = list(SchoolClass.objects.filter(is_active=True).order_by("sort_order", "name"))
    steps = list(ClassStep.objects.select_related("school_class").order_by("position"))
    promote_count, graduate_count = progression_counts()
    return {
        "active": "rollover",
        "draft": draft,
        "confirmed": confirmed,
        "error": error,
        "phrase": CONFIRM_PHRASE,
        "counts": decision_counts(draft) if draft else None,
        "policy": arrears_policy(),
        "steps": steps,
        "classes": classes,
        "ladder": _ladder(classes, steps),
        "preview": standard_preview(),
        "promote_count": promote_count,
        "graduate_count": graduate_count,
        "school_days": "، ".join(school_day_names()),
        "days_key": SchoolSetting.objects.filter(key=DAYS_KEY).first(),
        "is_admin": request.user.role == User.Role.ADMIN,
        "no_terms": True,
    }


@login_required
def year_rollover(request):
    return render(request, "students/rollover.html", _home_context(request))


@login_required
def year_rollover_open(request):
    if request.method != "POST":
        return redirect("students:year_rollover")
    try:
        open_rollover(
            request.user,
            request.POST.get("name"),
            _date(request.POST.get("start")),
            _date(request.POST.get("end")),
            request,
        )
    except RolloverError as exc:
        return render(request, "students/rollover.html", _home_context(request, exc.message))
    return redirect("students:year_rollover")


@login_required
def year_rollover_copy(request):
    if request.method != "POST":
        return redirect("students:year_rollover")
    draft = open_draft()
    if draft is None:
        return redirect("students:year_rollover")
    try:
        copy_year_setup(request.user, draft, request)
    except RolloverError as exc:
        return render(request, "students/rollover.html", _home_context(request, exc.message))
    return redirect("students:year_rollover")


@login_required
@login_required
def year_rollover_run(request):
    if request.user.role != User.Role.ADMIN:
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden("تأكيد الترفيع للمدير فقط.")
    if request.method != "POST":
        return redirect("students:year_rollover")
    try:
        run_year_rollover(
            request.user,
            request.POST.get("name"),
            _date(request.POST.get("start")),
            _date(request.POST.get("end")),
            request,
        )
    except RolloverError as exc:
        return render(request, "students/rollover.html", _home_context(request, exc.message))
    return redirect("students:year_rollover_invoices")


def year_rollover_sequence(request):
    error = ""
    if request.method == "POST":
        try:
            if request.POST.get("policy"):
                save_arrears_policy(request.user, request.POST.get("policy"), request)
            else:
                save_class_sequence(request.user, request.POST, request)
        except RolloverError as exc:
            error = exc.message
        else:
            return redirect("students:year_rollover")
    return render(request, "students/rollover.html", _home_context(request, error))


@login_required
def year_rollover_promote(request):
    draft = open_draft()
    if draft is None:
        return render(request, "students/rollover.html", _home_context(request, "لا توجد مسودة."))
    error = ""
    if request.method == "POST":
        try:
            if request.POST.get("bulk_decision"):
                apply_bulk(request.user, draft, request.POST, request)
            else:
                save_decisions(request.user, draft, request.POST, request)
        except RolloverError as exc:
            error = exc.message
        else:
            return redirect("students:year_rollover_promote")
    ensure_decisions(draft)
    rows = []
    for row in draft.decisions.select_related("student", "student__school_class", "student__section", "student__family", "target_class", "target_section"):
        balances = previous_year_balances(row.student.family, draft.target_year)
        rows.append({"row": row, "balances": balances})
    return render(
        request,
        "students/rollover_promote.html",
        {
            "active": "rollover",
            "draft": draft,
            "rows": rows,
            "error": error,
            "decisions": PromotionDecision.Decision.choices,
            "classes": SchoolClass.objects.filter(is_active=True),
            "sections": ClassSection.objects.filter(year=draft.target_year).select_related("school_class"),
            "policy": arrears_policy(),
            "is_admin": request.user.role == User.Role.ADMIN,
        },
    )


@login_required
def year_rollover_preview(request):
    draft = open_draft()
    confirmed = latest_confirmed()
    subject = draft or confirmed
    if subject is None:
        return redirect("students:year_rollover")
    return render(
        request,
        "students/rollover_preview.html",
        {
            "active": "rollover",
            "draft": draft,
            "confirmed": confirmed,
            "counts": decision_counts(subject),
            "phrase": CONFIRM_PHRASE,
            "is_admin": request.user.role == User.Role.ADMIN,
        },
    )


@login_required
def year_rollover_confirm(request):
    if request.method != "POST":
        return redirect("students:year_rollover_preview")
    draft = open_draft()
    if draft is None:
        return redirect("students:year_rollover")
    try:
        confirm_rollover(request.user, draft, request.POST.get("phrase"), request)
    except RolloverError as exc:
        return render(
            request,
            "students/rollover_preview.html",
            {
                "active": "rollover",
                "draft": draft,
                "confirmed": None,
                "counts": decision_counts(draft),
                "phrase": CONFIRM_PHRASE,
                "error": exc.message,
                "is_admin": True,
            },
        )
    return redirect("students:year_rollover_invoices")


@login_required
def year_rollover_undo(request):
    if request.method != "POST":
        return redirect("students:year_rollover")
    rollover = latest_confirmed()
    if rollover is None:
        return redirect("students:year_rollover")
    try:
        undo_rollover(request.user, rollover, request)
    except RolloverError as exc:
        return render(request, "students/rollover.html", _home_context(request, exc.message))
    return redirect("students:year_rollover")


@login_required
def year_rollover_invoices(request):
    rollover = latest_confirmed()
    if rollover is None:
        return render(request, "students/rollover.html", _home_context(request, "أكّد إغلاق السنة أولًا."))
    year = rollover.target_year
    students = [
        row.student
        for row in Enrollment.objects.filter(academic_year=year, status=Enrollment.Status.ACTIVE).select_related(
            "student", "school_class"
        )
    ]
    error = ""
    if request.method == "POST":
        families = {}
        for student in students:
            families.setdefault(student.family_id, []).append(student)
        for group in families.values():
            error = generate_invoices(group, year, default_plan(), "فواتير السنة الجديدة", request) or ""
            if error:
                break
        if not error:
            return redirect("students:year_rollover_invoices")
    preview = []
    from apps.finance.billing import mandatory_items
    from apps.students.enrollment import billing_class

    for student in students:
        items = mandatory_items(year, billing_class(student, year))
        preview.append({"student": student, "items": items, "has_invoice": Invoice.objects.filter(student=student, academic_year=year).exists()})
    return render(
        request,
        "students/rollover_invoices.html",
        {
            "active": "rollover",
            "rollover": rollover,
            "preview": preview,
            "error": error,
            "enrollments": Enrollment.objects.filter(academic_year=year).exclude(status=Enrollment.Status.REVERTED).select_related("student", "school_class", "section"),
            "classes": SchoolClass.objects.filter(is_active=True),
            "sections": ClassSection.objects.filter(year=year),
        },
    )


@login_required
def year_rollover_correct(request, pk):
    enrollment = get_object_or_404(
        Enrollment.objects.select_related("student", "academic_year", "school_class", "section"),
        pk=pk,
    )
    error = ""
    warning = ""
    invoice = Invoice.objects.filter(student=enrollment.student, academic_year=enrollment.academic_year).first()
    if request.method == "POST":
        school_class = SchoolClass.objects.filter(pk=request.POST.get("school_class") or 0).first()
        section = ClassSection.objects.filter(pk=request.POST.get("section") or 0).first()
        try:
            invoice = correct_enrollment(
                request.user,
                enrollment,
                school_class,
                section,
                request.POST.get("reason"),
                request,
            )
        except RolloverError as exc:
            error = exc.message
        else:
            if invoice is not None:
                warning = "تغيّر الصف في القيد. الفاتورة لم تُمس. أعد الاحتساب من شاشة الفاتورة إن لزم فرق السعر."
            else:
                return redirect("students:year_rollover_invoices")
    return render(
        request,
        "students/rollover_correct.html",
        {
            "active": "rollover",
            "enrollment": enrollment,
            "classes": SchoolClass.objects.filter(is_active=True),
            "sections": ClassSection.objects.filter(year=enrollment.academic_year),
            "error": error,
            "warning": warning,
            "invoice": invoice,
        },
    )
