"""تذكير الأرصدة: المبالغ من الرصيد الواحد، والصك المعلق خارج القائمة إلا بطلب."""

from datetime import timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.academics.models import AcademicYear, AuditLog, SchoolClass, SchoolSetting
from apps.accounts.models import User
from apps.finance.balances import family_balance
from apps.finance.models import Installment, InstallmentReminder, Invoice, ReminderLog
from apps.finance.payments import record_payment
from apps.academics.profile import get_profile
from apps.finance.reminders import current_template, message_for, official_reminder_message, send_scheduled_emails, whatsapp_url
from apps.students.models import Family, Student
from apps.students.phones import contact_choice, normalize_phone as phone_normalize

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class PhoneTests(TestCase):
    def test_numbers_gain_the_libyan_code_and_keep_invalid_digits(self):
        self.assertEqual(phone_normalize("0912345678"), ("218912345678", True))
        self.assertEqual(phone_normalize("0921234567"), ("218921234567", True))
        self.assertEqual(phone_normalize("00218912345678"), ("218912345678", True))
        self.assertEqual(phone_normalize("+218 91-234-5678"), ("218912345678", True))
        self.assertEqual(phone_normalize(""), ("", True))
        number, valid = phone_normalize("123")
        self.assertEqual(number, "123")
        self.assertFalse(valid)
        self.assertEqual(phone_normalize("0912"), ("218912", False))


class ReminderTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("rem-admin", "rem-admin@example.com", "pass", role=User.Role.ADMIN)
        self.general = User.objects.create_user(
            "rem-general", "rem-general@example.com", "pass", role=User.Role.GENERAL_STAFF
        )
        self.finance = User.objects.create_user("rem-fin", "rem-fin@example.com", "pass", role=User.Role.FINANCE)
        self.registrar = User.objects.create_user("rem-reg", "rem-reg@example.com", "pass", role=User.Role.REGISTRAR)
        self.teacher = User.objects.create_user("rem-teacher", "rem-teacher@example.com", "pass", role=User.Role.TEACHER)
        self.guardian = User.objects.create_user("rem-guard", "rem-guard@example.com", "pass", role=User.Role.GUARDIAN)
        _role("admin")
        self.year = AcademicYear.objects.create(name="2036-2037", start_year=2036)
        self.old_year = AcademicYear.objects.create(name="2034-2035", start_year=2034)
        SchoolSetting.objects.update_or_create(key="current_academic_year_id", defaults={"value": str(self.year.pk)})
        self.family = Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name="تذكير",
            mother_name="فاطمة",
            father_phone="0913000000",
            address="طرابلس",
        )
        self.nursery = SchoolClass.objects.get(legacy_code="nursery")
        self.grade1 = SchoolClass.objects.get(legacy_code="g1")

    def _student(self, name, seat, school_class=None):
        school_class = school_class or self.nursery
        return Student.objects.create(
            given_name=name,
            father_name="أحمد",
            grandfather_name="علي",
            family_name="تذكير",
            mother_name="فاطمة",
            father_phone="0913000000",
            mother_phone="0923000000",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            national_id="1199887766" if name == "يوسف" else "",
            gender=Student.Gender.MALE,
            birth_date=timezone.datetime(2016, 1, 2).date(),
            grade=school_class.legacy_code or "",
            registration_year=self.year.start_year,
            annual_fee=Decimal("0.000"),
            school_class=school_class,
            seat_number=seat,
            family=self.family,
            has_health_note=True,
            health_details="حساسية",
            status=Student.Status.ACTIVE,
        )

    def _installment(self, student, year, amount, due, sequence=1):
        invoice, _created = Invoice.objects.get_or_create(
            student=student,
            academic_year=year,
            defaults={"family": self.family},
        )
        return Installment.objects.create(
            invoice=invoice,
            sequence=sequence,
            due_date=due,
            amount=Decimal(amount),
        )

    def _pay(self, amount, method="cash", **data):
        return record_payment(
            self.finance,
            self.family,
            self.year,
            Decimal(amount),
            method,
            timezone.localdate(),
            data,
            None,
        )

    def test_partial_payment_and_credit_use_the_family_balance(self):
        student = self._student("يوسف", "R-1")
        self._installment(student, self.year, "100.000", timezone.localdate() - timedelta(days=10))
        self._pay("40.000")
        self.client.force_login(self.finance)
        page = self.client.get("/fees/reminders/", **HOST)
        self.assertContains(page, "60.000")
        self.assertEqual(family_balance(self.family).remaining, Decimal("60.000"))
        template = current_template()
        template.body = "{family_name} {remaining_balance} {students_list} {overdue_amount}"
        template.save(update_fields=["body"])
        text = message_for(self.family)
        self.assertIn("60.000", text)
        self.assertIn("يوسف", text)
        self.assertNotIn("1199887766", text)
        self.assertNotIn("حساسية", text)
        self.assertNotIn("حضانة", text)
        self._pay("120.000")
        self.assertEqual(family_balance(self.family).remaining, Decimal("0.000"))
        cleared = self.client.get("/fees/reminders/", **HOST)
        self.assertNotContains(cleared, "60.000")
        self._installment(student, self.year, "80.000", timezone.localdate() + timedelta(days=20), sequence=2)
        self.assertEqual(family_balance(self.family).remaining, Decimal("20.000"))
        again = self.client.get("/fees/reminders/", **HOST)
        self.assertContains(again, "20.000")
        self.assertIn("20.000", message_for(self.family))

    def test_zero_balance_is_absent_and_old_arrears_are_separate(self):
        student = self._student("مريم", "R-2")
        self._installment(student, self.old_year, "40.000", timezone.localdate() - timedelta(days=400))
        self._installment(student, self.year, "10.000", timezone.localdate() - timedelta(days=5), sequence=2)
        empty = Family.objects.create(
            father_name="سالم",
            grandfather_name="عمر",
            family_name="بلا رصيد",
            father_phone="0917777777",
            address="بنغازي",
        )
        self.client.force_login(self.finance)
        page = self.client.get("/fees/reminders/", **HOST)
        self.assertContains(page, "تذكير")
        self.assertNotContains(page, "بلا رصيد")
        self.assertContains(page, "40.000")
        self.assertContains(page, "50.000")
        self.assertEqual(family_balance(self.family).prior_remaining, Decimal("40.000"))
        self.assertEqual(empty.pk, empty.pk)

    def test_pending_cheque_is_flagged_and_left_out_until_requested(self):
        student = self._student("خالد", "R-3")
        self._installment(student, self.year, "80.000", timezone.localdate() - timedelta(days=3))
        self._pay(
            "80.000",
            method="cheque",
            cheque_number="55",
            cheque_bank="الجمهورية",
            cheque_date=timezone.localdate(),
        )
        self.assertEqual(family_balance(self.family).remaining, Decimal("0.000"))
        self.client.force_login(self.finance)
        hidden = self.client.get("/fees/reminders/", **HOST)
        self.assertNotContains(hidden, "صك قيد التحصيل")
        shown = self.client.get("/fees/reminders/?include_pending=1", **HOST)
        self.assertNotContains(shown, "صك قيد التحصيل")

    def test_template_edit_is_admin_only_and_other_roles_are_forbidden(self):
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/fees/reminders/template/", **HOST).status_code, 403)
        self.assertEqual(
            self.client.post("/fees/reminders/template/", {"action": "save", "body": "لا"}, **HOST).status_code,
            403,
        )
        for user in (self.registrar, self.teacher, self.guardian):
            self.client.force_login(user)
            self.assertEqual(self.client.get("/fees/reminders/", **HOST).status_code, 403)
            self.assertEqual(self.client.post("/fees/reminders/queue/", {"action": "filtered"}, **HOST).status_code, 403)
        self.client.force_login(self.admin)
        page = self.client.get("/fees/reminders/template/", **HOST)
        self.assertContains(page, "150.000")
        self.assertContains(page, "سالم")
        saved = self.client.post(
            "/fees/reminders/template/",
            {
                "action": "save",
                "body": "أهلًا {family_name} المتبقي {remaining_balance}",
                "country_code": "218",
                "quiet_days": "7",
                "days_before": "3",
                "days_after": "1",
            },
            **HOST,
        )
        self.assertEqual(saved.status_code, 302)
        audit = AuditLog.objects.get(action="reminder_template")
        self.assertIn("المبلغ المتبقي", audit.old_value["body"])
        self.assertEqual(audit.new_value["body"], "أهلًا {family_name} المتبقي {remaining_balance}")
        self.assertEqual(audit.actor_id, self.admin.pk)

    def test_general_staff_can_send_reminders_but_cannot_edit_the_template(self):
        self.client.force_login(self.general)
        self.assertEqual(self.client.get("/fees/reminders/", **HOST).status_code, 200)
        queued = self.client.post(
            "/fees/reminders/queue/",
            {"action": "filtered"},
            **HOST,
        )
        self.assertEqual(queued.status_code, 302)
        self.assertEqual(self.client.get("/fees/reminders/queue/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/fees/reminders/template/", **HOST).status_code, 403)
        self.assertEqual(
            self.client.post(
                "/fees/reminders/template/",
                {"action": "save", "body": "غير مسموح"},
                **HOST,
            ).status_code,
            403,
        )

    def test_queue_skips_a_bad_number_and_warns_about_a_recent_contact(self):
        student = self._student("ليلى", "R-4")
        self._installment(student, self.year, "15.000", timezone.localdate() - timedelta(days=40))
        self.family.whatsapp_number = ""
        self.family.father_phone = "5"
        self.family.mother_phone = ""
        self.family.save()
        self.client.force_login(self.finance)
        skipped = self.client.post(
            "/fees/reminders/queue/",
            {"action": "selected", "family": [str(self.family.pk)]},
            **HOST,
            follow=True,
        )
        self.assertContains(skipped, "عائلات بلا رقم صالح")
        self.assertContains(skipped, f"<li>{self.family.family_name}</li>", html=False)
        self.assertEqual(skipped.request["PATH_INFO"], "/fees/reminders/queue/")
        self.family.father_phone = "0913000000"
        self.family.save()
        ReminderLog.objects.create(
            family=self.family,
            channel=ReminderLog.Channel.WHATSAPP,
            message="سابق",
            remaining_amount=Decimal("15.000"),
            contacted_by=self.finance,
            status="sent",
        )
        queued = self.client.post(
            "/fees/reminders/queue/",
            {"action": "selected", "family": [str(self.family.pk)]},
            **HOST,
            follow=True,
        )
        self.assertContains(queued, "تم التواصل مع هذه العائلة خلال أيام الهدوء")
        listed = self.client.get("/fees/reminders/", **HOST)
        self.assertContains(listed, "31–60")
        self.assertContains(listed, "خلال أيام الهدوء")
        family_page = self.client.get(f"/fees/families/{self.family.pk}/", **HOST)
        self.assertContains(family_page, "إجمالي المطلوب")
        self.assertContains(family_page, "المتبقي طرف العائلة")
        self.assertNotContains(family_page, "أيام الهدوء")
        self.assertNotContains(family_page, "إرسال تذكير عبر واتساب")
        self.assertTrue(ReminderLog.objects.filter(family=self.family, message="سابق").exists())
        choice = contact_choice(self.family)
        self.assertEqual(choice["source"], "father")
        self.assertTrue(choice["valid"])

    def test_edit_form_stores_the_family_whatsapp_number(self):
        from apps.students.forms import StudentForm

        student = self._student("نورا", "R-5")
        data = {
            "given_name": student.given_name,
            "father_name": student.father_name,
            "grandfather_name": student.grandfather_name,
            "family_name": student.family_name,
            "mother_name": student.mother_name,
            "father_phone": student.father_phone,
            "mother_phone": student.mother_phone,
            "second_phone": "0923000000",
            "school_class": student.school_class_id,
            "registration_year": student.registration_year,
            "nationality": student.nationality,
            "national_id": "",
            "address": student.address,
            "gender": student.gender,
            "birth_date": "2016-01-02",
            "status": student.status,
            "whatsapp_number": "0912223333",
        }
        form = StudentForm(data, instance=student)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.family.refresh_from_db()
        self.assertEqual(self.family.whatsapp_number, "218912223333")
        self.assertIn("واتساب العائلة", form.contact_note)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_email_is_off_by_default_and_does_not_repeat_an_installment(self):
        student = self._student("هدى", "R-6")
        self.family.parent_email = "parent@example.com"
        self.family.save(update_fields=["parent_email"])
        self._installment(student, self.year, "25.000", timezone.localdate() + timedelta(days=3))
        self.assertEqual(send_scheduled_emails(), 0)
        self.assertEqual(len(mail.outbox), 0)
        _role("admin")
        SchoolSetting.objects.update_or_create(key="reminder_email_enabled", defaults={"value": "1"})
        SchoolSetting.objects.update_or_create(key="reminder_email_days_before", defaults={"value": "3"})
        self.assertEqual(send_scheduled_emails(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("1199887766", mail.outbox[0].body)
        self.assertNotIn("حساسية", mail.outbox[0].body)
        self.assertEqual(send_scheduled_emails(), 0)
        self.assertEqual(InstallmentReminder.objects.count(), 1)

    def test_export_csv_and_pdf(self):
        student = self._student("باسم", "R-7")
        self._installment(student, self.year, "12.000", timezone.localdate() - timedelta(days=2))
        self.client.force_login(self.admin)
        sheet = self.client.get("/fees/reminders/?export=csv", **HOST)
        self.assertTrue(sheet.content.startswith("\ufeff".encode("utf-8")))
        self.assertIn("تذكير", sheet.content.decode("utf-8-sig"))
        document = self.client.get("/fees/reminders/?export=pdf", **HOST)
        self.assertTrue(document.content.startswith(b"%PDF"))

    def test_whatsapp_url_encodes_arabic_and_the_open_is_audited(self):
        student = self._student("يوسف", "R-8")
        due = timezone.localdate() - timedelta(days=4)
        self._installment(student, self.year, "15.500", due)
        self.family.family_name = "أسرة & اختبار"
        self.family.whatsapp_number = "0925555555"
        self.family.save(update_fields=["family_name", "whatsapp_number"])
        text = official_reminder_message(self.family)
        self.assertIn(get_profile().name_ar, text)
        self.assertIn(student.full_name, text)
        self.assertIn("15.500", text)
        self.assertIn("إجمالي الرسوم", text)
        self.assertIn("المبلغ المتبقي", text)
        self.assertNotIn("القسط", text)
        self.assertIn("بالسداد", text)
        url = whatsapp_url(self.family)
        self.assertTrue(url.startswith("https://wa.me/218925555555?text="))
        self.assertEqual(url.count("?"), 1)
        self.assertIn("%D8", url)
        decoded = parse_qs(urlsplit(url).query)["text"][0]
        self.assertEqual(decoded, text)
        self.client.force_login(self.finance)
        page = self.client.get("/fees/reminders/", **HOST)
        self.assertContains(page, "إرسال تذكير عبر واتساب")
        self.assertContains(page, 'target="_blank"')
        opened = self.client.get(f"/fees/reminders/open/{self.family.pk}/", **HOST)
        self.assertEqual(opened.status_code, 302)
        self.assertTrue(opened.url.startswith("https://wa.me/218925555555?text="))
        self.assertTrue(AuditLog.objects.filter(action="whatsapp_reminder_opened", actor=self.finance).exists())
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(f"/fees/reminders/open/{self.family.pk}/", **HOST).status_code, 403)
