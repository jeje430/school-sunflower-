"""هاب درجات وصحائف الشهرية وصفوف المعلم. لا بناء هياكل يدوي هنا."""

from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, render

from apps.academics.grading import teacher_can_see_section, visible_students
from apps.academics.models import ClassSection, GradingMonth, TeacherAssignment
from apps.accounts.models import User
from apps.students.models import Student


def home(request):
    """هاب موحد بتبويبين: رصد درجات المواد، واعتماد وطباعة الصحائف."""
    return render(request, "grading/hub.html", {"active": "grading"})


def my_classes(request):
    if not request.user.has_role(User.Role.ADMIN, User.Role.TEACHER):
        return HttpResponseForbidden("هذه الصفحة للمعلم.")
    rows = TeacherAssignment.objects.filter(status=TeacherAssignment.Status.ACTIVE)
    if not request.user.has_role(User.Role.ADMIN):
        rows = rows.filter(teacher=request.user)
    rows = rows.select_related(
        "section",
        "section__school_class",
        "subject",
        "program",
        "academic_year",
    ).order_by("academic_year_id", "section_id")
    year_ids = {row.academic_year_id for row in rows}
    months = GradingMonth.objects.filter(status=GradingMonth.Status.OPEN, academic_year_id__in=year_ids)
    return render(request, "grading/my_classes.html", {"active": "classes", "rows": rows, "open_months": months})


def my_section(request, pk):
    if not request.user.has_role(User.Role.ADMIN, User.Role.TEACHER):
        return HttpResponseForbidden("هذه الصفحة للمعلم.")
    section = get_object_or_404(ClassSection, pk=pk)
    is_admin = request.user.has_role(User.Role.ADMIN)
    if not is_admin and not teacher_can_see_section(request.user, section):
        raise Http404()
    if is_admin:
        students = Student.objects.filter(status=Student.Status.ACTIVE, section=section).order_by(
            "given_name",
            "id",
        )
    else:
        students = visible_students(request.user, section)
    return render(request, "grading/my_section.html", {"active": "classes", "section": section, "students": students})


def my_student(request, pk):
    if not request.user.has_role(User.Role.ADMIN, User.Role.TEACHER):
        return HttpResponseForbidden("هذه الصفحة للمعلم.")
    student = get_object_or_404(Student, pk=pk, status=Student.Status.ACTIVE)
    is_admin = request.user.has_role(User.Role.ADMIN)
    if student.section_id is None or (
        not is_admin and not teacher_can_see_section(request.user, student.section)
    ):
        raise Http404()
    return render(
        request,
        "grading/my_student.html",
        {"active": "classes", "student": student, "section": student.section},
    )
