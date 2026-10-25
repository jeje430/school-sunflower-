"""بيانات المدرسة: الشعار، الساعة حول منتصف الليل، والصلاحيات."""

from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from PIL import Image

from apps.academics.models import AcademicYear, AuditLog, SchoolClass, SchoolProfile
from apps.academics.profile import MAX_BYTES, format_when, school_today
from apps.accounts.models import User
from apps.finance.models import Installment, Invoice
from apps.finance.balances import family_balance
from apps.finance.payments import date_problem, format_receipt_number
from apps.finance.reminders import current_template
from apps.finance.models import ReminderTemplate
from apps.students.models import Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


def _png():
    buffer = BytesIO()
    Image.new("RGBA", (16, 16), (242, 194, 0, 255)).save(buffer, format="PNG")
    return buffer.getvalue()


def _jpeg():
    buffer = BytesIO()
    Image.new("RGB", (16, 16), (20, 80, 40)).save(buffer, format="JPEG")
    return buffer.getvalue()


class SchoolProfileTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            "profile-admin", "profile-admin@example.com", "pass", role=User.Role.ADMIN
        )
        self.finance = User.objects.create_user(
            "profile-finance", "profile-finance@example.com", "pass", role=User.Role.FINANCE
        )
        self.registrar = User.objects.create_user(
            "profile-registrar", "profile-registrar@example.com", "pass", role=User.Role.REGISTRAR
        )
        self.teacher = User.objects.create_user(
            "profile-teacher", "profile-teacher@example.com", "pass", role=User.Role.TEACHER
        )

    def test_login_and_screen_use_the_school_profile(self):
        page = self.client.get("/", **HOST)
        self.assertContains(page, "مدرسة دوار الشمس")
        self.assertContains(page, "SUNFLOWER SCHOOL")
        self.assertNotContains(page, "عباد الشمس")
        for user in (self.finance, self.registrar, self.teacher):
            self.client.force_login(user)
            self.assertEqual(self.client.get("/reports/profile/", **HOST).status_code, 403)
        self.client.force_login(self.admin)
        screen = self.client.get("/reports/profile/", **HOST)
        self.assertEqual(screen.status_code, 200)
        self.assertContains(screen, "بيانات المدرسة")
        self.assertContains(screen, "Africa/Tripoli")
        home = self.client.get("/welcome/", **HOST)
        self.assertContains(home, "بيانات المدرسة")
        self.client.force_login(self.finance)
        self.assertNotContains(self.client.get("/welcome/", **HOST), "بيانات المدرسة")

    def test_save_is_audited_and_uploads_are_reencoded(self):
        self.client.force_login(self.admin)
        saved = self.client.post(
            "/reports/profile/",
            {
                "name_ar": "مدرسة دوار الشمس",
                "name_en": "SUNFLOWER SCHOOL",
                "address": "طرابلس",
                "phones": "0911111111\n0922222222",
                "email": "school@example.com",
                "website": "sunflower.example",
                "receipt_footer": "شكرًا لكم",
                "timezone": "Africa/Tripoli",
                "date_format": "dmy",
                "digits": "western",
                "academic_year": "",
                "logo": SimpleUploadedFile("logo.png", _png(), content_type="image/png"),
                "stamp": SimpleUploadedFile("stamp.jpg", _jpeg(), content_type="image/jpeg"),
            },
            **HOST,
        )
        self.assertEqual(saved.status_code, 302)
        profile = SchoolProfile.objects.get()
        self.assertEqual(profile.address, "طرابلس")
        self.assertEqual(profile.website, "https://sunflower.example")
        self.assertTrue(profile.logo.endswith((".png", ".jpg")))
        self.assertNotEqual(profile.logo, "logo.png")
        stored = Path(settings.MEDIA_ROOT) / "school" / profile.logo
        self.assertTrue(stored.is_file())
        self.assertIn(Image.open(stored).format, {"PNG", "JPEG"})
        stamp = Path(settings.PRIVATE_MEDIA_ROOT) / "stamps" / profile.stamp
        self.assertTrue(stamp.is_file())
        self.assertFalse((Path(settings.MEDIA_ROOT) / "school" / profile.stamp).exists())
        self.assertEqual(self.client.get(f"/media/school/{profile.stamp}", **HOST).status_code, 404)
        audit = AuditLog.objects.filter(action="edit_school_profile").order_by("-id").first()
        self.assertEqual(audit.old_value["address"], "")
        self.assertEqual(audit.new_value["address"], "طرابلس")
        self.assertEqual(audit.new_value["logo"], profile.logo)
        self.assertNotIn("IHDR", str(audit.new_value))
        self.assertNotIn(_png()[:8], str(audit.new_value).encode("utf-8", "ignore"))

        rejected = self.client.post(
            "/reports/profile/",
            {
                "name_ar": "مدرسة دوار الشمس",
                "name_en": "SUNFLOWER SCHOOL",
                "timezone": "Africa/Tripoli",
                "date_format": "dmy",
                "digits": "western",
                "logo": SimpleUploadedFile("mark.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", content_type="image/svg+xml"),
            },
            **HOST,
        )
        self.assertContains(rejected, "SVG")
        bad = self.client.post(
            "/reports/profile/",
            {
                "name_ar": "مدرسة دوار الشمس",
                "name_en": "SUNFLOWER SCHOOL",
                "timezone": "Africa/Tripoli",
                "date_format": "dmy",
                "digits": "western",
                "logo": SimpleUploadedFile("logo.png", b"not-a-png", content_type="image/png"),
            },
            **HOST,
        )
        self.assertContains(bad, "لا يطابق")
        huge = self.client.post(
            "/reports/profile/",
            {
                "name_ar": "مدرسة دوار الشمس",
                "name_en": "SUNFLOWER SCHOOL",
                "timezone": "Africa/Tripoli",
                "date_format": "dmy",
                "digits": "western",
                "logo": SimpleUploadedFile("big.jpg", b"\xff\xd8\xff" + b"0" * (MAX_BYTES + 1), content_type="image/jpeg"),
            },
            **HOST,
        )
        self.assertContains(huge, "2")

    def test_saved_whatsapp_template_stays_and_the_default_uses_the_profile_name(self):
        ReminderTemplate.objects.create(body="نص محفوظ")
        self.assertEqual(current_template().body, "نص محفوظ")
        ReminderTemplate.objects.all().delete()
        self.assertTrue(current_template().body.endswith("مدرسة دوار الشمس"))

    def test_digits_and_midnight_overdue_follow_the_school_zone(self):
        _role("admin")
        profile = SchoolProfile.objects.first()
        if profile is None:
            profile = SchoolProfile.objects.create()
        profile.digits = SchoolProfile.Digits.ARABIC
        profile.date_format = SchoolProfile.DateFormat.MDY
        profile.save(update_fields=["digits", "date_format"])
        self.assertEqual(format_when(date(2026, 10, 25)), "١٠/٢٥/٢٠٢٦")
        profile.date_format = SchoolProfile.DateFormat.DMY
        profile.digits = SchoolProfile.Digits.WESTERN
        profile.timezone = "Africa/Tripoli"
        profile.save(update_fields=["date_format", "digits", "timezone"])
        self.assertEqual(format_when(date(2026, 10, 25)), "25/10/2026")

        instant = datetime(2025, 12, 31, 22, 30, tzinfo=dt_timezone.utc)
        year = AcademicYear.objects.create(name="حد منتصف الليل", start_year=2026)
        family = Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name="الحد",
            father_phone="0913000099",
            address="طرابلس",
        )
        school_class = SchoolClass.objects.get(legacy_code="nursery")
        student = Student.objects.create(
            given_name="ليلى",
            father_name="أحمد",
            grandfather_name="علي",
            family_name="الحد",
            mother_name="فاطمة",
            father_phone="0913000099",
            mother_phone="",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            gender=Student.Gender.FEMALE,
            birth_date=date(2018, 2, 3),
            grade=school_class.legacy_code,
            registration_year=2026,
            annual_fee=Decimal("0.000"),
            school_class=school_class,
            seat_number="P-12",
            family=family,
        )
        invoice = Invoice.objects.create(student=student, family=family, academic_year=year)
        Installment.objects.create(invoice=invoice, sequence=1, due_date=date(2025, 12, 31), amount=Decimal("10.000"))
        Installment.objects.create(invoice=invoice, sequence=2, due_date=date(2026, 1, 1), amount=Decimal("7.000"))
        with patch("apps.academics.profile.timezone.now", return_value=instant):
            self.assertEqual(school_today(), date(2026, 1, 1))
            self.assertEqual(instant.year, 2025)
            balance = family_balance(family)
            self.assertEqual(balance.overdue_amount, Decimal("10.000"))
            number = format_receipt_number(year, 1)
            self.assertIn("2026", number)
            self.assertNotIn("2025", number)
            self.assertEqual(date_problem(self.admin, date(2026, 1, 1), ""), "")
            self.assertIn("المستقبل", date_problem(self.admin, date(2026, 1, 2), ""))
            profile.timezone = "UTC"
            profile.save(update_fields=["timezone"])
            self.assertEqual(school_today(), date(2025, 12, 31))
            self.assertEqual(family_balance(family).overdue_amount, Decimal("0.000"))
