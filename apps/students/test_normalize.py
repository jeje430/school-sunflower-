"""توحيد الأسماء العربية، ومفتاح القاعدة، وتنبيه الهاتف، والرقم الوطني الاختياري."""

from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase, TestCase

from apps.academics.models import AcademicYear, ClassFee, SchoolClass
from apps.accounts.models import User
from apps.students.forms import StudentForm
from apps.students.models import Student
from apps.students.normalize import identity_key, normalize_arabic

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class NormalizeTests(SimpleTestCase):
    def test_spelling_variants_share_one_key(self):
        plain = identity_key("يوسف", "عبد الله", "مصطفى", "سالم", "فاطمة")
        varied = identity_key("يُـوسُف", "عبدالله", "مصطفي", "سـالم", "فاطمه")
        alef = identity_key("يوسف", "عبد الله", "آدم", "سالم", "فاطمة")
        alef_plain = identity_key("يوسف", "عبد الله", "ادم", "سالم", "فاطمة")
        self.assertEqual(plain, varied)
        self.assertEqual(alef, alef_plain)
        self.assertNotEqual(normalize_arabic("عبد الله"), normalize_arabic("عبدالرحمن"))
        self.assertEqual(normalize_arabic("إدريس"), normalize_arabic("ادريس"))
        self.assertEqual(normalize_arabic("على"), normalize_arabic("علي"))


class NormalizedDuplicateTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            "norm-admin", "norm-admin@example.com", "pass-admin", role=User.Role.ADMIN
        )
        _role("admin")
        self.year = AcademicYear.objects.create(name="2032-2033", start_year=2032)
        self.nursery = SchoolClass.objects.get(legacy_code="nursery")
        ClassFee.objects.create(
            academic_year=self.year, school_class=self.nursery, tuition_amount="500.000"
        )
        self.client.force_login(self.admin)

    def _body(self, **extra):
        data = {
            "academic_year": str(self.year.pk),
            "father_name": "عبد الله",
            "grandfather_name": "مصطفى",
            "family_name": "سالم",
            "mother_name": "فاطمة",
            "father_phone": "0912222222",
            "address": "طرابلس",
            "nationality": "ليبية",
            "child_0_given_name": "يوسف",
            "child_0_birth_date": "2018-02-02",
            "child_0_gender": "male",
            "child_0_national_id": "norm-1",
            "child_0_class": str(self.nursery.pk),
            "child_0_status": "active",
            "child_0_settled": "1",
        }
        data.update(extra)
        return data

    def test_variant_spelling_is_blocked_with_a_link(self):
        first = self.client.post("/students/new/", self._body(), **HOST)
        self.assertEqual(first.status_code, 302)
        again = self.client.post("/students/new/", self._body(
            father_name="عبدالله",
            grandfather_name="مصطفي",
            mother_name="فاطمه",
            child_0_given_name="يُوسُف",
            child_0_national_id="norm-2",
        ), **HOST)
        self.assertEqual(again.status_code, 200)
        self.assertContains(again, "مسجّل مسبقًا")
        self.assertContains(again, "افتح السجل")
        self.assertEqual(Student.objects.count(), 1)

    def test_database_rejects_a_normalized_duplicate(self):
        self.client.post("/students/new/", self._body(), **HOST)
        source = Student.objects.get(national_id="norm-1")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Student.objects.create(
                    given_name="يوسف",
                    father_name="عبدالله",
                    grandfather_name="مصطفي",
                    family_name="سالم",
                    mother_name="فاطمه",
                    father_phone="0999999999",
                    second_phone="0999999999",
                    grade=source.grade,
                    school_class=source.school_class,
                    registration_year=source.registration_year,
                    nationality=source.nationality,
                    national_id="norm-db",
                    address=source.address,
                    gender=source.gender,
                    birth_date=source.birth_date,
                    annual_fee=source.annual_fee,
                )

    def test_same_phone_and_first_name_warns_without_blocking(self):
        self.client.post("/students/new/", self._body(), **HOST)
        response = self.client.post("/students/new/", self._body(
            father_name="محمود",
            grandfather_name="علي",
            family_name="حسن",
            mother_name="عائشة",
            child_0_given_name="يُوسُف",
            child_0_national_id="norm-phone",
        ), **HOST, follow=True)
        self.assertEqual(Student.objects.filter(national_id="norm-phone").count(), 1)
        self.assertContains(response, "تنبيه")
        self.assertContains(response, "غير ممنوع")

    def test_form_uses_the_same_normalized_key_and_warns(self):
        self.client.post("/students/new/", self._body(), **HOST)
        existing = Student.objects.get(national_id="norm-1")
        form = StudentForm(data={
            "given_name": "يُوسُف",
            "father_name": "عبدالله",
            "grandfather_name": "مصطفي",
            "family_name": "سالم",
            "mother_name": "فاطمه",
            "father_phone": "0912222222",
            "second_phone": "0912222222",
            "school_class": self.nursery.pk,
            "registration_year": 2032,
            "nationality": "ليبية",
            "national_id": "",
            "address": "طرابلس",
            "gender": "male",
            "birth_date": "2019-01-01",
            "status": "active",
            "annual_fee": "500",
            "amount_paid": "0",
        })
        self.assertFalse(form.is_valid())
        self.assertIn("مسجّل مسبقًا", str(form.non_field_errors()))

        other = StudentForm(data={
            "given_name": "يُوسُف",
            "father_name": "صالح",
            "grandfather_name": "علي",
            "family_name": "حسن",
            "mother_name": "مريم",
            "father_phone": existing.father_phone,
            "second_phone": "0910000000",
            "school_class": self.nursery.pk,
            "registration_year": 2032,
            "nationality": "ليبية",
            "national_id": "",
            "address": "طرابلس",
            "gender": "male",
            "birth_date": "2019-01-01",
            "status": "active",
            "annual_fee": "500",
            "amount_paid": "0",
        })
        self.assertTrue(other.is_valid(), other.errors)
        self.assertIn("تنبيه", other.phone_warning)

    def test_blank_national_id_is_allowed_and_a_filled_one_stays_unique(self):
        first = self.client.post("/students/new/", self._body(child_0_national_id=""), **HOST)
        second = self.client.post("/students/new/", self._body(
            father_name="خالد",
            grandfather_name="علي",
            family_name="عمر",
            mother_name="سعاد",
            child_0_given_name="آدم",
            child_0_national_id="",
            father_phone="0913333333",
        ), **HOST)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(Student.objects.filter(national_id="").count(), 2)
        filled = self.client.post("/students/new/", self._body(
            father_name="سامي",
            grandfather_name="حسن",
            family_name="بلقاسم",
            mother_name="نورة",
            child_0_given_name="إدريس",
            child_0_national_id="shared-id",
            father_phone="0914444444",
        ), **HOST)
        self.assertEqual(filled.status_code, 302)
        duplicate = self.client.post("/students/new/", self._body(
            father_name="رمضان",
            grandfather_name="محمد",
            family_name="الفيتوري",
            mother_name="حليمة",
            child_0_given_name="أنس",
            child_0_national_id="shared-id",
            father_phone="0915555555",
        ), **HOST)
        self.assertEqual(duplicate.status_code, 200)
        self.assertContains(duplicate, "الرقم الوطني")
        self.assertEqual(Student.objects.filter(national_id="shared-id").count(), 1)
