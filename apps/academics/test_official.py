"""ورقة التقييم الشهري الرسمية: المواد الثابتة، الحد، والطباعة."""

from datetime import date
from decimal import Decimal

import pypdfium2 as pdfium
from django.db import connection
from django.test import TestCase

from apps.academics.models import ClassSubject, GradingMonth, ReportSnapshot, SchoolClass, SchoolSetting
from apps.finance.billing import CURRENT_YEAR_KEY
from apps.students.models import AttendanceMark, Enrollment, Student
from apps.accounts.models import User

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class OfficialSheetTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("paper-admin", "paper-admin@example.com", "pass", role=User.Role.ADMIN)
        self.teacher = User.objects.create_user("paper-teacher", "paper-teacher@example.com", "pass", role=User.Role.TEACHER)
        self.finance = User.objects.create_user("paper-finance", "paper-finance@example.com", "pass", role=User.Role.FINANCE)
        _role("admin")
        from apps.academics.models import AcademicYear

        self.year = AcademicYear.objects.create(name="2026-2027", start_year=2026, start_date=date(2026, 9, 1), end_date=date(2027, 6, 30))
        SchoolSetting.objects.update_or_create(key=CURRENT_YEAR_KEY, defaults={"value": str(self.year.pk)})
        self.school_class = SchoolClass.objects.order_by("sort_order", "id").first()
        self.student = Student.objects.create(
            given_name="ورقة",
            father_name="أحمد",
            grandfather_name="علي",
            family_name="رسمية",
            mother_name="فاطمة",
            father_phone="0918000001",
            mother_phone="0928000001",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            gender=Student.Gender.FEMALE,
            birth_date=date(2019, 3, 1),
            grade=self.school_class.legacy_code or "nursery",
            registration_year=2026,
            annual_fee=Decimal("0.000"),
            school_class=self.school_class,
            status=Student.Status.ACTIVE,
        )
        enrollment = Enrollment.objects.get(student=self.student, academic_year=self.year)
        enrollment.started_on = self.year.start_date
        enrollment.save(update_fields=["started_on"])

    def test_paper_layout_grade_limit_and_pdf(self):
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/reports/monthly/", **HOST).status_code, 403)
        self.assertEqual(self.client.get("/grades/entry/", **HOST).status_code, 403)
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get("/reports/monthly/", **HOST).status_code, 403)
        self.client.force_login(self.admin)
        page = self.client.get(f"/reports/monthly/?school_class={self.school_class.pk}", **HOST)
        self.assertContains(page, "تقرير تقييم شهري")
        self.assertContains(page, "للسنة 2026 / 2027")
        self.assertContains(page, "تقرير المنهج الوزاري")
        self.assertContains(page, "التربية الإسلامية")
        self.assertContains(page, ">24<")
        self.assertContains(page, "English World")
        self.assertContains(page, "Jolly phonics")
        self.assertContains(page, "October")
        self.assertContains(page, "عدد أيام الغياب")
        self.assertContains(page, "المشاركة في الحصة")
        self.assertContains(page, "الإدارة المدرسية")
        self.assertContains(page, "منسقة الامتحانات")
        self.assertContains(page, "ولي الأمر")
        self.assertNotContains(page, "header_lines")
        AttendanceMark.objects.create(student=self.student, day=date(2026, 10, 5), status=AttendanceMark.Status.ABSENT)
        month = GradingMonth.objects.get(academic_year=self.year, name="أكتوبر")
        again = self.client.get(f"/reports/monthly/?school_class={self.school_class.pk}&month={month.pk}", **HOST)
        self.assertContains(again, "ورقة")
        self.assertContains(again, ">1<")
        self.assertContains(again, "طباعة الصحائف المجمعة PDF")
        self.assertContains(again, "اعتماد ونشر للبوابة")
        self.assertContains(again, "إشعار أولياء الأمور عبر واتساب")
        subject = ClassSubject.objects.get(
            academic_year=self.year, school_class=self.school_class, subject__name="الرياضيات"
        )
        from apps.academics.models import ClassSection, TeacherAssignment

        TeacherAssignment.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            section=ClassSection.objects.filter(year=self.year, school_class=self.school_class).first(),
            subject=subject.subject,
            program=subject.program,
            teacher=self.teacher,
        )
        self.client.force_login(self.teacher)
        denied = self.client.post(
            "/grades/entry/",
            {
                "action": "save",
                "school_class": self.school_class.pk,
                "month": month.pk,
                "subject": f"s-{subject.pk}",
                f"grade-{self.student.pk}": "21",
                f"note-{self.student.pk}": "",
            },
            **HOST,
        )
        self.assertContains(denied, "أكبر من الدرجة النهائية")
        saved = self.client.post(
            "/grades/entry/",
            {
                "action": "save",
                "school_class": self.school_class.pk,
                "month": month.pk,
                "subject": f"s-{subject.pk}",
                f"grade-{self.student.pk}": "18",
                f"note-{self.student.pk}": "جيد",
            },
            **HOST,
        )
        self.assertEqual(saved.status_code, 302)
        self.client.force_login(self.admin)
        shown = self.client.get(f"/reports/monthly/?school_class={self.school_class.pk}&month={month.pk}", **HOST)
        self.assertContains(shown, ">18<")
        pdf = self.client.get(
            f"/reports/monthly/?school_class={self.school_class.pk}&month={month.pk}&export=pdf",
            **HOST,
        )
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        document = pdfium.PdfDocument(pdf.content)
        text = document[0].get_textpage().get_text_bounded()
        document.close()
        self.assertIn("English World", text)
        self.assertIn("October", text)
        published = self.client.post(
            "/reports/monthly/",
            {"action": "publish", "school_class": self.school_class.pk, "month": month.pk},
            **HOST,
        )
        self.assertContains(published, "بوابة ولي الأمر")
        self.assertTrue(ReportSnapshot.objects.filter(student=self.student, month=month, is_current=True).exists())

    def test_grade_entry_year_switch_and_month_flexibility(self):
        from apps.academics.models import AcademicYear, GradingTerm

        old_year = AcademicYear.objects.create(
            name="2024-2025", start_year=2024, start_date=date(2024, 9, 1), end_date=date(2025, 6, 30)
        )
        term = GradingTerm.objects.create(academic_year=self.year, name="الثاني", position=1)
        GradingMonth.objects.create(
            academic_year=self.year,
            term=term,
            name="مارس",
            start_date=date(2027, 3, 1),
            end_date=date(2027, 3, 31),
        )
        self.client.force_login(self.admin)
        page = self.client.get(f"/grades/entry/?school_class={self.school_class.pk}", **HOST)
        self.assertContains(page, "السنة الدراسية")
        self.assertContains(page, "الشهر / الفترة")
        self.assertContains(page, "مارس")
        archived = self.client.get(f"/grades/entry/?year={old_year.pk}&school_class={self.school_class.pk}", **HOST)
        self.assertContains(archived, "سنة مؤرشفة")
        self.assertContains(archived, old_year.name)
        self.assertFalse(GradingMonth.objects.filter(academic_year=old_year).exists())

    def test_subjects_json_gives_admin_all_and_teacher_assigned_only(self):
        from apps.academics.models import ClassSection, TeacherAssignment

        self.client.force_login(self.admin)
        admin_names = [
            row["name"]
            for row in self.client.get(
                f"/grades/entry/subjects.json?school_class={self.school_class.pk}", **HOST
            ).json()["choices"]
        ]
        self.assertIn("التربية الإسلامية", admin_names)
        self.assertIn("الرياضيات", admin_names)
        self.assertIn("English World", admin_names)

        subject = ClassSubject.objects.get(
            academic_year=self.year, school_class=self.school_class, subject__name="الرياضيات"
        )
        TeacherAssignment.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            section=ClassSection.objects.filter(year=self.year, school_class=self.school_class).first(),
            subject=subject.subject,
            program=subject.program,
            teacher=self.teacher,
        )
        self.client.force_login(self.teacher)
        teacher_names = [
            row["name"]
            for row in self.client.get(
                f"/grades/entry/subjects.json?school_class={self.school_class.pk}", **HOST
            ).json()["choices"]
        ]
        self.assertIn("الرياضيات", teacher_names)
        self.assertNotIn("English World", teacher_names)
