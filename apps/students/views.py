"""قائمة الطلاب والإضافة والتعديل والحذف. الأرقام تُحسب من الجدول."""

import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from apps.accounts.views import _admin_or_login

from .forms import StudentForm
from .models import Student

PAGE_SIZES = (10, 25, 50)


def _guard(request):
    return _admin_or_login(request)


def _choice(value, allowed):
    value = (value or "").strip()
    return value if value in allowed else ""


def _filtered_students(request):
    """بحث بالاسم أو رقم الجلوس أو الهاتف، مع السنة والصف والحالة والتخليص."""
    students = Student.objects.all()
    grade = _choice(request.GET.get("grade"), Student.Grade.values)
    status = _choice(request.GET.get("status"), Student.Status.values)
    clearance = _choice(request.GET.get("clearance"), ("settled", "due"))
    year = request.GET.get("year", "").strip()
    query = request.GET.get("q", "").strip()
    if grade:
        students = students.filter(grade=grade)
    if status:
        students = students.filter(status=status)
    if year.isdigit():
        students = students.filter(registration_year=int(year))
    else:
        year = ""
    if clearance == "settled":
        students = students.filter(remaining_amount__lte=0)
    elif clearance == "due":
        students = students.filter(remaining_amount__gt=0)
    if query:
        students = students.filter(
            Q(given_name__icontains=query)
            | Q(father_name__icontains=query)
            | Q(grandfather_name__icontains=query)
            | Q(family_name__icontains=query)
            | Q(mother_name__icontains=query)
            | Q(seat_number__icontains=query)
            | Q(father_phone__icontains=query)
            | Q(mother_phone__icontains=query)
            | Q(second_phone__icontains=query)
            | Q(number__icontains=query)
        )
    filters = {
        "grade": grade,
        "status": status,
        "clearance": clearance,
        "year": year,
        "query": query,
    }
    return students, filters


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
    years = (
        Student.objects.order_by("-registration_year")
        .values_list("registration_year", flat=True)
        .distinct()
    )
    return render(
        request,
        "students/list.html",
        {
            "active": "students",
            "page": page,
            "per": per,
            "grades": Student.Grade.choices,
            "statuses": Student.Status.choices,
            "years": years,
            **filters,
        },
    )


@login_required
def student_create(request):
    blocked = _guard(request)
    if blocked:
        return blocked
    form = StudentForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        student = form.save()
        messages.success(request, f"تمت إضافة {student.full_name}.")
        return redirect("students:list")
    return render(
        request,
        "students/form.html",
        {"active": "students", "form": form, "title": "إضافة طالب"},
    )


@login_required
def student_update(request, pk):
    blocked = _guard(request)
    if blocked:
        return blocked
    student = get_object_or_404(Student, pk=pk)
    form = StudentForm(request.POST or None, request.FILES or None, instance=student)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"تم تعديل {student.full_name}.")
        return redirect("students:list")
    return render(
        request,
        "students/form.html",
        {"active": "students", "form": form, "title": "تعديل طالب", "student": student},
    )


@login_required
def student_delete(request, pk):
    blocked = _guard(request)
    if blocked:
        return blocked
    student = get_object_or_404(Student, pk=pk)
    if request.method == "POST":
        name = student.full_name
        student.delete()
        messages.success(request, f"تم حذف {name}.")
        return redirect("students:list")
    return render(
        request,
        "students/confirm_delete.html",
        {"active": "students", "student": student},
    )


def _export(request):
    """ملف إكسل من السجلات الظاهرة بعد البحث والتصفية، بلا صفوف مخترعة."""
    students, _ = _filtered_students(request)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="students.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow([
        "رقم الجلوس", "اسم الطالب", "اسم الأب", "اسم الجد", "اللقب",
        "اسم الأم", "هاتف الأب", "هاتف الأم", "العنوان", "الصف", "السنة", "الحالة",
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
            student.get_grade_display(),
            student.registration_year,
            student.get_status_display(),
        ])
    return response
