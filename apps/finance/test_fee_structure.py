"""هيكل الرسوم الموحّد: البنود الأربعة، جدول الإعداد، توزيع الدفعة المبنّد، والإيصال."""

from datetime import date
from decimal import Decimal

from django.db import connection
from django.test import RequestFactory, TestCase

from apps.academics.models import AcademicYear, AuditLog, SchoolClass
from apps.academics.profile import apply_digits, school_today
from apps.accounts.models import User
from apps.finance import fees
from apps.finance.balances import family_open_items
from apps.finance.billing import generate_invoices
from apps.finance.models import FeeItem, FeeType
from apps.finance.payments import record_payment
from apps.finance.receipts import receipt_payload
from apps.students.models import Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class FeeStructureTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("fee-admin", "fee-admin@example.com", "pass", role=User.Role.ADMIN)
        self.finance = User.objects.create_user("fee-fin", "fee-fin@example.com", "pass", role=User.Role.FINANCE)
        _role("admin")
        self.year = AcademicYear.objects.create(name="2040-2041", start_year=2040)
        self.grade1 = SchoolClass.objects.get(legacy_code="g1")
        self.family = Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name="سالم",
            mother_name="فاطمة",
            father_phone="0913000000",
            address="طرابلس",
        )

    def _request(self):
        request = RequestFactory().post("/fees/invoices/")
        request.user = self.admin
        request.META["REMOTE_ADDR"] = "127.0.0.1"
        return request

    def _student(self, name, seat):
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
            grade=self.grade1.legacy_code,
            registration_year=self.year.start_year,
            annual_fee=Decimal("0.000"),
            school_class=self.grade1,
            seat_number=seat,
            family=self.family,
            status=Student.Status.ACTIVE,
        )

    def _priced_student(self, name="يوسف", seat="F-1"):
        student = self._student(name, seat)
        fees.registration_item(self.year)
        fees.set_class_price(self.year, self.grade1, FeeType.Kind.TUITION, Decimal("1000.000"))
        fees.set_class_price(self.year, self.grade1, FeeType.Kind.BOOKS, Decimal("150.000"))
        fees.set_class_price(self.year, self.grade1, FeeType.Kind.UNIFORM, Decimal("80.000"))
        self.assertEqual(generate_invoices([student], self.year, None, "", self._request()), "")
        return student

    def test_registration_item_is_fixed_at_fifty_for_every_class(self):
        item = fees.registration_item(self.year)
        self.assertEqual(item.amount, Decimal("50.000"))
        self.assertEqual(item.fee_type.kind, FeeType.Kind.REGISTRATION)
        self.assertIsNone(item.school_class_id)
        self.assertEqual(fees.registration_item(self.year).pk, item.pk)

    def test_grid_screen_saves_all_classes_and_audits_each_item(self):
        self.client.force_login(self.admin)
        page = self.client.get("/fees/settings/", **HOST)
        self.assertContains(page, "هيكل الرسوم")
        self.assertContains(page, "رسوم تجديد القيد")
        posted = self.client.post(
            "/fees/settings/",
            {
                "action": "save",
                f"tuition_{self.grade1.pk}": "1200.000",
                f"books_{self.grade1.pk}": "150.000",
                f"uniform_{self.grade1.pk}": "80.500",
            },
            **HOST,
        )
        self.assertRedirects(posted, "/fees/settings/", fetch_redirect_response=False)
        row = fees.grid_rows(self.year, [self.grade1])[0]
        self.assertEqual(row["tuition"].amount, Decimal("1200.000"))
        self.assertEqual(row["books"].amount, Decimal("150.000"))
        self.assertEqual(row["uniform"].amount, Decimal("80.500"))
        self.assertEqual(row["total"], Decimal("1480.500"))
        self.assertEqual(AuditLog.objects.filter(action="save_fee_item").count(), 3)

    def test_grid_screen_is_for_the_admin_only(self):
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/fees/settings/", **HOST).status_code, 403)

    def test_registration_invoice_line_is_fifty_and_tuition_carries_the_discount(self):
        self._priced_student()
        types = {
            line.fee_type.kind: line
            for line in FeeItem.objects.filter(academic_year=self.year).select_related("fee_type")
            if line.school_class_id == self.grade1.pk
        }
        registration = FeeItem.objects.get(
            academic_year=self.year, fee_type__kind=FeeType.Kind.REGISTRATION, school_class__isnull=True
        )
        self.assertEqual(registration.amount, Decimal("50.000"))
        tuition_type = types[FeeType.Kind.TUITION].fee_type
        self.assertTrue(tuition_type.applies_sibling_discount)
        self.assertFalse(types[FeeType.Kind.BOOKS].fee_type.applies_sibling_discount)
        self.assertFalse(types[FeeType.Kind.UNIFORM].fee_type.applies_sibling_discount)

    def test_payment_is_allocated_registration_then_uniform_then_books_then_tuition(self):
        self._priced_student()
        payment = record_payment(
            self.finance, self.family, self.year, Decimal("130.000"), "cash", school_today(), {}, self._request()
        )
        paid = {
            fees.installment_kind(row.installment): row.amount
            for row in payment.allocations.filter(is_reversal=False)
        }
        self.assertEqual(paid[FeeType.Kind.REGISTRATION], Decimal("50.000"))
        self.assertEqual(paid[FeeType.Kind.UNIFORM], Decimal("80.000"))
        self.assertNotIn(FeeType.Kind.BOOKS, paid)
        self.assertNotIn(FeeType.Kind.TUITION, paid)
        _balance, items = family_open_items(self.family)
        self.assertEqual([row["kind"] for row in items], [FeeType.Kind.BOOKS, FeeType.Kind.TUITION])
        self.assertEqual(items[0]["amount"], Decimal("150.000"))

    def test_cashier_can_select_the_specific_item_to_pay(self):
        student = self._priced_student()
        tuition = FeeItem.objects.get(
            academic_year=self.year, fee_type__kind=FeeType.Kind.TUITION, school_class=self.grade1
        )
        installment = student.invoices.get(academic_year=self.year).installments.get(line__fee_item=tuition)
        payment = record_payment(
            self.finance,
            self.family,
            self.year,
            Decimal("100.000"),
            "cash",
            school_today(),
            {"installment_ids": [str(installment.pk)]},
            self._request(),
        )
        allocated = payment.allocations.filter(is_reversal=False).get()
        self.assertEqual(allocated.installment_id, installment.pk)
        self.assertEqual(fees.installment_kind(allocated.installment), FeeType.Kind.TUITION)

    def test_receipt_states_the_itemized_coverage_and_remaining_balances(self):
        self._priced_student()
        self._priced_student("مريم", "F-2")
        payment = record_payment(
            self.finance, self.family, self.year, Decimal("130.000"), "cash", school_today(), {}, self._request()
        )
        payload = receipt_payload(payment.receipt)
        labels = [row["label"] for row in payload["lines"]]
        self.assertIn("تجديد القيد", labels)
        self.assertIn("زي مدرسي", labels)
        self.assertEqual(len(payload["remaining"]), 2)
        self.assertEqual(payload["family_remaining"], apply_digits(f"{Decimal('2430.000'):.3f}"))
        self.client.force_login(self.finance)
        pdf = self.client.get(f"/fees/payments/{payment.pk}/?pdf=1", **HOST)
        self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_cashier_screen_lists_the_unpaid_items(self):
        self._priced_student()
        self.client.force_login(self.finance)
        page = self.client.get(f"/fees/payments/new/?family={self.family.pk}", **HOST)
        self.assertContains(page, "البنود غير المسددة")
        self.assertContains(page, '"items"')
