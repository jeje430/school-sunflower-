"""أساس الرسوم: لقطة الفاتورة، البنود، الأقساط، والصلاحيات."""

from datetime import date
from decimal import Decimal

from django.db import connection
from django.test import RequestFactory, TestCase
from django.urls import reverse

from apps.academics.models import AcademicYear, AuditLog, ClassFee, SchoolClass, StudentFee
from apps.accounts.models import User
from apps.finance.billing import (
    DUE_ERROR,
    add_optional,
    apply_recalculation,
    default_plan,
    generate_invoices,
    invoice_status,
    money_summary,
    visible_invoices,
)
from apps.finance.models import FeeItem, FeeType, Installment, InstallmentPlan, InstallmentPlanItem, Invoice, InvoiceLine
from apps.students.models import Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class BillingTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("bill-admin", "bill-admin@example.com", "pass", role=User.Role.ADMIN)
        self.registrar = User.objects.create_user(
            "bill-registrar", "bill-registrar@example.com", "pass", role=User.Role.REGISTRAR
        )
        self.general = User.objects.create_user(
            "bill-general", "bill-general@example.com", "pass", role=User.Role.GENERAL_STAFF
        )
        self.finance = User.objects.create_user("bill-finance", "bill-finance@example.com", "pass", role=User.Role.FINANCE)
        _role("admin")
        self.year = AcademicYear.objects.create(name="2036-2037", start_year=2036)
        self.nursery = SchoolClass.objects.get(legacy_code="nursery")
        self.grade1 = SchoolClass.objects.get(legacy_code="g1")
        self.tuition = FeeType.objects.get(legacy_tuition=True)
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

    def _student(self, name, school_class, seat):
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
            grade=school_class.legacy_code or "g1",
            registration_year=self.year.start_year,
            annual_fee=Decimal("0.000"),
            school_class=school_class,
            seat_number=seat,
            family=self.family,
            status=Student.Status.ACTIVE,
        )

    def _item(self, fee_type, amount, school_class=None, name="بند", due=date(2036, 10, 1), optional=False):
        fee_type.is_optional = optional
        fee_type.save(update_fields=["is_optional"])
        return FeeItem.objects.create(
            academic_year=self.year,
            fee_type=fee_type,
            school_class=school_class,
            name=name,
            amount=Decimal(amount),
            due_date=due,
        )

    def test_price_change_does_not_change_an_existing_invoice(self):
        student = self._student("يوسف", self.nursery, "B-1")
        item = self._item(self.tuition, "1200.000", self.nursery, name="رسوم التعليم")
        generate_invoices([student], self.year, None, "", self._request())
        line = InvoiceLine.objects.get(invoice__student=student, fee_item=item)
        self.assertEqual(line.final_amount, Decimal("1200.000"))
        item.amount = Decimal("1500.000")
        item.save(update_fields=["amount"])
        line.refresh_from_db()
        self.assertEqual(line.final_amount, Decimal("1200.000"))
        self.assertEqual(FeeItem.objects.get(pk=item.pk).amount, Decimal("1500.000"))

    def test_general_staff_can_read_invoices_but_not_edit_fee_structure(self):
        student = self._student("يوسف", self.nursery, "B-general")
        item = self._item(self.tuition, "100.000", self.nursery, name="رسوم التعليم")
        generate_invoices([student], self.year, None, "", self._request())
        self.assertEqual(visible_invoices(self.general).count(), 1)
        self.client.force_login(self.general)
        self.assertEqual(self.client.get(reverse("finance:invoices"), **HOST).status_code, 200)
        self.assertEqual(self.client.get("/fees/settings/", **HOST).status_code, 403)
        self.assertEqual(
            self.client.post(
                "/fees/settings/",
                {"action": "save", "name": item.name, "amount": "200"},
                **HOST,
            ).status_code,
            403,
        )

    def test_admin_can_create_default_and_deactivate_generated_installment_plan(self):
        self.client.force_login(self.admin)
        created = self.client.post(
            reverse("finance:plans"),
            {
                "action": "create",
                "plan_name": "خطة ثلاثة أقساط",
                "start_date": "2036-10-01",
                "interval_months": "3",
                "installments_count": "3",
            },
            **HOST,
        )
        self.assertRedirects(created, reverse("finance:plans"), fetch_redirect_response=False)
        plan = InstallmentPlan.objects.get(name="خطة ثلاثة أقساط")
        items = list(plan.items.order_by("sequence"))
        self.assertEqual(
            [(item.due_date, item.percentage) for item in items],
            [
                (date(2036, 10, 1), Decimal("33.333")),
                (date(2037, 1, 1), Decimal("33.333")),
                (date(2037, 4, 1), Decimal("33.334")),
            ],
        )
        self.assertEqual(sum((item.percentage for item in items), Decimal("0")), Decimal("100.000"))

        selected = self.client.post(
            reverse("finance:plans"),
            {"action": "default", "plan": str(plan.pk)},
            **HOST,
        )
        self.assertRedirects(selected, reverse("finance:plans"), fetch_redirect_response=False)
        self.assertEqual(default_plan(), plan)

        toggle_url = reverse("finance:toggle_plan_status", args=[plan.pk])
        self.assertEqual(self.client.get(toggle_url, **HOST).status_code, 405)
        default_cannot_be_disabled = self.client.post(
            toggle_url, **HOST
        )
        self.assertRedirects(default_cannot_be_disabled, reverse("finance:plans"), fetch_redirect_response=False)
        plan.refresh_from_db()
        self.assertTrue(plan.is_active)

        replacement = InstallmentPlan.objects.create(name="الخطة البديلة")
        InstallmentPlanItem.objects.create(
            plan=replacement,
            sequence=1,
            due_date=date(2037, 10, 1),
            percentage=Decimal("100.000"),
        )
        self.client.post(
            reverse("finance:plans"),
            {"action": "default", "plan": str(replacement.pk)},
            **HOST,
        )
        disabled = self.client.post(toggle_url, **HOST)
        self.assertRedirects(disabled, reverse("finance:plans"), fetch_redirect_response=False)
        plan.refresh_from_db()
        self.assertFalse(plan.is_active)
        self.assertEqual(default_plan(), replacement)

    def test_only_admin_can_manage_installment_plans(self):
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get(reverse("finance:plans"), **HOST).status_code, 403)
        plan = InstallmentPlan.objects.create(name="خطة مقيّدة")
        self.assertEqual(
            self.client.post(reverse("finance:toggle_plan_status", args=[plan.pk]), **HOST).status_code,
            403,
        )
        plan.refresh_from_db()
        self.assertTrue(plan.is_active)

    def test_generated_installment_dates_must_stay_inside_academic_year(self):
        self.year.start_date = date(2036, 9, 1)
        self.year.end_date = date(2037, 6, 30)
        self.year.save(update_fields=["start_date", "end_date"])
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("finance:plans"),
            {
                "action": "create",
                "plan_name": "خطة تتجاوز السنة",
                "start_date": "2037-01-31",
                "interval_months": "3",
                "installments_count": "3",
            },
            **HOST,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ضمن حدود السنة الدراسية")
        self.assertFalse(InstallmentPlan.objects.filter(name="خطة تتجاوز السنة").exists())

    def test_flat_and_per_class_items_are_charged_differently(self):
        books = FeeType.objects.create(name="كتب فحص", pricing_mode=FeeType.Mode.FLAT, is_optional=False)
        self._item(self.tuition, "100.000", self.nursery, name="تعليم حضانة")
        self._item(self.tuition, "80.000", self.grade1, name="تعليم أول")
        self._item(books, "25.000", name="كتب")
        first = self._student("يوسف", self.nursery, "B-2")
        second = self._student("مريم", self.grade1, "B-3")
        second.gender = Student.Gender.FEMALE
        second.save(update_fields=["gender"])
        generate_invoices([first], self.year, None, "", self._request())
        generate_invoices([second], self.year, None, "", self._request())
        self.assertEqual(
            InvoiceLine.objects.get(invoice__student=first, fee_item__fee_type=books).final_amount,
            Decimal("25.000"),
        )
        self.assertEqual(
            InvoiceLine.objects.get(invoice__student=second, fee_item__fee_type=books).final_amount,
            Decimal("25.000"),
        )
        self.assertEqual(
            InvoiceLine.objects.get(invoice__student=first, fee_item__school_class=self.nursery).final_amount,
            Decimal("100.000"),
        )
        self.assertEqual(
            InvoiceLine.objects.get(invoice__student=second, fee_item__school_class=self.grade1).final_amount,
            Decimal("80.000"),
        )

    def test_sibling_discount_is_snapshotted_on_the_tuition_line(self):
        self._item(self.tuition, "1200.000", self.nursery, name="تعليم حضانة")
        self._item(self.tuition, "800.000", self.grade1, name="تعليم أول")
        older = self._student("يوسف", self.nursery, "B-4")
        younger = self._student("مريم", self.grade1, "B-5")
        younger.gender = Student.Gender.FEMALE
        younger.save(update_fields=["gender"])
        StudentFee.objects.create(
            student=older,
            academic_year=self.year,
            base_amount=Decimal("1200.000"),
            discount_amount=Decimal("400.000"),
            final_amount=Decimal("800.000"),
        )
        StudentFee.objects.create(
            student=younger,
            academic_year=self.year,
            base_amount=Decimal("800.000"),
            discount_amount=Decimal("0.000"),
            final_amount=Decimal("800.000"),
        )
        generate_invoices([older, younger], self.year, None, "", self._request())
        older_line = InvoiceLine.objects.get(invoice__student=older)
        self.assertEqual(older_line.base_amount, Decimal("1200.000"))
        self.assertEqual(older_line.discount_amount, Decimal("400.000"))
        self.assertEqual(older_line.final_amount, Decimal("800.000"))
        self.assertEqual(InvoiceLine.objects.get(invoice__student=younger).final_amount, Decimal("800.000"))

    def test_optional_item_is_removed_by_a_reversing_line(self):
        trip_type = FeeType.objects.create(
            name="رحلة فحص",
            pricing_mode=FeeType.Mode.FLAT,
            is_optional=True,
            follows_installment_plan=False,
        )
        trip = self._item(trip_type, "40.000", name="رحلة المتحف", due=date(2036, 3, 1), optional=True)
        student = self._student("يوسف", self.nursery, "B-6")
        self.assertEqual(add_optional([student], trip, self.admin, self._request()), "")
        line = InvoiceLine.objects.get(invoice__student=student, is_reversal=False)
        self.assertEqual(line.final_amount, Decimal("40.000"))
        from apps.finance.billing import reverse_line

        self.assertEqual(reverse_line(line, self.admin, self._request()), "")
        line.refresh_from_db()
        self.assertEqual(line.final_amount, Decimal("40.000"))
        self.assertEqual(InvoiceLine.objects.filter(invoice__student=student).count(), 2)
        charged, _paid, balance = money_summary(Invoice.objects.get(student=student))
        self.assertEqual(charged, Decimal("0.000"))
        self.assertEqual(balance, Decimal("0.000"))

    def test_price_screen_stores_one_full_amount_and_plans_are_closed(self):
        self.client.force_login(self.admin)
        closed = self.client.post("/fees/plans/", {"action": "plan", "name": "خطة فحص"}, **HOST)
        self.assertRedirects(closed, "/fees/items/", fetch_redirect_response=False)
        self.assertFalse(InstallmentPlan.objects.filter(name="خطة فحص").exists())
        page = self.client.get("/fees/items/", **HOST)
        self.assertContains(page, "أسعار ورسوم الصفوف")
        self.assertNotContains(page, "يتبع خطة الأقساط")
        self.assertNotContains(page, "يشمله تخفيض الإخوة")
        saved = self.client.post(
            "/fees/items/",
            {"action": "save", "name": "رسوم الزي", "school_class": str(self.nursery.pk), "amount": "25.500"},
            **HOST,
        )
        self.assertEqual(saved.status_code, 302)
        item = FeeItem.objects.get(name="رسوم الزي")
        self.assertEqual(item.amount, Decimal("25.500"))
        self.assertEqual(item.school_class, self.nursery)
        self.assertFalse(item.fee_type.follows_installment_plan)
        self.assertFalse(item.fee_type.applies_sibling_discount)
        self.assertEqual(item.fee_type.pricing_mode, FeeType.Mode.PER_CLASS)

    def test_permissions_are_enforced_on_the_server(self):
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/fees/types/", **HOST).status_code, 403)
        self.assertEqual(self.client.post("/fees/types/", {"name": "نشاط", "pricing_mode": "flat"}, **HOST).status_code, 403)
        self.assertEqual(self.client.get(reverse("finance:invoices"), **HOST).status_code, 403)
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/fees/types/", **HOST).status_code, 403)
        self.assertEqual(self.client.post("/fees/items/", {"name": "كتب", "amount": "10"}, **HOST).status_code, 403)
        self.assertEqual(self.client.get(reverse("finance:invoices"), **HOST).status_code, 200)
        self.assertEqual(self.client.get("/fees/balances/", **HOST).status_code, 200)
        self.assertEqual(visible_invoices(self.registrar).count(), 0)
        self.assertEqual(visible_invoices(self.finance).count(), Invoice.objects.count())

    def test_class_fee_migration_keeps_the_amount(self):
        ClassFee.objects.create(academic_year=self.year, school_class=self.nursery, tuition_amount=Decimal("640.000"))
        from apps.finance.sync import mirror_class_fee

        item = mirror_class_fee(self.year, self.nursery, Decimal("640.000"))
        self.assertEqual(item.amount, Decimal("640.000"))
        self.assertTrue(item.fee_type.legacy_tuition)
        self.assertTrue(item.fee_type.applies_sibling_discount)

    def test_overdue_status_is_computed(self):
        trip_type = FeeType.objects.create(
            name="نشاط فحص",
            pricing_mode=FeeType.Mode.FLAT,
            is_optional=True,
            follows_installment_plan=False,
        )
        trip = self._item(trip_type, "15.000", name="نشاط", due=date(2020, 1, 1), optional=True)
        student = self._student("يوسف", self.nursery, "B-7")
        add_optional([student], trip, self.admin, self._request())
        invoice = Invoice.objects.get(student=student)
        self.assertEqual(invoice_status(invoice, today=date(2036, 1, 1)), "overdue")

    def _audit(self, action):
        row = AuditLog.objects.filter(action=action, actor=self.admin).order_by("-id").first()
        self.assertIsNotNone(row)
        self.assertEqual(row.actor_role, User.Role.ADMIN)
        self.assertIsNotNone(row.created_at)
        self.assertIsNotNone(row.new_value)
        return row

    def test_invoice_is_blocked_without_a_plan_or_due_date(self):
        student = self._student("يوسف", self.nursery, "B-8")
        self._item(self.tuition, "100.000", self.nursery, name="بلا تاريخ", due=None)
        message = generate_invoices([student], self.year, None, "", self._request())
        self.assertEqual(message, DUE_ERROR)
        self.assertFalse(Invoice.objects.filter(student=student).exists())
        self.assertFalse(Installment.objects.filter(due_date__isnull=True).exists())
        plan = InstallmentPlan.objects.create(name="خطة بتاريخ")
        InstallmentPlanItem.objects.create(
            plan=plan, sequence=1, due_date=date(2036, 11, 1), percentage=Decimal("100.000")
        )
        self.assertEqual(generate_invoices([student], self.year, plan, "", self._request()), "")
        installment = Installment.objects.get(invoice__student=student)
        self.assertEqual(installment.due_date, date(2036, 11, 1))

    def test_student_with_an_invoice_cannot_be_deleted(self):
        student = self._student("يوسف", self.nursery, "B-9")
        self._item(self.tuition, "50.000", self.nursery, name="تعليم")
        self.assertEqual(generate_invoices([student], self.year, None, "", self._request()), "")
        self.client.force_login(self.admin)
        blocked = self.client.post(f"/students/{student.pk}/delete/", **HOST)
        self.assertEqual(blocked.status_code, 302)
        self.assertTrue(Student.objects.filter(pk=student.pk).exists())
        self.assertTrue(Invoice.objects.filter(student=student).exists())
        self.assertContains(self.client.get(f"/students/{student.pk}/delete/", **HOST), "الحذف ممنوع")
        archived = self.client.post(f"/students/{student.pk}/archive/", **HOST)
        self.assertEqual(archived.status_code, 302)
        student.refresh_from_db()
        self.assertEqual(student.status, Student.Status.ARCHIVED)
        self.assertTrue(Invoice.objects.filter(student=student).exists())

    def test_cleared_status_comes_from_the_invoice_balance(self):
        owing = self._student("يوسف", self.nursery, "B-10")
        owing.is_settled = True
        owing.remaining_amount = Decimal("0.000")
        owing.save(update_fields=["is_settled", "remaining_amount"])
        clear = self._student("مريم", self.grade1, "B-11")
        clear.gender = Student.Gender.FEMALE
        clear.is_settled = False
        clear.remaining_amount = Decimal("90.000")
        clear.save(update_fields=["gender", "is_settled", "remaining_amount"])
        self._item(self.tuition, "70.000", self.nursery, name="تعليم حضانة")
        generate_invoices([owing], self.year, None, "", self._request())
        self.client.force_login(self.admin)
        page = self.client.get("/students/?status=all", **HOST)
        self.assertContains(page, "غير مخلّص")
        clear.nationality = "مصرية"
        clear.save(update_fields=["nationality"])
        libyan = self.client.get("/students/?status=all&origin=libyan", **HOST)
        self.assertContains(libyan, "يوسف")
        self.assertNotContains(libyan, "مريم")
        foreign = self.client.get("/students/?status=all&origin=foreign", **HOST)
        self.assertContains(foreign, "مريم")
        self.assertNotContains(foreign, "يوسف")
        edit = self.client.get(f"/students/{owing.pk}/edit/", **HOST)
        self.assertContains(edit, "يُحسب من رصيد الفاتورة")
        self.assertNotContains(edit, 'name="is_settled"')
        self.assertNotContains(edit, 'name="remaining_amount"')

    def test_audit_log_stores_actor_role_time_and_values(self):
        self.client.force_login(self.admin)
        created = self.client.post(
            "/fees/items/",
            {"action": "save", "name": "نشاط فحص", "amount": "30"},
            **HOST,
        )
        self.assertEqual(created.status_code, 302)
        fee_type = FeeType.objects.get(name="نشاط فحص")
        self.assertFalse(fee_type.follows_installment_plan)
        self.assertFalse(fee_type.is_optional)
        item = FeeItem.objects.get(fee_type=fee_type)
        item_row = self._audit("save_fee_item")
        self.assertIsNone(item_row.old_value)
        self.assertEqual(item_row.new_value["amount"], "30.000")
        edited = self.client.post(
            "/fees/items/",
            {"action": "save", "pk": str(item.pk), "name": "نشاط معدّل", "amount": "30"},
            **HOST,
        )
        self.assertEqual(edited.status_code, 302)
        fee_row = self._audit("save_fee_type")
        self.assertEqual(fee_row.old_value["name"], "نشاط فحص")
        self.assertEqual(fee_row.new_value["name"], "نشاط معدّل")
        self.assertFalse(InstallmentPlan.objects.filter(name="خطة تدقيق").exists())
        student = self._student("يوسف", self.nursery, "B-12")
        _role("admin")
        self._item(self.tuition, "10.000", self.nursery, name="تعليم")
        generate_invoices([student], self.year, None, "", self._request())
        optional_type = FeeType.objects.create(
            name="رحلة تدقيق",
            pricing_mode=FeeType.Mode.FLAT,
            is_optional=True,
            follows_installment_plan=False,
        )
        trip = self._item(optional_type, "12.000", name="رحلة المتحف", due=date(2036, 12, 2), optional=True)
        added = self.client.post(
            "/fees/optional/",
            {"action": "add", "fee_item": str(trip.pk), "target": "students", "students": str(student.pk)},
            **HOST,
        )
        self.assertEqual(added.status_code, 302)
        add_row = self._audit("add_optional_fee")
        self.assertIn("balance", add_row.old_value)
        self.assertIn("balance", add_row.new_value)
        line = InvoiceLine.objects.get(fee_item=trip, is_reversal=False)
        removed = self.client.post("/fees/optional/", {"action": "remove", "line": str(line.pk)}, **HOST)
        self.assertEqual(removed.status_code, 302)
        page = self.client.get("/fees/optional/", **HOST)
        self.assertNotContains(page, "أو نوع اختياري موجود")
        self.assertNotContains(page, "أُضيف سطر عكسي")
        self.assertContains(page, "target-toggle")
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/fees/optional/", **HOST).status_code, 403)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/fees/optional/", **HOST).status_code, 403)
        self.client.force_login(self.admin)
        refused = self.client.post(
            "/fees/optional/",
            {
                "action": "add",
                "fee_type": str(optional_type.pk),
                "amount": "12.000",
                "target": "students",
                "students": str(student.pk),
            },
            **HOST,
        )
        self.assertEqual(refused.status_code, 200)
        self.assertContains(refused, "اكتب اسم البند.")
        remove_row = self._audit("reverse_invoice_line")
        self.assertEqual(remove_row.old_value["final_amount"], "12.000")
        self.assertEqual(remove_row.new_value["final_amount"], "-12.000")
        _role("admin")
        other = InstallmentPlan.objects.create(name="خطة بديلة")
        InstallmentPlanItem.objects.create(
            plan=other, sequence=1, due_date=date(2036, 8, 1), percentage=Decimal("100.000")
        )
        invoice = Invoice.objects.get(student=student, academic_year=self.year)
        override = self.client.post(
            f"/fees/invoices/{invoice.pk}/",
            {"action": "override", "plan": str(other.pk), "reason": "طلب ولي الأمر"},
            **HOST,
        )
        self.assertEqual(override.status_code, 302)
        override_row = self._audit("override_installment_plan")
        self.assertEqual(override_row.new_value["reason"], "طلب ولي الأمر")
        self.assertIn("plan", override_row.old_value)

    def test_recalculation_previews_and_confirms_in_one_transaction(self):
        student = self._student("يوسف", self.nursery, "B-13")
        item = self._item(self.tuition, "100.000", self.nursery, name="تعليم")
        generate_invoices([student], self.year, None, "", self._request())
        item.amount = Decimal("140.000")
        item.save(update_fields=["amount"])
        invoice = Invoice.objects.get(student=student)
        self.client.force_login(self.admin)
        preview = self.client.get(f"/fees/invoices/{invoice.pk}/", **HOST)
        shown = preview.context["preview"][0]
        self.assertEqual(shown["before"], Decimal("100.000"))
        self.assertEqual(shown["after"], Decimal("140.000"))
        self.assertEqual(shown["student"].pk, student.pk)
        self.assertContains(preview, student.full_name)
        refused = self.client.post(
            f"/fees/invoices/{invoice.pk}/",
            {"action": "recalculate", "reason": "تحديث السعر"},
            **HOST,
        )
        self.assertEqual(refused.status_code, 200)
        self.assertEqual(invoice.lines.count(), 1)
        _role("admin")
        bare = FeeType.objects.create(
            name="رسم بلا تاريخ",
            pricing_mode=FeeType.Mode.FLAT,
            is_optional=False,
            follows_installment_plan=False,
        )
        self._item(bare, "20.000", name="بلا تاريخ", due=None)
        rolled = self.client.post(
            f"/fees/invoices/{invoice.pk}/",
            {"action": "recalculate", "reason": "تحديث السعر", "confirm": "1"},
            **HOST,
        )
        self.assertEqual(rolled.status_code, 200)
        self.assertContains(rolled, "حدّد خطة أقساط")
        self.assertEqual(invoice.lines.count(), 1)
        _role("admin")
        failed = apply_recalculation(invoice, self.admin, self._request(), "تحديث السعر")
        self.assertEqual(failed, DUE_ERROR)
        self.assertEqual(invoice.lines.count(), 1)
        bare_item = FeeItem.objects.get(fee_type=bare)
        bare_item.is_active = False
        bare_item.save(update_fields=["is_active"])
        done = self.client.post(
            f"/fees/invoices/{invoice.pk}/",
            {"action": "recalculate", "reason": "تحديث السعر", "confirm": "1"},
            **HOST,
        )
        self.assertEqual(done.status_code, 302)
        self.assertEqual(invoice.lines.count(), 2)
        row = self._audit("recalculate_invoice")
        self.assertEqual(row.old_value["amounts"][0]["final_amount"], "100.000")
        self.assertEqual(row.new_value["amounts"][0]["final_amount"], "140.000")
        self.assertEqual(row.new_value["reason"], "تحديث السعر")
        self.client.force_login(self.registrar)
        forbidden = self.client.post(
            f"/fees/invoices/{invoice.pk}/",
            {"action": "recalculate", "reason": "لا", "confirm": "1"},
            **HOST,
        )
        self.assertEqual(forbidden.status_code, 403)
