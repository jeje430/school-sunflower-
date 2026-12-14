"""المصروفات والصندوق والمرفقات الخاصة."""

from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from apps.academics.models import AcademicYear, AuditLog, SchoolSetting
from apps.academics.profile import school_today
from apps.accounts.models import GuardianProfile, User
from apps.finance.expenses import record_expense
from apps.finance.billing import CURRENT_YEAR_KEY
from apps.finance.models import DayClosing, Expense, ExpenseCategory, OpeningBalance, Payment
from apps.finance.payments import PaymentError, record_payment, set_cheque_status
from apps.finance.presentation import academic_year_receipts, screen_figures
from apps.finance.presentation import screen_figures
from apps.finance.treasury import (
    THRESHOLD_KEY,
    TreasuryError,
    record_adjustment,
    record_transfer,
    set_opening_balance,
    treasury_summary,
)
from apps.students.models import Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


def _png():
    buffer = BytesIO()
    Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
    return buffer.getvalue()


class TreasuryTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("box-admin", "box-admin@example.com", "pass", role=User.Role.ADMIN)
        self.finance = User.objects.create_user("box-fin", "box-fin@example.com", "pass", role=User.Role.FINANCE)
        self.registrar = User.objects.create_user("box-reg", "box-reg@example.com", "pass", role=User.Role.REGISTRAR)
        self.teacher = User.objects.create_user("box-teacher", "box-teacher@example.com", "pass", role=User.Role.TEACHER)
        self.guardian = User.objects.create_user(
            "box-guard", "box-guard@example.com", "pass", role=User.Role.GUARDIAN
        )
        _role("admin")
        self.year = AcademicYear.objects.create(name="2038-2039", start_year=2038)
        self.family = Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name="سالم",
            mother_name="فاطمة",
            father_phone="0913111111",
            address="طرابلس",
        )
        GuardianProfile.objects.create(
            user=self.guardian,
            family=self.family,
            relation=GuardianProfile.Relation.FATHER,
            full_name="أحمد سالم",
        )
        self.category = ExpenseCategory.objects.create(name="إيجار")
        self.today = school_today()
        self.period = (self.today - timedelta(days=40), self.today)

    def _summary(self):
        return treasury_summary(self.period)

    def _pay(self, amount, method="cash", **data):
        return record_payment(
            self.finance,
            self.family,
            self.year,
            Decimal(amount),
            method,
            self.today,
            data,
            None,
        )

    def _expense(self, amount, method="cash", **extra):
        payload = {
            "expense_date": self.today,
            "amount": amount,
            "category_id": self.category.pk,
            "payee": "المالك",
            "description": "إيجار الشهر",
            "method": method,
            "reference_number": extra.get("reference_number", ""),
        }
        payload.update(extra)
        return record_expense(self.finance, payload, None)

    def test_year_collected_excludes_cancelled_payments(self):
        SchoolSetting.objects.create(key=CURRENT_YEAR_KEY, value=str(self.year.pk))
        valid = self._pay("50.000")
        cancelled = self._pay("15.000")
        from apps.finance.payments import cancel_payment

        cancel_payment(self.admin, cancelled, "خطأ إدخال", None)

        figures = screen_figures(self.finance)
        self.assertEqual(figures["year_collected"], Decimal("50.000"))
        self.assertEqual(valid.status, Payment.Status.VALID)

    def test_academic_year_receipts_are_shared_and_exclude_uncollected_or_cancelled_payments(self):
        SchoolSetting.objects.update_or_create(key=CURRENT_YEAR_KEY, defaults={"value": str(self.year.pk)})
        self._pay("10.000", Payment.Method.CASH)
        self._pay(
            "20.000",
            Payment.Method.TRANSFER,
            reference_number="REF-201",
            sender_name="مصرف",
        )
        cleared = self._pay(
            "30.000",
            Payment.Method.CHEQUE,
            cheque_number="201",
            cheque_bank="مصرف",
            cheque_date=self.today,
        )
        pending = self._pay(
            "40.000",
            Payment.Method.CHEQUE,
            cheque_number="202",
            cheque_bank="مصرف",
            cheque_date=self.today,
        )
        bounced = self._pay(
            "50.000",
            Payment.Method.CHEQUE,
            cheque_number="203",
            cheque_bank="مصرف",
            cheque_date=self.today,
        )
        cancelled = self._pay("60.000")
        set_cheque_status(self.admin, cleared, Payment.ChequeStatus.CLEARED, None)
        set_cheque_status(self.admin, bounced, Payment.ChequeStatus.BOUNCED, None)
        from apps.finance.payments import cancel_payment

        cancel_payment(self.admin, cancelled, "دفعة اختبار ملغاة", None)
        other_year = AcademicYear.objects.create(
            name="2039-2040",
            start_year=2039,
        )
        SchoolSetting.objects.update_or_create(
            key=CURRENT_YEAR_KEY,
            defaults={"value": str(other_year.pk)},
        )
        self._pay("70.000")
        SchoolSetting.objects.update_or_create(
            key=CURRENT_YEAR_KEY,
            defaults={"value": str(self.year.pk)},
        )

        figures = academic_year_receipts(self.year)
        self.assertEqual(figures["cash"], Decimal("10.000"))
        self.assertEqual(figures["bank_transfer"], Decimal("20.000"))
        self.assertEqual(figures["cleared_cheques"], Decimal("30.000"))
        self.assertEqual(figures["income_total"], Decimal("60.000"))
        self.assertEqual(figures["pending_cheques"], Decimal("40.000"))

        self.client.force_login(self.admin)
        payment_page = self.client.get(reverse("finance:payments"), **HOST)
        expense_page = self.client.get(reverse("finance:expenses"), **HOST)
        self.assertEqual(payment_page.context["kpis"]["year_collected"], Decimal("60.000"))
        self.assertEqual(
            payment_page.context["kpis"]["pending_cheques"],
            expense_page.context["year_receipts"]["pending_cheques"],
        )
        self.assertEqual(
            payment_page.context["kpis"]["year_collected"],
            expense_page.context["year_receipts"]["income_total"],
        )
        self.assertContains(payment_page, "صكوك تحت إجراء")
        self.assertContains(expense_page, "صكوك تحت إجراء")

    def test_threshold_approval_and_banner(self):
        _role("admin")
        SchoolSetting.objects.create(key=THRESHOLD_KEY, value="20.000")
        below = self._expense("19.999")
        above = self._expense("20.000")
        self.assertEqual(below.status, Expense.Status.VALID)
        self.assertEqual(above.status, Expense.Status.PENDING)
        self.assertEqual(self._summary()["expense_total"], Decimal("19.999"))
        self.client.force_login(self.admin)
        approved = self.client.post(reverse("finance:expense_approve", args=[above.pk]), **HOST)
        self.assertEqual(approved.status_code, 302)
        above.refresh_from_db()
        self.assertEqual(above.status, Expense.Status.VALID)
        self.assertEqual(self._summary()["expense_total"], Decimal("39.999"))
        self.client.force_login(self.admin)
        screen = self.client.get(reverse("finance:expenses"), **HOST)
        self.assertNotContains(screen, "لم يتم تحديد حد الموافقة")
        _role("admin")
        SchoolSetting.objects.filter(key=THRESHOLD_KEY).delete()
        screen = self.client.get(reverse("finance:expenses"), **HOST)
        treasury = self.client.get(reverse("finance:treasury"), **HOST)
        home = self.client.get("/welcome/", **HOST)
        self.assertNotContains(screen, "لم يتم تحديد حد الموافقة")
        self.assertContains(treasury, "لم يتم تحديد حد الموافقة")
        self.assertNotContains(home, "لم يتم تحديد حد الموافقة")
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get(reverse("finance:expenses"), **HOST).status_code, 403)

    def test_cancel_keeps_the_row_out_of_the_total(self):
        expense = self._expense("12.000")
        self.client.force_login(self.finance)
        self.assertEqual(
            self.client.post(
                reverse("finance:expense_cancel", args=[expense.pk]),
                {"reason": "غلط"},
                **HOST,
            ).status_code,
            403,
        )
        self.client.force_login(self.admin)
        cancelled = self.client.post(
            reverse("finance:expense_cancel", args=[expense.pk]),
            {"reason": "تكرار"},
            **HOST,
        )
        self.assertEqual(cancelled.status_code, 302)
        expense.refresh_from_db()
        self.assertEqual(expense.status, Expense.Status.CANCELLED)
        self.assertEqual(self._summary()["expense_total"], Decimal("0.000"))
        page = self.client.get(reverse("finance:expenses"), **HOST)
        self.assertContains(page, "ملغى")
        with self.assertRaises(ValidationError):
            expense.delete()

    def test_balances_ignore_credit_cancelled_pending_and_bounced(self):
        self._pay("50.000")
        from apps.finance.balances import family_balance

        self.assertEqual(family_balance(self.family).credit, Decimal("50.000"))
        summary = self._summary()
        self.assertEqual(summary["income"]["cash"], Decimal("50.000"))
        self.assertEqual(summary["income_total"], Decimal("50.000"))
        self.assertEqual(summary["cash_balance"], Decimal("50.000"))
        payment = self._pay("15.000")
        from apps.finance.payments import cancel_payment

        cancel_payment(self.admin, payment, "خطأ", None)
        self.assertEqual(self._summary()["income"]["cash"], Decimal("50.000"))
        pending = self._pay(
            "30.000",
            "cheque",
            cheque_number="100",
            cheque_bank="مصرف",
            cheque_date=self.today,
        )
        bounced = self._pay(
            "8.000",
            "cheque",
            cheque_number="101",
            cheque_bank="مصرف",
            cheque_date=self.today,
        )
        self.assertEqual(self._summary()["bank_balance"], Decimal("0.000"))
        self.assertEqual(self._summary()["pending_cheques"], Decimal("38.000"))
        set_cheque_status(self.admin, pending, Payment.ChequeStatus.CLEARED, None)
        set_cheque_status(self.admin, bounced, Payment.ChequeStatus.BOUNCED, None)
        summary = self._summary()
        self.assertEqual(summary["income"]["cheque"], Decimal("30.000"))
        self.assertEqual(summary["bounced_cheques"], Decimal("8.000"))
        self.assertEqual(summary["bank_balance"], Decimal("30.000"))
        self.assertEqual(summary["pending_cheques"], Decimal("0.000"))
        pending.refresh_from_db()
        self.assertIsNotNone(pending.cleared_at)

    def test_transfer_opening_and_adjustment(self):
        set_opening_balance(self.admin, "cash", "10.000", self.today, None)
        self._pay("5.000")
        record_transfer(self.finance, self.today, "4.000", "cash_to_bank", "إيداع", None)
        original = OpeningBalance.objects.get(account="cash").amount
        record_adjustment(self.admin, "cash", "-2.000", self.today, "فرق جرد", None)
        summary = self._summary()
        self.assertEqual(original, Decimal("10.000"))
        self.assertEqual(OpeningBalance.objects.get(account="cash").amount, Decimal("10.000"))
        self.assertEqual(summary["cash_balance"], Decimal("9.000"))
        self.assertEqual(summary["bank_balance"], Decimal("4.000"))
        self.assertEqual(summary["income"]["cash"], Decimal("5.000"))
        with self.assertRaises(TreasuryError):
            set_opening_balance(self.admin, "cash", "99.000", self.today, None)
        self.assertTrue(AuditLog.objects.filter(action="treasury_adjustment").exists())
        self.client.force_login(self.admin)
        csv_file = self.client.get(
            reverse("finance:treasury_csv") + f"?span=year&on={self.today.year}",
            **HOST,
        )
        self.assertEqual(csv_file.content[:3], b"\xef\xbb\xbf")
        self.assertIn("فرق جرد".encode(), csv_file.content)
        pdf = self.client.get(
            reverse("finance:treasury_pdf") + f"?span=year&on={self.today.year}",
            **HOST,
        )
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertEqual(self.client.get(reverse("finance:expenses"), **HOST).status_code, 200)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get(reverse("finance:treasury"), **HOST).status_code, 403)
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(reverse("finance:expenses"), **HOST).status_code, 403)
        self.client.force_login(self.guardian)
        self.assertEqual(self.client.get(reverse("finance:treasury"), **HOST).status_code, 403)

    def test_closing_difference_and_reopen(self):
        self._pay("10.000")
        self.client.force_login(self.finance)
        missing_note = self.client.post(
            reverse("finance:treasury_close"),
            {"action": "close", "day": self.today.isoformat(), "counted": "8.000", "note": ""},
            **HOST,
        )
        self.assertEqual(missing_note.status_code, 400)
        closed = self.client.post(
            reverse("finance:treasury_close"),
            {"action": "close", "day": self.today.isoformat(), "counted": "8.000", "note": "نقص"},
            **HOST,
        )
        self.assertEqual(closed.status_code, 302)
        row = DayClosing.objects.get()
        self.assertEqual(row.expected_cash, Decimal("10.000"))
        self.assertEqual(row.difference, Decimal("-2.000"))
        with self.assertRaises(PaymentError):
            self._pay("1.000")
        with self.assertRaises(TreasuryError):
            self._expense("1.000")
        with self.assertRaises(TreasuryError):
            record_transfer(self.finance, self.today, "1.000", "cash_to_bank", "", None)
        self.client.force_login(self.admin)
        reopened = self.client.post(
            reverse("finance:treasury_reopen"),
            {"action": "reopen", "day": self.today.isoformat(), "reason": "مراجعة"},
            **HOST,
        )
        self.assertEqual(reopened.status_code, 302)
        self._pay("1.000")
        again = self.client.post(
            reverse("finance:treasury_close"),
            {"action": "close", "day": self.today.isoformat(), "counted": "11.000", "note": ""},
            **HOST,
        )
        self.assertEqual(again.status_code, 302)
        self.assertEqual(DayClosing.objects.count(), 2)
        row.refresh_from_db()
        self.assertEqual(row.counted_cash, Decimal("8.000"))

    def test_private_attachment_and_other_sensitive_files(self):
        saved = self._expense(
            "3.000",
            attachment=SimpleUploadedFile("note.png", _png(), content_type="image/png"),
        )
        self.assertTrue(saved.attachment)
        private = settings.PRIVATE_MEDIA_ROOT / "expenses" / saved.attachment
        self.assertTrue(private.is_file())
        self.assertFalse((settings.MEDIA_ROOT / "expenses" / saved.attachment).exists())
        self.client.force_login(self.admin)
        download = self.client.get(reverse("finance:expense_file", args=[saved.pk]), **HOST)
        self.assertEqual(download.status_code, 200)
        body = b"".join(download.streaming_content)
        self.assertTrue(body.startswith((b"\x89PNG", b"\xff\xd8\xff")))
        guessed = self.client.get(f"/media/expenses/{saved.attachment}", **HOST)
        self.assertEqual(guessed.status_code, 404)
        for user in (self.finance, self.guardian, self.registrar, self.teacher):
            self.client.force_login(user)
            self.assertEqual(
                self.client.get(reverse("finance:expense_file", args=[saved.pk]), **HOST).status_code,
                403,
            )
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("finance:expense_file", args=[999999]), **HOST).status_code, 404)
        with self.assertRaises(TreasuryError):
            self._expense(
                "1.000",
                attachment=SimpleUploadedFile("x.svg", b"<svg></svg>", content_type="image/svg+xml"),
            )
        school_class = Student.school_class.field.related_model.objects.get(legacy_code="nursery")
        student = Student.objects.create(
            given_name="يوسف",
            father_name="أحمد",
            grandfather_name="علي",
            family_name="سالم",
            mother_name="فاطمة",
            father_phone="0913111111",
            mother_phone="0923111111",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            gender=Student.Gender.MALE,
            birth_date=self.today.replace(year=2016),
            grade=school_class.legacy_code,
            registration_year=self.year.start_year,
            annual_fee=Decimal("0.000"),
            school_class=school_class,
            family=self.family,
            status=Student.Status.ACTIVE,
        )
        student.photo.save("child.png", ContentFile(_png()), save=True)
        self.assertFalse((settings.MEDIA_ROOT / student.photo.name).exists())
        self.client.force_login(self.registrar)
        photo = self.client.get(reverse("students:photo", args=[student.pk]), **HOST)
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(self.client.get("/media/" + student.photo.name, **HOST).status_code, 404)
        for user in (self.guardian, self.teacher, self.finance):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("students:photo", args=[student.pk]), **HOST).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("students:photo", args=[999999]), **HOST).status_code, 404)

    def test_expense_cheque_hits_the_bank_and_category_is_not_deleted(self):
        self._expense("7.500", method="cheque", reference_number="ص-1")
        summary = self._summary()
        self.assertEqual(summary["bank_balance"], Decimal("-7.500"))
        self.assertEqual(summary["cash_balance"], Decimal("0.000"))
        self.assertEqual(summary["expenses_by_category"][0]["name"], "إيجار")
        with self.assertRaises(ValidationError):
            self.category.delete()

    def test_unified_dashboard_cards_filter_and_exports(self):
        self._pay("100.000")
        self._expense("30.000")
        self.client.force_login(self.admin)
        page = self.client.get(reverse("finance:expenses"), **HOST)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "المصروفات وحساب المدرسة")
        self.assertContains(page, "إجمالي المقبوضات")
        self.assertContains(page, "إجمالي المصروفات")
        self.assertContains(page, "صكوك تحت إجراء")
        self.assertNotContains(page, "صافي الرصيد")
        self.assertContains(page, "100,000")
        self.assertContains(page, "30,000")
        self.assertNotContains(page, "لم يتم تحديد حد الموافقة")
        self.assertContains(page, self.today.strftime("%Y-%m"))
        filtered = self.client.get(
            reverse("finance:expenses") + f"?month={self.today.strftime('%Y-%m')}",
            **HOST,
        )
        self.assertContains(filtered, "30,000")
        empty = self.client.get(reverse("finance:expenses") + "?month=2019-01", **HOST)
        self.assertNotContains(empty, "30,000")
        _role("admin")
        current = AcademicYear.objects.create(
            name=f"{self.today.year}-{self.today.year + 1}",
            start_year=self.today.year,
        )
        by_year = self.client.get(reverse("finance:expenses") + f"?year={current.pk}", **HOST)
        self.assertContains(by_year, "30,000")
        csv_file = self.client.get(reverse("finance:expenses_csv"), **HOST)
        self.assertEqual(csv_file.content[:3], b"\xef\xbb\xbf")
        self.assertIn("إيجار".encode(), csv_file.content)
        pdf = self.client.get(reverse("finance:expenses_pdf"), **HOST)
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get(reverse("finance:expenses"), **HOST).status_code, 403)
        self.assertEqual(self.client.get(reverse("finance:expenses_csv"), **HOST).status_code, 403)
        self.assertEqual(self.client.get(reverse("finance:expenses_pdf"), **HOST).status_code, 403)
