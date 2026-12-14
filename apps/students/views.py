"""قائمة الطلاب والإضافة والتعديل والأرشفة. الأرقام تُحسب من الجدول."""

import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from apps.accounts.models import User
from apps.academics.audit import write_audit
from apps.academics.models import AcademicYear, SchoolClass
from apps.academics.profile import school_today
from apps.finance.billing import current_academic_year, mandatory_items

from .enrollment import RolloverError, open_enrollment, reenroll_student
from .forms import StudentForm
from .models import Enrollment, Student
from .normalize import normalize_arabic
from .siblings import enroll, form_bounds, price_preview

PAGE_SIZES = (10, 25, 50)


def _guard(request):
    """القائمة والإضافة والتعديل للمدير وموظف التسجيل. غيرهما 403."""
    if not request.user.is_authenticated:
        return redirect("accounts:login")
    if request.user.has_role(User.Role.ADMIN, User.Role.GENERAL_STAFF, User.Role.REGISTRAR):
        return None
    return HttpResponseForbidden("قائمة الطلاب لمدير المدرسة وموظف التسجيل.")


def _admin_only(request):
    """الأرشفة والاستعادة والحذف النهائي للمدير. موظف التسجيل يأخذ 403."""
    if not request.user.is_authenticated:
        return redirect("accounts:login")
    if request.user.role != User.Role.ADMIN:
        return HttpResponseForbidden("الأرشفة والحذف للمدير فقط.")
    return None


def _choice(value, allowed):
    value = (value or "").strip()
    return value if value in allowed else ""


def _cleared_label(student, owing):
    return "غير مخلّص" if student.pk in owing else "مخلّص"


def _owing(students):
    from apps.finance.billing import current_academic_year, owing_student_ids

    return owing_student_ids(students, current_academic_year())


def _search(students, query):
    """نفس تطبيع كشف التكرار: التشكيل والهمزات والمسافات لا تفرّق الأسماء."""
    needle = normalize_arabic(query)
    if not needle:
        return students
    found = []
    for student in students.iterator():
        blob = "".join(
            normalize_arabic(part)
            for part in (
                student.given_name,
                student.father_name,
                student.grandfather_name,
                student.family_name,
                student.mother_name,
                student.seat_number,
                student.father_phone,
                student.mother_phone,
            )
        )
        if needle in blob:
            found.append(student.pk)
    return students.filter(pk__in=found)


def _libyan_query():
    return Q(nationality__icontains="ليبي") | Q(nationality__icontains="libyan") | Q(nationality__iexact="libya")


def _filtered_students(request):
    """بحث بالاسم أو رقم الجلوس أو هاتف الأب أو الأم، مع السنة والصف والحالة والجنسية."""
    students = Student.objects.select_related("school_class")
    grade = request.GET.get("grade", "").strip()
    if not grade.isdigit() or not SchoolClass.objects.filter(pk=grade).exists():
        grade = ""
    raw_status = request.GET.get("status", Student.Status.ACTIVE)
    left_group = (Student.Status.TRANSFERRED, Student.Status.WITHDRAWN)
    if raw_status == "all":
        status = "all"
    elif raw_status in left_group:
        status = Student.Status.TRANSFERRED
        students = students.filter(status__in=left_group)
    elif raw_status in Student.Status.values:
        status = raw_status
        students = students.filter(status=status)
    else:
        status = Student.Status.ACTIVE
        students = students.filter(status=status)
    origin = _choice(request.GET.get("origin"), ("libyan", "foreign"))
    year = request.GET.get("year", "").strip()
    query = request.GET.get("q", "").strip()
    if grade:
        school_class = SchoolClass.objects.filter(pk=grade).first()
        if school_class is not None and school_class.legacy_code:
            students = students.filter(
                Q(school_class=school_class)
                | Q(school_class__isnull=True, grade=school_class.legacy_code)
            )
        elif school_class is not None:
            students = students.filter(school_class=school_class)
    selected_year = AcademicYear.objects.filter(pk=year).first() if year.isdigit() else None
    if selected_year is not None:
        year = str(selected_year.pk)
        students = students.filter(registration_year=selected_year.start_year)
    else:
        year = ""
    if query:
        students = _search(students, query)
    owing = _owing(students)
    if origin == "libyan":
        students = students.filter(_libyan_query())
    elif origin == "foreign":
        students = students.exclude(_libyan_query())
    filters = {
        "grade": grade,
        "status": status,
        "origin": origin,
        "year": year,
        "query": query,
        "owing": owing,
    }
    return students, filters


def _year_names():
    return {row.start_year: row.name for row in AcademicYear.objects.all()}


def _page_size(request):
    try:
        size = int(request.GET.get("per", "10"))
    except ValueError:
        size = 10
    return size if size in PAGE_SIZES else 10


@login_required
def student_list(request):
    blocked = _guard(request)
    if blocked:
        return blocked
    if request.GET.get("export") == "1":
        return _export(request)
    students, filters = _filtered_students(request)
    per = _page_size(request)
    page = Paginator(students, per).get_page(request.GET.get("page"))
    names = _year_names()
    for student in page.object_list:
        student.year_label = names.get(student.registration_year, student.registration_year)
        student.cleared_label = _cleared_label(student, filters["owing"])
    return render(
        request,
        "students/list.html",
        {
            "active": "students",
            "page": page,
            "per": per,
            "grades": SchoolClass.objects.filter(is_active=True),
            "statuses": Student.Status.choices,
            "years": AcademicYear.objects.all(),
            "any_students": Student.objects.exists(),
            "can_archive": request.user.role == User.Role.ADMIN,
            "can_record_payment": request.user.has_role(User.Role.ADMIN, User.Role.FINANCE),
            **filters,
        },
    )


@login_required
def student_create(request):
    blocked = _guard(request)
    if blocked:
        return blocked
    errors = None
    if request.method == "POST":
        errors, count = enroll(request)
        if errors and errors.get("forbidden"):
            return HttpResponseForbidden("تعديل السعر للمدير فقط.")
        if not errors or not (errors.get("error") or errors.get("duplicates")):
            for item in (errors or {}).get("warnings", []):
                messages.warning(request, item["message"])
            messages.success(request, f"تم حفظ {count} من الطلاب.")
            return redirect("students:list")
    bounds = form_bounds()
    width = bounds[1] if bounds else 0
    cards_state = []
    for index in range(width):
        prefix = f"child_{index}_"
        cards_state.append({
            "given_name": request.POST.get(prefix + "given_name", ""),
            "birth_date": request.POST.get(prefix + "birth_date", ""),
            "gender": request.POST.get(prefix + "gender", ""),
            "national_id": request.POST.get(prefix + "national_id", ""),
            "class_id": request.POST.get(prefix + "class", ""),
            "seat": request.POST.get(prefix + "seat", ""),
            "status": request.POST.get(prefix + "status", Student.Status.ACTIVE),
            "settled": request.POST.get(prefix + "settled", ""),
            "remaining": request.POST.get(prefix + "remaining", ""),
            "due": request.POST.get(prefix + "due", ""),
            "health": request.POST.get(prefix + "health") == "1",
            "health_details": request.POST.get(prefix + "health_details", ""),
            "final": request.POST.get(prefix + "final", ""),
            "reason": request.POST.get(prefix + "reason", ""),
        })
    return render(
        request,
        "students/add.html",
        {
            "active": "students",
            "title": "إضافة طالب",
            "errors": errors or {},
            "post": request.POST,
            "years": AcademicYear.objects.all(),
            "classes": SchoolClass.objects.filter(is_active=True),
            "bounds": bounds,
            "cards_state": cards_state,
            "genders": Student.Gender.choices,
            "statuses": Student.Status.choices,
            "can_override": request.user.role == User.Role.ADMIN,
            "plans": _active_plans(),
        },
    )


@login_required
def sibling_prices(request):
    """معاينة السعر. هذا المسار لا يقبل تعديل السعر."""
    blocked = _guard(request)
    if blocked:
        return JsonResponse({"ok": False, "error": "يلزم تسجيل الدخول."}, status=403)
    if request.method != "GET":
        return JsonResponse({"ok": False, "error": "تعديل السعر للمدير فقط."}, status=403)
    return JsonResponse(price_preview(request.GET.get("year", ""), request.GET.getlist("class_id")))


@login_required
def student_update(request, pk):
    blocked = _guard(request)
    if blocked:
        return blocked
    student = get_object_or_404(Student, pk=pk)
    form = StudentForm(request.POST or None, request.FILES or None, instance=student)
    if request.method == "POST" and form.is_valid():
        try:
            form.save()
        except IntegrityError:
            form.add_error(None, "هذا الاسم مع اسم الأم أو رقم الجلوس مسجّل مسبقًا.")
        else:
            if form.phone_warning:
                messages.warning(request, form.phone_warning)
            messages.success(request, f"تم تعديل {student.full_name}.")
            return redirect("students:list")
    return render(
        request,
        "students/form.html",
        {"active": "students", "form": form, "title": "تعديل طالب", "student": student,
         "cleared_label": _cleared_label(student, _owing(Student.objects.filter(pk=student.pk)))},
    )


@login_required
def student_detail(request, pk):
    blocked = _guard(request)
    if blocked:
        return blocked
    student = get_object_or_404(Student.objects.select_related("school_class", "family"), pk=pk)
    names = _year_names()
    from apps.finance.balances import student_balance
    from apps.finance.models import Payment

    balance = student_balance(student)
    payments = Payment.objects.none()
    if student.family_id:
        payments = Payment.objects.filter(family=student.family).select_related("receipt").order_by("-payment_date", "-id")
    year = current_academic_year()
    current = open_enrollment(student, year)
    enrolled_now = current is not None and current.status == Enrollment.Status.ACTIVE
    carryover = balance.prior_remaining
    if carryover <= 0 and not enrolled_now and balance.remaining > 0:
        carryover = balance.remaining
    class_fees = []
    for item in SchoolClass.objects.filter(is_active=True):
        amount = sum((row.amount for row in mandatory_items(year, item)), 0) if year else 0
        class_fees.append({"pk": item.pk, "name": item.name, "fee": amount})
    return render(
        request,
        "students/detail.html",
        {
            "active": "students",
            "student": student,
            "year_label": names.get(student.registration_year, student.registration_year),
            "cleared_label": _cleared_label(student, _owing(Student.objects.filter(pk=student.pk))),
            "can_edit": True,
            "can_archive": request.user.role == User.Role.ADMIN,
            "can_delete": request.user.role == User.Role.ADMIN and not _delete_block(student),
            "balance": balance,
            "payments": payments,
            "can_record_payment": request.user.has_role(User.Role.ADMIN, User.Role.FINANCE),
            "enrollments": student.enrollments.select_related("academic_year", "school_class", "section").order_by(
                "academic_year__start_year", "id"
            ),
            "can_issue_code": request.user.role == User.Role.ADMIN and student.family_id is not None,
            "can_leave": student.status == Student.Status.ACTIVE,
            "can_leave_letter": balance.remaining <= 0,
            "leave_today": school_today(),
            "can_reenroll": not enrolled_now and year is not None,
            "reenroll_year": year,
            "reenroll_years": AcademicYear.objects.all(),
            "class_fees": class_fees,
            "carryover": carryover,
        },
    )


@login_required
def student_reenroll(request, pk):
    blocked = _guard(request)
    if blocked:
        return blocked
    if request.method != "POST":
        return redirect("students:detail", pk=pk)
    student = get_object_or_404(Student, pk=pk)
    year = AcademicYear.objects.filter(pk=request.POST.get("year") or 0).first()
    school_class = SchoolClass.objects.filter(pk=request.POST.get("school_class") or 0, is_active=True).first()
    try:
        reenroll_student(request.user, student, year, school_class, request.POST.get("note") or "", request)
    except RolloverError as exc:
        messages.error(request, exc.message)
        return redirect("students:detail", pk=pk)
    messages.success(request, f"تم قيد {student.full_name} في {year.name}.")
    return redirect("students:detail", pk=pk)


@login_required
def student_leave(request, pk):
    blocked = _guard(request)
    if blocked:
        return blocked
    if request.method != "POST":
        return redirect("students:detail", pk=pk)
    student = get_object_or_404(Student, pk=pk)
    from .withdrawal import WithdrawalError, record_profile_leave

    try:
        case = record_profile_leave(
            request.user,
            student,
            request.POST.get("kind") or "",
            request.POST.get("effective_date") or "",
            request.POST.get("note") or "",
            request,
            request.POST.get("settlement_policy") or "",
        )
    except WithdrawalError as exc:
        messages.error(request, exc.message)
        return redirect("students:detail", pk=pk)
    student.refresh_from_db()
    messages.success(request, f"سُجّل {case.get_case_type_display()} لـ {student.full_name}.")
    return redirect("students:detail", pk=pk)


@login_required
def student_leave_letter(request, pk):
    blocked = _guard(request)
    if blocked:
        return blocked
    student = get_object_or_404(Student.objects.select_related("school_class", "family"), pk=pk)
    from apps.academics.profile import get_profile, school_today
    from apps.finance.balances import student_balance

    balance = student_balance(student)
    profile = get_profile()
    case = student.withdrawal_cases.order_by("-id").first()
    return render(
        request,
        "students/leave_letter.html",
        {
            "student": student,
            "balance": balance,
            "cleared": balance.remaining <= 0,
            "profile": profile,
            "today": school_today(),
            "case": case,
        },
    )


def _delete_block(student):
    """الحذف يُمنع إذا بقي قيد نشط أو فاتورة. الأرشفة هي الطريق والسجل المالي يبقى."""
    if student.enrollments.filter(status=Enrollment.Status.ACTIVE).exists():
        return "لهذا الطالب قيد نشط. الحذف ممنوع، والأرشفة تُبقي السجل."
    if student.invoices.exists():
        return "لهذا الطالب فاتورة. الحذف ممنوع، والسجل المالي يبقى. يمكن للمدير أرشفة الطالب."
    return ""


def _snapshot(student):
    return {
        "status": student.status,
        "given_name": student.given_name,
        "seat_number": student.seat_number,
        "number": student.number,
    }


@login_required
def student_archive(request, pk):
    blocked = _admin_only(request)
    if blocked:
        return blocked
    student = get_object_or_404(Student, pk=pk)
    if request.method == "POST":
        before = _snapshot(student)
        student.status = Student.Status.ARCHIVED
        student.save(update_fields=["status"])
        write_audit(
            request.user,
            "archive_student",
            "students",
            student.pk,
            old_value=before,
            new_value={"status": student.status},
            request=request,
        )
        messages.success(request, f"أُرشف {student.full_name}. يمكن للمدير استعادته.")
        return redirect("students:list")
    return render(
        request,
        "students/confirm_action.html",
        {
            "active": "students",
            "student": student,
            "title": "أرشفة طالب",
            "message": "سيختفي الطالب من القائمة الاعتيادية. السجل يبقى ويمكن استعادته.",
            "button": "تأكيد الأرشفة",
        },
    )


@login_required
def student_restore(request, pk):
    blocked = _admin_only(request)
    if blocked:
        return blocked
    student = get_object_or_404(Student, pk=pk)
    if request.method == "POST":
        before = _snapshot(student)
        student.status = Student.Status.ACTIVE
        student.save(update_fields=["status"])
        write_audit(
            request.user,
            "restore_student",
            "students",
            student.pk,
            old_value=before,
            new_value={"status": student.status},
            request=request,
        )
        messages.success(request, f"استُعيد {student.full_name}.")
        return redirect("students:list")
    return render(
        request,
        "students/confirm_action.html",
        {
            "active": "students",
            "student": student,
            "title": "استعادة طالب",
            "message": "سيعود الطالب إلى قائمة الطلاب النشطين.",
            "button": "تأكيد الاستعادة",
        },
    )


@login_required
def student_delete(request, pk):
    blocked = _admin_only(request)
    if blocked:
        return blocked
    student = get_object_or_404(Student, pk=pk)
    reason = _delete_block(student)
    if request.method == "POST":
        if reason:
            messages.error(request, reason)
            return redirect("students:detail", pk=pk)
        name = student.full_name
        before = _snapshot(student)
        try:
            student.delete()
        except ProtectedError:
            messages.error(request, "لا يُحذف الطالب لأن عليه سجلات مالية. أرشفه بدل الحذف.")
            return redirect("students:detail", pk=pk)
        write_audit(
            request.user,
            "delete_student",
            "students",
            pk,
            old_value=before,
            new_value={"deleted": True},
            request=request,
        )
        messages.success(request, f"تم حذف {name}.")
        return redirect("students:list")
    return render(
        request,
        "students/confirm_delete.html",
        {"active": "students", "student": student, "delete_block": reason},
    )


def _active_plans():
    from apps.finance.models import InstallmentPlan

    return InstallmentPlan.objects.filter(is_active=True)


def _export(request):
    """ملف إكسل من السجلات الظاهرة بعد البحث والتصفية. بلا جنس ولا رقم وطني ولا جنسية."""
    students, _filters = _filtered_students(request)
    names = _year_names()
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="students.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow([
        "رقم الجلوس", "اسم الطالب", "اسم الأب", "اسم الجد", "اللقب",
        "اسم الأم", "هاتف الأب", "هاتف الأم", "العنوان", "ملاحظة صحية",
        "السنة الدراسية", "الصف", "التخليص", "حالة الطالب",
    ])
    for student in students:
        writer.writerow([
            student.seat_number,
            student.given_name,
            student.father_name,
            student.grandfather_name,
            student.family_name,
            student.mother_name,
            student.father_phone,
            student.mother_phone,
            student.address,
            "نعم" if student.has_health_note else "لا",
            names.get(student.registration_year, student.registration_year),
            student.school_class.name if student.school_class_id else student.get_grade_display(),
            "مخلّص" if student.pk not in _filters["owing"] else "غير مخلّص",
            student.get_status_display(),
        ])
    return response


def student_photo(request, pk):
    """صورة الطالب من المجلد الخاص. الرابط العام /media/ لا يصل إليها."""
    student = get_object_or_404(Student, pk=pk)
    if not student.photo:
        raise Http404("لا توجد صورة.")
    try:
        handle = student.photo.open("rb")
    except FileNotFoundError as exc:
        raise Http404("الصورة غير موجودة.") from exc
    content_type = "image/jpeg"
    if student.photo.name.lower().endswith(".png"):
        content_type = "image/png"
    return FileResponse(handle, content_type=content_type)
