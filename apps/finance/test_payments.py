"""الدفعات والإيصالات والرصيد الواحد."""

import threading
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from apps.academics.models import AcademicYear, AuditLog
from apps.accounts.models import User
from apps.finance.balances import family_balance, student_balance
from apps.finance.models import Installment, Invoice, Payment, PaymentAllocation, Receipt
from apps.finance.payments import next_receipt_sequence, record_payment, visible_payments
from apps.finance.words import amount_in_words
from apps.students.models import Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class PaymentTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("pay-admin", "pay-admin@example.com", "pass", role=User.Role.ADMIN)
        self.general = User.objects.create_user(
            "pay-general", "pay-general@example.com", "pass", role=User.Role.GENERAL_STAFF
        )
        self.finance = User.objects.create_user("pay-fin", "pay-fin@example.com", "pass", role=User.Role.FINANCE)
        self.registrar = User.objects.create_user("pay-reg", "pay-reg@example.com", "pass", role=User.Role.REGISTRAR)
        self.teacher = User.objects.create_user("pay-teacher", "pay-teacher@example.com", "pass", role=User.Role.TEACHER)
        self.guardian = User.objects.create_user("pay-guard", "pay-guard@example.com", "pass", role=User.Role.GUARDIAN)
        _role("admin")
        self.year = AcademicYear.objects.create(name="2036-2037", start_year=2036)
        self.old_year = AcademicYear.objects.create(name="2034-2035", start_year=2034)
        self.family = Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name="سالم",
            mother_name="فاطمة",
            father_phone="0913000000",
            address="طرابلس",
        )
        self.nursery_id = Student.objects.model.school_class.field.related_model.objects.get(legacy_code="nursery").pk

    def _student(self, name, seat, year=None):
        year = year or self.year
        school_class = Student.school_class.field.related_model.objects.get(pk=self.nursery_id)
        return Student.objects.create(
            given_name=name,
            father_name="أحمد",
            grandfather_name="علي",
            family_name="سالم",
            mother_name="فاطمة",
            father_phone="0913000000",
            mother_phone="0923000000",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            gender=Student.Gender.MALE,
            birth_date=date(2016, 1, 2),
            grade=school_class.legacy_code,
            registration_year=year.start_year,
            annual_fee=Decimal("0.000"),
            school_class=school_class,
            seat_number=seat,
            family=self.family,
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

    def _pay(self, amount, method="cash", user=None, payment_date=None, **data):
        user = user or self.finance
        payment_date = payment_date or timezone.localdate()
        return record_payment(
            user,
            self.family,
            self.year,
            Decimal(amount),
            method,
            payment_date,
            data,
            None,
        )

    def test_amount_in_words_includes_dirhams(self):
        self.assertEqual(amount_in_words(Decimal("0.000")), "صفر دينار")
        self.assertEqual(amount_in_words(Decimal("1.000")), "دينار واحد")
        self.assertEqual(amount_in_words(Decimal("2.000")), "ديناران")
        self.assertEqual(amount_in_words(Decimal("1.001")), "دينار واحد ودرهم واحد")
        self.assertEqual(amount_in_words(Decimal("1.500")), "دينار واحد وخمسمئة درهمًا")
        self.assertIn("درهم", amount_in_words(Decimal("1200.250")))
        self.assertIn("ألف", amount_in_words(Decimal("1200.250")))

    def test_oldest_installment_is_paid_first_and_partial_is_kept(self):
        student = self._student("يوسف", "P-1")
        older = self._installment(student, self.year, "30.000", timezone.localdate().replace(month=1, day=15))
        newer = self._installment(student, self.year, "70.000", timezone.localdate().replace(month=6, day=15), sequence=2)
        payment = self._pay("50.000")
        older_part = payment.allocations.get(installment=older)
        newer_part = payment.allocations.get(installment=newer)
        self.assertEqual(older_part.amount, Decimal("30.000"))
        self.assertEqual(newer_part.amount, Decimal("20.000"))
        balance = family_balance(self.family)
        self.assertEqual(balance.remaining, Decimal("50.000"))
        self.assertEqual(balance.credit, Decimal("0.000"))

    def test_general_staff_can_record_fees_but_cannot_cancel_them(self):
        student = self._student("يوسف", "P-general")
        self._installment(student, self.year, "100.000", timezone.localdate())
        payment = self._pay("40.000", user=self.general)
        self.assertEqual(payment.received_by_id, self.general.pk)
        self.assertEqual(visible_payments(self.general).get(pk=payment.pk), payment)
        self.client.force_login(self.general)
        receipt = self.client.get(f"/fees/payments/{payment.pk}/", **HOST)
        self.assertEqual(receipt.status_code, 200)
        denied = self.client.post(
            f"/fees/payments/{payment.pk}/cancel/",
            {"reason": "محاولة"},
            **HOST,
        )
        self.assertEqual(denied.status_code, 403)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.VALID)

    def test_overpayment_credit_is_applied_to_a_later_installment(self):
        student = self._student("يوسف", "P-2")
        self._installment(student, self.year, "100.000", timezone.localdate())
        self._pay("150.000")
        balance = family_balance(self.family)
        self.assertEqual(balance.remaining, Decimal("0.000"))
        self.assertEqual(balance.credit, Decimal("50.000"))
        self._installment(student, self.year, "30.000", timezone.localdate() + timedelta(days=30), sequence=2)
        later = family_balance(self.family)
        self.assertEqual(later.remaining, Decimal("0.000"))
        self.assertEqual(later.credit, Decimal("20.000"))

    def test_cancel_restores_the_balance_and_keeps_the_payment(self):
        student = self._student("يوسف", "P-3")
        self._installment(student, self.year, "100.000", timezone.localdate())
        payment = self._pay("40.000")
        self.assertEqual(family_balance(self.family).remaining, Decimal("60.000"))
        self.client.force_login(self.finance)
        forbidden = self.client.post(f"/fees/payments/{payment.pk}/cancel/", {"reason": "خطأ"}, **HOST)
        self.assertEqual(forbidden.status_code, 403)
        self.client.force_login(self.admin)
        missing = self.client.post(f"/fees/payments/{payment.pk}/cancel/", {"reason": ""}, **HOST)
        self.assertEqual(missing.status_code, 200)
        done = self.client.post(f"/fees/payments/{payment.pk}/cancel/", {"reason": "مبلغ خاطئ"}, **HOST)
        self.assertEqual(done.status_code, 302)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CANCELLED)
        self.assertEqual(payment.display_status, "ملغى")
        self.assertTrue(payment.allocations.filter(is_reversal=True).exists())
        self.assertEqual(family_balance(self.family).remaining, Decimal("100.000"))
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())
        row = AuditLog.objects.filter(action="cancel_payment", row_id=str(payment.pk)).first()
        self.assertEqual(row.actor_id, self.admin.pk)
        self.assertEqual(row.actor_role, User.Role.ADMIN)
        self.assertEqual(row.old_value["status"], "valid")
        self.assertEqual(row.new_value["status"], "cancelled")
        self.assertIsNotNone(row.created_at)

    def test_received_cheque_is_pending_until_it_clears_and_bounce_reverses_it(self):
        student = self._student("يوسف", "P-4")
        self._installment(student, self.year, "80.000", timezone.localdate() - timedelta(days=10))
        payment = self._pay(
            "80.000",
            method="cheque",
            user=self.admin,
            cheque_number="55",
            cheque_bank="الجمهورية",
            cheque_date=timezone.localdate(),
        )
        waiting = family_balance(self.family)
        self.assertEqual(waiting.remaining, Decimal("0.000"))
        self.assertEqual(waiting.pending_cheques, Decimal("80.000"))
        self.client.force_login(self.admin)
        page = self.client.get(f"/fees/payments/{payment.pk}/", **HOST)
        self.assertContains(page, "بانتظار التحصيل")
        pdf = self.client.get(f"/fees/payments/{payment.pk}/?pdf=1", **HOST)
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.client.force_login(self.finance)
        self.assertEqual(
            self.client.post(f"/fees/payments/{payment.pk}/cheque/", {"cheque_status": "cleared"}, **HOST).status_code,
            403,
        )
        self.client.force_login(self.admin)
        cleared = self.client.post(f"/fees/payments/{payment.pk}/cheque/", {"cheque_status": "cleared"}, **HOST)
        self.assertEqual(cleared.status_code, 302)
        self.assertEqual(family_balance(self.family).remaining, Decimal("0.000"))
        bounced = self.client.post(f"/fees/payments/{payment.pk}/cheque/", {"cheque_status": "bounced"}, **HOST)
        self.assertEqual(bounced.status_code, 302)
        payment.refresh_from_db()
        self.assertEqual(payment.cheque_status, Payment.ChequeStatus.BOUNCED)
        self.assertTrue(PaymentAllocation.objects.filter(payment=payment, is_reversal=True).exists())
        self.assertEqual(family_balance(self.family).remaining, Decimal("80.000"))
        alert = self.client.get("/fees/payments/", **HOST)
        self.assertContains(alert, "مرتجع")

    def test_payment_cannot_be_edited_or_deleted(self):
        student = self._student("يوسف", "P-5")
        self._installment(student, self.year, "10.000", timezone.localdate())
        payment = self._pay("10.000")
        payment.amount = Decimal("1.000")
        with self.assertRaises(ValidationError):
            payment.save()
        with self.assertRaises(ValidationError):
            payment.delete()
        with self.assertRaises(ValidationError):
            Payment.objects.filter(pk=payment.pk).update(amount=Decimal("1.000"))
        with self.assertRaises(ValidationError):
            Payment.objects.filter(pk=payment.pk).delete()
        payment.refresh_from_db()
        self.assertEqual(payment.amount, Decimal("10.000"))

    def test_full_payment_marks_the_current_year_cleared_and_keeps_old_arrears(self):
        student = self._student("يوسف", "P-6")
        self._installment(student, self.old_year, "25.000", timezone.localdate() - timedelta(days=400))
        self._installment(student, self.year, "10.000", timezone.localdate())
        self.client.force_login(self.admin)
        before = self.client.get("/students/?status=all", **HOST)
        self.assertContains(before, "غير مخلّص")
        self._pay("10.000", installment_id=Installment.objects.get(invoice__academic_year=self.year).pk)
        after = self.client.get("/students/?status=all", **HOST)
        self.assertContains(after, "يوسف")
        balance = student_balance(student)
        self.assertEqual(balance.for_year(self.year.pk).remaining, Decimal("0.000"))
        self.assertEqual(balance.remaining, Decimal("25.000"))
        self.assertEqual(balance.overdue_amount, Decimal("25.000"))
        self.assertEqual(len(balance.by_year), 2)

    def test_cashier_form_pays_the_oldest_installment(self):
        student = self._student("يوسف", "P-fifo")
        older = self._installment(student, self.year, "30.000", timezone.localdate().replace(month=1, day=15))
        newer = self._installment(
            student, self.year, "70.000", timezone.localdate().replace(month=6, day=15), sequence=2
        )
        self.client.force_login(self.finance)
        page = self.client.get(f"/fees/payments/new/?family={self.family.pk}", **HOST)
        self.assertContains(page, "حفظ الدفعة وطباعة الإيصال")
        self.assertNotContains(page, "تخصيص الدفعة")
        self.assertNotContains(page, "بند اختياري")
        posted = self.client.post(
            "/fees/payments/new/",
            {
                "action": "save",
                "family": str(self.family.pk),
                "amount": "30",
                "method": "cash",
                "payment_date": timezone.localdate().isoformat(),
                "student": str(student.pk),
                "installment": str(newer.pk),
            },
            **HOST,
        )
        self.assertEqual(posted.status_code, 302)
        self.assertEqual(Payment.objects.get().allocations.get().installment_id, older.pk)

    def test_future_date_is_rejected_and_old_date_needs_an_admin_reason(self):
        student = self._student("يوسف", "P-7")
        self._installment(student, self.year, "10.000", timezone.localdate())
        self.client.force_login(self.finance)
        future = self.client.post(
            "/fees/payments/new/",
            {
                "action": "save",
                "family": str(self.family.pk),
                "amount": "10",
                "payment_date": "2099-01-01",
                "method": "cash",
            },
            **HOST,
        )
        self.assertEqual(future.status_code, 200)
        self.assertContains(future, "المستقبل")
        self.assertEqual(Payment.objects.count(), 0)
        old = (timezone.localdate() - timedelta(days=backdate_past())).isoformat()
        denied = self.client.post(
            "/fees/payments/new/",
            {
                "action": "save",
                "family": str(self.family.pk),
                "amount": "10",
                "payment_date": old,
                "method": "cash",
            },
            **HOST,
        )
        self.assertContains(denied, "المدة المسموحة")
        self.client.force_login(self.admin)
        without = self.client.post(
            "/fees/payments/new/",
            {
                "action": "save",
                "family": str(self.family.pk),
                "amount": "10",
                "payment_date": old,
                "method": "cash",
            },
            **HOST,
        )
        self.assertContains(without, "سبب")
        accepted = self.client.post(
            "/fees/payments/new/",
            {
                "action": "save",
                "family": str(self.family.pk),
                "amount": "10",
                "payment_date": old,
                "method": "cash",
                "backdate_reason": "وصل الإيصال متأخرًا",
            },
            **HOST,
        )
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(Payment.objects.get().backdate_reason, "وصل الإيصال متأخرًا")

    def test_other_roles_cannot_record_payments(self):
        for user in (self.registrar, self.teacher, self.guardian):
            self.client.force_login(user)
            page = self.client.get("/fees/payments/new/", **HOST)
            self.assertEqual(page.status_code, 403)
            posted = self.client.post("/fees/payments/new/", {"action": "save", "amount": "1"}, **HOST)
            self.assertEqual(posted.status_code, 403)

    def test_receipt_numbers_increase_without_a_gap(self):
        student = self._student("يوسف", "P-8")
        self._installment(student, self.year, "20.000", timezone.localdate())
        first = self._pay("5.000")
        second = self._pay("5.000")
        numbers = list(Receipt.objects.order_by("sequence").values_list("sequence", "number"))
        self.assertEqual([item[0] for item in numbers], [1, 2])
        self.assertIn("2036", first.receipt.number)
        self.assertIn("2036", second.receipt.number)
        self.assertNotEqual(first.receipt.number, second.receipt.number)


def backdate_past():
    from apps.finance.balances import backdate_limit_days

    return backdate_limit_days() + 1


class ReceiptConcurrencyTests(TransactionTestCase):
    def _fixture_teardown(self):
        super()._fixture_teardown()
        import importlib

        from django.apps import apps

        _role("admin")
        seed = importlib.import_module("apps.academics.migrations.0004_seed_classes_rules_and_rls").seed
        seed_steps = importlib.import_module("apps.academics.migrations.0008_year_rollover").seed_steps
        copy_tuition = importlib.import_module("apps.finance.migrations.0003_fee_foundation").copy_tuition
        seed(apps, None)
        seed_steps(apps, None)
        copy_tuition(apps, None)
        importlib.import_module("apps.academics.migrations.0011_seed_mark_settings").seed(apps, None)
        importlib.import_module("apps.academics.migrations.0013_seed_report_sheet").seed(apps, None)

    def test_two_cashiers_do_not_receive_the_same_number(self):
        _role("admin")
        year = AcademicYear.objects.create(name="2038-2039", start_year=2038)
        numbers = []
        errors = []

        def worker():
            try:
                connection.close()
                numbers.append(next_receipt_sequence(year))
            except Exception as exc:
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertFalse(errors)
        self.assertEqual(sorted(numbers), [1, 2])
