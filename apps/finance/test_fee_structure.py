"""هيكل الرسوم الموحّد: البنود الأربعة، جدول الإعداد، توزيع الدفعة المبنّد، والإيصال."""

from datetime import date
from decimal import Decimal

from django.db import connection
from django.test import RequestFactory, TestCase
from django.urls import reverse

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
        fees.set_registration_general_amount(self.year, Decimal("50.000"))
        fees.set_class_price(self.year, self.grade1, FeeType.Kind.TUITION, Decimal("1000.000"))
        fees.set_class_price(self.year, self.grade1, FeeType.Kind.BOOKS, Decimal("150.000"))
        fees.set_class_price(self.year, self.grade1, FeeType.Kind.UNIFORM, Decimal("80.000"))
        self.assertEqual(generate_invoices([student], self.year, None, "", self._request()), "")
        return student

    def test_registration_fee_general_and_class_override_are_independent(self):
        other_class = SchoolClass.objects.get(legacy_code="g2")
        fees.set_registration_general_amount(self.year, Decimal("50.000"))
        fees.set_registration_override(self.year, self.grade1, Decimal("25.000"))

        rows = {row["school_class"].pk: row for row in fees.grid_rows(self.year, [self.grade1, other_class])}
        self.assertEqual(rows[self.grade1.pk]["registration"], Decimal("25.000"))
        self.assertEqual(rows[self.grade1.pk]["total"], Decimal("25.000"))
        self.assertEqual(rows[other_class.pk]["registration"], Decimal("50.000"))
        self.assertEqual(rows[other_class.pk]["total"], Decimal("50.000"))

        fees.set_registration_general_amount(self.year, Decimal("75.000"))
        rows = {row["school_class"].pk: row for row in fees.grid_rows(self.year, [self.grade1, other_class])}
        self.assertEqual(rows[self.grade1.pk]["registration"], Decimal("25.000"))
        self.assertEqual(rows[other_class.pk]["registration"], Decimal("75.000"))

    def test_new_invoice_uses_effective_registration_rate_without_mutating_existing_invoice(self):
        fees.set_registration_general_amount(self.year, Decimal("50.000"))
        fees.set_registration_override(self.year, self.grade1, Decimal("25.000"))
        student = self._priced_student()
        invoice = student.invoices.get(academic_year=self.year)
        registration_line = invoice.lines.get(fee_item__fee_type__kind=FeeType.Kind.REGISTRATION)
        self.assertEqual(registration_line.final_amount, Decimal("25.000"))

        fees.set_registration_general_amount(self.year, Decimal("80.000"))
        fees.set_registration_override(self.year, self.grade1, Decimal("30.000"))
        registration_line.refresh_from_db()
        self.assertEqual(registration_line.final_amount, Decimal("25.000"))

    def test_grid_screen_saves_registration_general_and_class_override(self):
        self.client.force_login(self.admin)
        page = self.client.get("/fees/settings/", **HOST)
        self.assertContains(page, "هيكل الرسوم وأسعار الصفوف")
        self.assertContains(page, "أسعار ورسوم الصفوف")
        self.assertNotContains(page, "إعدادات وهيكل الرسوم")
        self.assertNotContains(page, 'aria-label="العمل اليومي"')
        self.assertNotContains(page, "/fees/payments/")
        self.assertNotContains(page, "/fees/optional/")
        self.assertContains(page, 'class="" href="/fees/dues/">الرسوم</a>')
        self.assertContains(page, 'class="is-active" href="/fees/management/">الإدارة المالية')
        self.assertContains(page, "بنود أساسية في الفواتير الجديدة")
        self.assertContains(page, "اسم الرسم الأساسي")
        response = self.client.post(
            "/fees/settings/",
            {
                "action": "save",
                "registration_general": "60.000",
                f"registration_override_{self.grade1.pk}": "35.000",
                f"tuition_{self.grade1.pk}": "",
                f"books_{self.grade1.pk}": "",
                f"uniform_{self.grade1.pk}": "",
            },
            **HOST,
        )
        self.assertRedirects(response, "/fees/settings/", fetch_redirect_response=False)
        self.assertEqual(fees.registration_general_amount(self.year), Decimal("60.000"))
        self.assertEqual(
            fees.registration_override(self.year, self.grade1).amount,
            Decimal("35.000"),
        )

        updated = self.client.post(
            "/fees/settings/",
            {
                "action": "save",
                "registration_general": "70.000",
                f"registration_override_{self.grade1.pk}": "",
                f"tuition_{self.grade1.pk}": "",
                f"books_{self.grade1.pk}": "",
                f"uniform_{self.grade1.pk}": "",
            },
            **HOST,
        )
        self.assertRedirects(updated, "/fees/settings/", fetch_redirect_response=False)
        self.assertEqual(fees.registration_general_amount(self.year), Decimal("70.000"))
        self.assertIsNone(fees.registration_override(self.year, self.grade1))

    def test_financial_management_hub_links_to_expenses_and_fee_setup_for_admin_only(self):
        self.client.force_login(self.admin)
        page = self.client.get("/fees/management/", **HOST)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "الإدارة المالية")
        self.assertContains(page, reverse("finance:expenses"))
        self.assertContains(page, reverse("finance:fee_settings"))
        self.assertContains(page, "هيكل الرسوم")

        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/fees/management/", **HOST).status_code, 403)

    def test_merged_fee_screen_saves_class_price(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("finance:fee_settings"),
            {
                "action": "price_save",
                "name": "رسوم النشاط",
                "school_class": str(self.grade1.pk),
                "amount": "35.000",
            },
            **HOST,
        )
        self.assertRedirects(response, reverse("finance:fee_settings"), fetch_redirect_response=False)
        item = FeeItem.objects.get(name="رسوم النشاط", academic_year=self.year)
        self.assertEqual(item.school_class, self.grade1)
        self.assertEqual(item.amount, Decimal("35.000"))

    def test_optional_fee_page_uses_additional_fees_heading(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("finance:optional"), **HOST)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "رسوم إضافية وأنشطة")
        self.assertNotContains(page, "إضافة بند اختياري")

    def test_grid_screen_saves_all_classes_and_audits_each_item(self):
        self.client.force_login(self.admin)
        page = self.client.get("/fees/settings/", **HOST)
        self.assertContains(page, "هيكل الرسوم")
        self.assertContains(page, "المبلغ العام لتجديد القيد")
        posted = self.client.post(
            "/fees/settings/",
            {
                "action": "save",
                "registration_general": "50.000",
                f"registration_override_{self.grade1.pk}": "",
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
            academic_year=self.year, fee_type__kind=FeeType.Kind.REGISTRATION, school_class=self.grade1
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
