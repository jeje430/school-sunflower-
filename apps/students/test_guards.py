"""قيود التكرار، سجل التدقيق، العملية الواحدة، ورفض تعديل السعر لغير المدير."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.db import IntegrityError, connection, transaction
from django.test import RequestFactory, TestCase

from apps.academics.models import AcademicYear, AuditLog, ClassFee, SchoolClass, SiblingDiscountRule, StudentFee
from apps.accounts.models import User
from apps.students.models import Family, Student
from apps.students.siblings import enroll

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class GuardTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            "guard-admin", "guard-admin@example.com", "pass-admin", role=User.Role.ADMIN
        )
        self.registrar = User.objects.create_user(
            "guard-registrar", "guard-registrar@example.com", "pass-reg", role=User.Role.REGISTRAR
        )
        self.finance = User.objects.create_user(
            "guard-finance", "guard-finance@example.com", "pass-fin", role=User.Role.FINANCE
        )
        _role("admin")
        self.year = AcademicYear.objects.create(name="2031-2032", start_year=2031)
        self.nursery = SchoolClass.objects.get(legacy_code="nursery")
        self.grade1 = SchoolClass.objects.get(legacy_code="g1")
        ClassFee.objects.create(academic_year=self.year, school_class=self.nursery, tuition_amount=Decimal("1200.000"))
        ClassFee.objects.create(academic_year=self.year, school_class=self.grade1, tuition_amount=Decimal("800.000"))

    def _body(self, **extra):
        data = {
            "siblings": "1",
            "count": "2",
            "academic_year": str(self.year.pk),
            "father_name": "أحمد",
            "grandfather_name": "علي",
            "family_name": "سالم",
            "mother_name": "فاطمة",
            "father_phone": "0911111111",
            "address": "طرابلس",
            "nationality": "ليبية",
            "child_0_given_name": "يوسف",
            "child_0_birth_date": "2018-01-02",
            "child_0_gender": "male",
            "child_0_national_id": "nid-yousef",
            "child_0_class": str(self.nursery.pk),
            "child_0_status": "active",
            "child_0_settled": "1",
            "child_1_given_name": "مريم",
            "child_1_birth_date": "2016-03-04",
            "child_1_gender": "female",
            "child_1_national_id": "nid-mariam",
            "child_1_class": str(self.grade1.pk),
            "child_1_seat": "A-1",
            "child_1_status": "active",
            "child_1_settled": "1",
        }
        data.update(extra)
        return data

    def test_server_and_database_block_duplicate_name_and_seat(self):
        self.client.force_login(self.admin)
        first = self.client.post("/students/new/", self._body(), **HOST)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(Student.objects.count(), 2)

        again = self.client.post("/students/new/", self._body(
            child_0_national_id="nid-yousef-2",
            child_1_national_id="nid-mariam-2",
            child_1_seat="A-9",
        ), **HOST)
        self.assertEqual(again.status_code, 200)
        self.assertContains(again, "مسجّل مسبقًا")
        self.assertContains(again, "افتح سجل الطالب")
        self.assertEqual(Student.objects.count(), 2)

        seat = self.client.post("/students/new/", self._body(
            father_name="محمود",
            mother_name="عائشة",
            child_0_given_name="خالد",
            child_0_national_id="nid-khaled",
            child_1_given_name="هدى",
            child_1_national_id="nid-huda",
            child_1_seat="A-1",
        ), **HOST)
        self.assertEqual(seat.status_code, 200)
        self.assertContains(seat, "رقم الجلوس")
        self.assertContains(seat, "افتح سجل الطالب")
        self.assertEqual(Student.objects.filter(seat_number="A-1").count(), 1)

        source = Student.objects.get(national_id="nid-mariam")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Student.objects.create(
                    given_name="آخر",
                    father_name=source.father_name,
                    grandfather_name=source.grandfather_name,
                    family_name=source.family_name,
                    mother_name="أم أخرى",
                    father_phone=source.father_phone,
                    second_phone=source.second_phone,
                    grade=source.grade,
                    school_class=source.school_class,
                    registration_year=source.registration_year,
                    nationality=source.nationality,
                    national_id="nid-seat-db",
                    address=source.address,
                    gender=source.gender,
                    birth_date=source.birth_date,
                    seat_number="A-1",
                    annual_fee=source.annual_fee,
                )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Student.objects.create(
                    given_name=source.given_name,
                    father_name=source.father_name,
                    grandfather_name=source.grandfather_name,
                    family_name=source.family_name,
                    mother_name=source.mother_name,
                    father_phone=source.father_phone,
                    second_phone=source.second_phone,
                    grade=source.grade,
                    school_class=source.school_class,
                    registration_year=source.registration_year,
                    nationality=source.nationality,
                    national_id="nid-name-db",
                    address=source.address,
                    gender=source.gender,
                    birth_date=source.birth_date,
                    seat_number="",
                    annual_fee=source.annual_fee,
                )

    def test_failed_second_student_rolls_the_family_back(self):
        request = RequestFactory().post("/students/new/", self._body())
        request.user = self.admin
        original = StudentFee.objects.create

        def fail_on_second(*args, **kwargs):
            fail_on_second.calls += 1
            if fail_on_second.calls == 2:
                raise RuntimeError("stop")
            return original(*args, **kwargs)

        fail_on_second.calls = 0
        with patch.object(StudentFee.objects, "create", fail_on_second):
            with self.assertRaises(RuntimeError):
                enroll(request)
        self.assertEqual(Student.objects.filter(national_id="nid-yousef").count(), 0)
        self.assertFalse(Family.objects.filter(mother_name="فاطمة", father_name="أحمد").exists())

    def test_registrar_gets_403_on_settings_and_price_override(self):
        self.client.force_login(self.registrar)
        settings_page = self.client.get("/reports/settings/", **HOST)
        self.assertEqual(settings_page.status_code, 403)
        posted = self.client.post(
            "/reports/settings/",
            {"action": "add_class", "name": "صف ممنوع", "sort_order": "50"},
            **HOST,
        )
        self.assertEqual(posted.status_code, 403)
        self.assertFalse(SchoolClass.objects.filter(name="صف ممنوع").exists())

        years_before = AcademicYear.objects.count()
        years = self.client.post(
            "/reports/years/",
            {"action": "add_year", "name": "2001-2002", "start_year": "2001"},
            **HOST,
        )
        self.assertEqual(years.status_code, 403)
        self.assertEqual(AcademicYear.objects.count(), years_before)

        preview = self.client.get(
            f"/students/sibling-prices/?year={self.year.pk}&class_id={self.nursery.pk}",
            **HOST,
        )
        self.assertEqual(preview.status_code, 200)
        override_post = self.client.post("/students/sibling-prices/", {"child_0_final": "1"}, **HOST)
        self.assertEqual(override_post.status_code, 403)

        saved = self.client.post(
            "/students/new/",
            self._body(siblings="", child_0_final="1.000", child_0_reason="محاولة مباشرة"),
            **HOST,
        )
        self.assertEqual(saved.status_code, 403)
        self.assertFalse(Student.objects.filter(national_id="nid-yousef").exists())
        self.assertFalse(StudentFee.objects.filter(is_manual_override=True).exists())

    def test_audit_log_records_price_rule_and_override(self):
        self.client.force_login(self.admin)
        price = self.client.post(
            "/reports/settings/",
            {
                "action": "save_prices",
                "year": str(self.year.pk),
                f"price_{self.nursery.pk}": "1500",
                f"price_{self.grade1.pk}": "800",
            },
            **HOST,
        )
        self.assertEqual(price.status_code, 302)
        rule = SiblingDiscountRule.objects.get(rule_type="lowest_class_price")
        edited = self.client.post(
            "/reports/settings/",
            {
                "action": "save_rules",
                f"active_{rule.pk}": "0",
                f"priority_{rule.pk}": str(rule.priority),
                f"min_{rule.pk}": str(rule.min_siblings),
            },
            **HOST,
        )
        self.assertEqual(edited.status_code, 302)
        _role("admin")
        ClassFee.objects.update_or_create(
            academic_year=self.year,
            school_class=self.nursery,
            defaults={"tuition_amount": Decimal("1200.000")},
        )
        ClassFee.objects.update_or_create(
            academic_year=self.year,
            school_class=self.grade1,
            defaults={"tuition_amount": Decimal("800.000")},
        )
        rule.is_active = True
        rule.save(update_fields=["is_active"])
        from apps.finance.models import FeeItem

        FeeItem.objects.filter(academic_year=self.year, due_date__isnull=True).update(
            due_date=date(self.year.start_year, 10, 1)
        )
        enrolled = self.client.post(
            "/students/new/",
            self._body(child_0_final="950", child_0_reason="تخفيض خاص"),
            **HOST,
        )
        self.assertEqual(enrolled.status_code, 302)

        price_row = AuditLog.objects.filter(action="set_class_fee", payload__after="1500").order_by("-id").first()
        rule_row = AuditLog.objects.filter(action="edit_rule").order_by("-id").first()
        override_row = AuditLog.objects.filter(action="fee_override").order_by("-id").first()
        self.assertIsNotNone(price_row)
        self.assertEqual(price_row.table_name, "class_fees")
        self.assertEqual(price_row.payload["after"], "1500")
        self.assertIsNotNone(rule_row)
        self.assertEqual(rule_row.table_name, "sibling_discount_rules")
        self.assertFalse(rule_row.payload["after"]["is_active"])
        self.assertIsNotNone(override_row)
        self.assertEqual(override_row.table_name, "student_fees")
        self.assertEqual(override_row.payload["final_amount"], "950")
        self.assertEqual(override_row.payload["reason"], "تخفيض خاص")
        for row in (price_row, rule_row, override_row):
            self.assertEqual(row.actor_id, self.admin.pk)
            self.assertEqual(row.actor_role, User.Role.ADMIN)
            self.assertIsNotNone(row.created_at)
            self.assertEqual(row.ip_address, "127.0.0.1")
            self.assertTrue(row.action)
            self.assertTrue(row.table_name)
            self.assertTrue(row.row_id)
        self.assertEqual(price_row.old_value, "1200.000")
        self.assertEqual(price_row.new_value, "1500")
        self.assertTrue(rule_row.old_value["is_active"])
        self.assertFalse(rule_row.new_value["is_active"])
        self.assertEqual(override_row.old_value["final_amount"], "800.000")
        self.assertEqual(override_row.new_value["final_amount"], "950")

    def test_identity_fields_are_limited_to_registration_roles(self):
        self.client.force_login(self.registrar)
        page = self.client.get("/students/new/", **HOST)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "الجنسية")
        self.assertContains(page, "الجنس")
        self.assertContains(page, "الرقم الوطني")
        exported = self.client.get("/students/?export=1", **HOST)
        self.assertNotContains(exported, "الرقم الوطني")
        self.assertNotContains(exported, "الجنسية")

        self.client.force_login(self.finance)
        blocked = self.client.get("/students/new/", **HOST)
        self.assertEqual(blocked.status_code, 403)
        self.assertNotContains(blocked, "الرقم الوطني", status_code=403)
        self.assertNotContains(blocked, "الجنسية", status_code=403)

    def test_enrollment_rolls_back_when_the_fee_has_no_due_date(self):
        from apps.finance.sync import mirror_class_fee

        mirror_class_fee(self.year, self.nursery, Decimal("1200.000"))
        mirror_class_fee(self.year, self.grade1, Decimal("800.000"))
        self.client.force_login(self.admin)
        response = self.client.post("/students/new/", self._body(), **HOST)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "حدّد خطة أقساط")
        self.assertEqual(Student.objects.count(), 0)
        self.assertEqual(Family.objects.count(), 0)
