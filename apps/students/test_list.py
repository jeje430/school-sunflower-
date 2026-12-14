"""قائمة الطلاب: بحث مطبّع، أرشفة ناعمة، ومنع الحذف على الخادم."""

from datetime import date
from decimal import Decimal

from django.db import connection
from django.test import TestCase

from apps.academics.models import AcademicYear, AuditLog, SchoolClass
from apps.accounts.models import User
from apps.finance.fees import canonical_type
from apps.finance.models import FeeType
from apps.students.forms import StudentForm
from apps.students.models import Enrollment, Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class StudentListTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("list-admin", "list-admin@example.com", "pass", role=User.Role.ADMIN)
        self.registrar = User.objects.create_user(
            "list-registrar", "list-registrar@example.com", "pass", role=User.Role.REGISTRAR
        )
        self.general = User.objects.create_user(
            "list-general", "list-general@example.com", "pass", role=User.Role.GENERAL_STAFF
        )
        self.finance = User.objects.create_user("list-finance", "list-finance@example.com", "pass", role=User.Role.FINANCE)
        _role("admin")
        canonical_type(FeeType.Kind.REGISTRATION)
        self.year = AcademicYear.objects.create(name="2034-2035", start_year=2034)
        self.school_class = SchoolClass.objects.get(legacy_code="g1")
        self.student = self._student(given_name="عبدالله", seat_number="ج-١", national_id="nid-list-1")

    def _student(self, **extra):
        data = {
            "given_name": "سالم",
            "father_name": "محمد",
            "grandfather_name": "علي",
            "family_name": "حسن",
            "mother_name": "عائشة",
            "father_phone": "0912000001",
            "mother_phone": "0922000001",
            "second_phone": "",
            "address": "طرابلس",
            "nationality": "ليبية",
            "gender": Student.Gender.MALE,
            "birth_date": date(2015, 4, 1),
            "grade": "g1",
            "registration_year": self.year.start_year,
            "annual_fee": Decimal("0.000"),
            "school_class": self.school_class,
            "status": Student.Status.ACTIVE,
            "has_health_note": True,
        }
        data.update(extra)
        return Student.objects.create(**data)

    def test_search_uses_arabic_normalization_for_name_and_phone(self):
        self.client.force_login(self.admin)
        spaced = self.client.get("/students/?q=" + "عبد الله", **HOST)
        self.assertContains(spaced, "عبدالله")
        phone = self.client.get("/students/?q=0922000001", **HOST)
        self.assertContains(phone, "عبدالله")
        self.assertNotContains(self.client.get("/students/?q=لا-أحد", **HOST), "عبدالله")

    def test_archived_students_are_hidden_until_restored(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/students/", **HOST), "عبدالله")
        archived = self.client.post(f"/students/{self.student.pk}/archive/", **HOST)
        self.assertEqual(archived.status_code, 302)
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.Status.ARCHIVED)
        hidden = self.client.get("/students/", **HOST)
        self.assertContains(hidden, "لا يوجد طلاب مطابقون")
        self.assertNotContains(hidden, "ج-١")
        self.assertContains(self.client.get("/students/?status=all", **HOST), "عبدالله")
        restored = self.client.post(f"/students/{self.student.pk}/restore/", **HOST)
        self.assertEqual(restored.status_code, 302)
        self.assertContains(self.client.get("/students/", **HOST), "عبدالله")
        actions = set(AuditLog.objects.filter(row_id=str(self.student.pk)).values_list("action", flat=True))
        self.assertIn("archive_student", actions)
        self.assertIn("restore_student", actions)
        row = AuditLog.objects.get(action="archive_student", row_id=str(self.student.pk))
        self.assertEqual(row.actor_id, self.admin.pk)
        self.assertEqual(row.actor_role, User.Role.ADMIN)
        self.assertEqual(row.old_value["status"], "active")
        self.assertEqual(row.new_value["status"], "archived")

    def test_registrar_gets_403_on_archive_and_delete(self):
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get(f"/students/{self.student.pk}/", **HOST).status_code, 200)
        self.assertEqual(self.client.get(f"/students/{self.student.pk}/edit/", **HOST).status_code, 200)
        self.assertEqual(self.client.post(f"/students/{self.student.pk}/archive/", **HOST).status_code, 403)
        self.assertEqual(self.client.post(f"/students/{self.student.pk}/delete/", **HOST).status_code, 403)
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.Status.ACTIVE)
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/students/", **HOST).status_code, 403)

    def test_general_staff_can_register_and_update_students_but_not_archive(self):
        self.client.force_login(self.general)
        self.assertEqual(self.client.get("/students/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/students/new/", **HOST).status_code, 200)
        self.assertEqual(self.client.get(f"/students/{self.student.pk}/edit/", **HOST).status_code, 200)
        self.assertEqual(
            self.client.post(f"/students/{self.student.pk}/archive/", **HOST).status_code,
            403,
        )
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.Status.ACTIVE)

    def test_export_follows_filters_and_hides_identity_fields(self):
        self._student(
            given_name="خالد",
            seat_number="ج-٢",
            national_id="nid-hidden",
            father_phone="0912000002",
            status=Student.Status.ARCHIVED,
        )
        self.client.force_login(self.registrar)
        exported = self.client.get("/students/?export=1", **HOST)
        self.assertEqual(exported.status_code, 200)
        body = exported.content.decode()
        self.assertIn("عبدالله", body)
        self.assertNotIn("خالد", body)
        self.assertNotIn("nid-hidden", body)
        self.assertNotIn("nid-list-1", body)
        self.assertNotIn("الجنسية", body)
        self.assertNotIn("الرقم الوطني", body)
        self.assertIn("ملاحظة صحية", body)

    def test_blank_national_id_is_not_required_on_the_edit_form(self):
        self.assertFalse(StudentForm.base_fields["national_id"].required)
        self.student.national_id = ""
        self.student.save(update_fields=["national_id"])
        self.client.force_login(self.registrar)
        page = self.client.get(f"/students/{self.student.pk}/edit/", **HOST)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "الرقم الوطني")

    def test_list_keeps_pay_and_view_and_detail_holds_the_rest(self):
        family = Family.objects.create(
            father_name="محمد",
            grandfather_name="علي",
            family_name="حسن",
            mother_name="عائشة",
            father_phone="0912000001",
            address="طرابلس",
        )
        self.student.family = family
        self.student.save(update_fields=["family"])
        self.client.force_login(self.admin)
        page = self.client.get("/students/", **HOST)
        self.assertContains(page, "دفع مبلغ")
        self.assertContains(page, ">عرض</a>")
        self.assertNotContains(page, "عرض التفاصيل")
        self.assertNotContains(page, "تسجيل دفعة")
        self.assertNotContains(page, f"/students/{self.student.pk}/edit/")
        self.assertNotContains(page, f"/students/{self.student.pk}/archive/")
        self.assertNotContains(page, f"/students/{self.student.pk}/delete/")
        detail = self.client.get(f"/students/{self.student.pk}/", **HOST)
        self.assertContains(detail, "تعديل البيانات")
        self.assertContains(detail, "أرشفة الطالب")
        self.assertContains(detail, "المطلوب")
        self.assertContains(detail, "مدفوع")
        self.assertContains(detail, "رجوع")
        self.assertNotContains(detail, "بند اختياري")
        self.assertNotContains(detail, f"/students/{self.student.pk}/delete/")
        self.client.force_login(self.registrar)
        roster = self.client.get("/students/", **HOST)
        self.assertContains(roster, ">عرض</a>")
        self.assertNotContains(roster, "دفع مبلغ")
        registrar = self.client.get(f"/students/{self.student.pk}/", **HOST)
        self.assertContains(registrar, "تعديل البيانات")
        self.assertContains(registrar, "رجوع")
        self.assertNotContains(registrar, f"/students/{self.student.pk}/archive/")
        self.assertNotContains(registrar, f"/students/{self.student.pk}/delete/")

    def test_reenroll_activates_an_archived_student_and_keeps_the_record(self):
        self.client.force_login(self.admin)
        hidden = self.client.get(f"/students/{self.student.pk}/", **HOST)
        self.assertNotContains(hidden, "إعادة قيد")
        archived = self.client.post(f"/students/{self.student.pk}/archive/", **HOST)
        self.assertEqual(archived.status_code, 302)
        _role("admin")
        self.student.refresh_from_db()
        previous = self.student.enrollments.get()
        shown = self.client.get(f"/students/{self.student.pk}/", **HOST)
        self.assertContains(shown, "إعادة قيد في سنة جديدة")
        self.assertContains(shown, "تأكيد القيد وتفعيل الطالب")
        saved = self.client.post(
            f"/students/{self.student.pk}/re-enroll/",
            {"year": str(self.year.pk), "school_class": str(self.school_class.pk), "note": "عاد للمدرسة"},
            **HOST,
        )
        self.assertRedirects(saved, f"/students/{self.student.pk}/", fetch_redirect_response=False)
        _role("admin")
        self.student.refresh_from_db()
        previous.refresh_from_db()
        self.assertEqual(self.student.status, Student.Status.ACTIVE)
        self.assertEqual(previous.academic_year_id, self.year.pk)
        self.assertEqual(previous.status, Enrollment.Status.ACTIVE)
        self.assertEqual(previous.school_class_id, self.school_class.pk)
        row = AuditLog.objects.get(action="student_reenrolled", row_id=str(self.student.pk))
        self.assertEqual(row.actor_id, self.admin.pk)
        self.assertEqual(row.old_value["status"], Student.Status.ARCHIVED)
        self.assertEqual(row.new_value["note"], "عاد للمدرسة")
        again = self.client.post(
            f"/students/{self.student.pk}/re-enroll/",
            {"year": str(self.year.pk), "school_class": str(self.school_class.pk)},
            **HOST,
            follow=True,
        )
        self.assertContains(again, "مقيد في هذه السنة")

    def test_profile_leave_transfers_the_student_and_drops_the_sidebar_link(self):
        self.client.force_login(self.admin)
        page = self.client.get(f"/students/{self.student.pk}/", **HOST)
        self.assertContains(page, "تسجيل انسحاب / نقل")
        self.assertNotContains(page, "/withdrawals/")
        self.client.force_login(self.registrar)
        visible = self.client.get(f"/students/{self.student.pk}/", **HOST)
        self.assertContains(visible, "تسجيل انسحاب / نقل")
        saved = self.client.post(
            f"/students/{self.student.pk}/leave/",
            {
                "kind": "transfer",
                "effective_date": date.today().isoformat(),
                "note": "انتقل إلى مدرسة أخرى",
            },
            follow=True,
            **HOST,
        )
        self.assertContains(saved, "سُجّل")
        _role("admin")
        self.student.refresh_from_db()
        self.assertEqual(self.student.status, Student.Status.TRANSFERRED)
        enrollment = self.student.enrollments.get()
        self.assertEqual(enrollment.status, Enrollment.Status.TRANSFERRED)
        row = AuditLog.objects.get(action="record_student_leave", row_id=str(self.student.pk))
        self.assertEqual(row.new_value["note"], "انتقل إلى مدرسة أخرى")
        roster = self.client.get(f"/attendance/?school_class={self.school_class.pk}", **HOST)
        self.assertContains(roster, "لا طلاب نشطون")

    def test_empty_school_has_an_arabic_empty_state(self):
        Student.objects.all().delete()
        self.client.force_login(self.admin)
        page = self.client.get("/students/", **HOST)
        self.assertContains(page, "لا يوجد طلاب في المدرسة بعد")

    def test_admin_delete_is_audited(self):
        self.client.force_login(self.admin)
        pk = self.student.pk
        self.assertTrue(self.student.enrollments.filter(status=Enrollment.Status.ACTIVE).exists())
        blocked = self.client.post(f"/students/{pk}/delete/", **HOST)
        self.assertEqual(blocked.status_code, 302)
        self.assertTrue(Student.objects.filter(pk=pk).exists())
        _role("admin")
        Enrollment.objects.filter(student_id=pk).delete()
        deleted = self.client.post(f"/students/{pk}/delete/", **HOST)
        self.assertEqual(deleted.status_code, 302)
        self.assertFalse(Student.objects.filter(pk=pk).exists())
        row = AuditLog.objects.get(action="delete_student", row_id=str(pk))
        self.assertEqual(row.actor_role, User.Role.ADMIN)
        self.assertTrue(row.new_value["deleted"])
