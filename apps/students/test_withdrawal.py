"""الانسحاب والنقل: التسوية والصرف وبوابة ولي الأمر."""

import threading
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from apps.academics.models import AcademicYear, AuditLog, SchoolClass, SchoolSetting
from apps.academics.profile import school_today
from apps.accounts.dashboards import admin_context
from apps.accounts.models import GuardianProfile, User
from apps.finance.balances import ZERO, family_balance, student_balance
from apps.finance.billing import CURRENT_YEAR_KEY
from apps.finance.models import (
    DayClosing,
    FeeItem,
    FeeType,
    Installment,
    Invoice,
    InvoiceLine,
    Payment,
    ReceiptCounter,
    Refund,
)
from apps.finance.payments import record_payment, set_cheque_status
from apps.finance.refunds import (
    RefundError,
    approve_refund,
    cancel_refund,
    next_refund_sequence,
    refundable_room,
    render_voucher,
    submit_refund,
    voucher_payload,
)
from apps.finance.reminders import reminder_rows
from apps.finance.treasury import cash_balance, expected_cash, treasury_summary
from apps.students.attendance import roster
from apps.students.enrollment import active_for_discount, open_enrollment
from apps.students.models import Enrollment, Family, Student, WithdrawalCase, WithdrawalChecklistItem, WithdrawalSiblingFlag
from apps.students.withdrawal import (
    MONTH_KEY,
    YEAR_START_MESSAGE,
    WithdrawalError,
    add_adjustment,
    complete_case,
    month_day_threshold,
    open_case,
    settlement,
)

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class WithdrawalTests(TestCase):
    def setUp(self):
        self.today = school_today()
        self.admin = User.objects.create_user("wd-admin", "wd-admin@example.com", "pass", role=User.Role.ADMIN)
        self.finance = User.objects.create_user("wd-fin", "wd-fin@example.com", "pass", role=User.Role.FINANCE)
        self.registrar = User.objects.create_user("wd-reg", "wd-reg@example.com", "pass", role=User.Role.REGISTRAR)
        self.teacher = User.objects.create_user("wd-teacher", "wd-teacher@example.com", "pass", role=User.Role.TEACHER)
        self.guardian = User.objects.create_user("wd-guard", "wd-guard@example.com", "pass", role=User.Role.GUARDIAN)
        _role("admin")
        anchor = self.today - timedelta(days=40)
        self.start = date(anchor.year, anchor.month, 1)
        self.end = self.today + timedelta(days=60)
        self.year = AcademicYear.objects.create(
            name="انسحاب-اختبار",
            start_year=self.start.year,
            start_date=self.start,
            end_date=self.end,
        )
        SchoolSetting.objects.update_or_create(key=CURRENT_YEAR_KEY, defaults={"value": str(self.year.pk)})
        SchoolSetting.objects.update_or_create(key=MONTH_KEY, defaults={"value": "10"})
        SchoolSetting.objects.update_or_create(key="withdrawal_effective_backdate_days", defaults={"value": "3"})
        self.school_class = SchoolClass.objects.get(legacy_code="nursery")
        self.family = Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name="انسحاب",
            mother_name="فاطمة",
            father_phone="0913000001",
            address="طرابلس",
        )
        self.fee_type = FeeType.objects.create(name="رسم انسحاب", pricing_mode=FeeType.Mode.FLAT, applies_sibling_discount=True)
        self.fee_item = FeeItem.objects.create(
            academic_year=self.year,
            fee_type=self.fee_type,
            name="رسم انسحاب للسنة",
            amount=Decimal("100.000"),
        )
        from apps.students.models import WithdrawalReason

        self.reason = WithdrawalReason.objects.create(name="انتقال سكن")
        self.seat = 0

    def _student(self, name, family=None):
        self.seat += 1
        return Student.objects.create(
            given_name=name,
            father_name="أحمد",
            grandfather_name="علي",
            family_name="انسحاب",
            mother_name="فاطمة",
            father_phone="0913000001",
            mother_phone="0923000001",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            national_id=f"NID-16B-{name}-{self.seat}",
            gender=Student.Gender.MALE,
            birth_date=date(2018, 1, 2),
            grade=self.school_class.legacy_code,
            registration_year=self.year.start_year,
            annual_fee=Decimal("0.000"),
            school_class=self.school_class,
            seat_number=f"W-{self.seat}",
            family=family or self.family,
            status=Student.Status.ACTIVE,
        )

    def _bill(self, student, amount="100.000"):
        invoice = Invoice.objects.create(student=student, family=student.family, academic_year=self.year)
        line = InvoiceLine.objects.create(
            invoice=invoice,
            fee_item=self.fee_item,
            description="رسوم",
            base_amount=Decimal(amount),
            discount_amount=Decimal("0.000"),
            final_amount=Decimal(amount),
        )
        installment = Installment.objects.create(
            invoice=invoice,
            line=line,
            sequence=1,
            due_date=self.today,
            amount=Decimal(amount),
        )
        return invoice, line, installment

    def _pay(self, amount, method="cash", installment=None, **data):
        if installment is not None:
            data["installment_id"] = installment.pk
        return record_payment(
            self.finance,
            installment.invoice.family if installment is not None else self.family,
            self.year,
            Decimal(amount),
            method,
            self.today,
            data,
            None,
        )

    def _enroll_from(self, student, day):
        enrollment = open_enrollment(student, self.year)
        moment = timezone.make_aware(datetime(day.year, day.month, day.day, 12, 0))
        Enrollment.objects.filter(pk=enrollment.pk).update(created_at=moment)

    def _policy(self, percent, months, refundable=True):
        from apps.students.models import WithdrawalPolicy, WithdrawalPolicyBand

        policy, _created = WithdrawalPolicy.objects.get_or_create(fee_type=self.fee_type)
        policy.is_refundable = refundable
        policy.save(update_fields=["is_refundable"])
        WithdrawalPolicyBand.objects.create(policy=policy, months_attended=months, retained_percent=Decimal(percent))
        return policy

    def _open(self, student, user=None, effective=None, case_type="withdrawal"):
        return open_case(
            user or self.registrar,
            student,
            case_type,
            self.today,
            effective or self.today,
            self.reason,
            "",
            "والد الطالب",
            "",
            None,
        )

    def _finish(self, case, choice="", checks=None, override=""):
        from apps.students.withdrawal import approve_case, mark_ready

        mark_ready(self.finance, case, None)
        approve_case(self.admin, case, None)
        case.refresh_from_db()
        return complete_case(self.admin, case, checks or [], choice, override, None)

    def test_without_policy_the_billed_amount_stays_owed(self):
        student = self._student("بلا")
        _invoice, line, installment = self._bill(student)
        self._pay("100.000", installment=installment)
        case = self._open(student)
        result = settlement(case)
        self.assertEqual(result["lines"][0]["retained"], Decimal("100.000"))
        self.assertEqual(result["lines"][0]["refundable"], ZERO)
        self.assertIn("لا توجد سياسة", result["lines"][0]["note"])
        self._finish(case)
        line.refresh_from_db()
        self.assertEqual(line.final_amount, Decimal("100.000"))
        self.assertFalse(line.reversals.exists())

    def test_policy_band_uses_months_and_keeps_the_original_line(self):
        self._policy("40.000", 0)
        self._policy("40.000", 2)
        student = self._student("شريحة")
        self._enroll_from(student, self.start)
        _invoice, line, installment = self._bill(student)
        self._pay("100.000", installment=installment)
        case = self._open(student)
        result = settlement(case)
        self.assertGreaterEqual(result["months"], 2)
        self.assertEqual(result["lines"][0]["retained"], Decimal("40.000"))
        self.assertEqual(result["lines"][0]["refundable"], Decimal("60.000"))
        self._finish(case)
        line.refresh_from_db()
        self.assertEqual(line.final_amount, Decimal("100.000"))
        reversal = line.reversals.get()
        self.assertEqual(reversal.final_amount, Decimal("-60.000"))
        self.assertEqual(reversal.installments.get().due_date, case.effective_date)
        self.assertEqual(reversal.description, "تسوية انسحاب")

    def test_pending_and_bounced_cheques_are_never_refundable(self):
        _role("admin")
        SchoolSetting.objects.update_or_create(key="count_cheques_only_when_cleared", defaults={"value": "0"})
        self._policy("0.000", 0)
        student = self._student("صك")
        _invoice, _line, installment = self._bill(student)
        self._pay("30.000", installment=installment)
        cheque = self._pay(
            "70.000",
            method="cheque",
            installment=installment,
            cheque_number="16",
            cheque_bank="الجمهورية",
            cheque_date=self.today,
        )
        case = self._open(student)
        result = settlement(case)
        self.assertEqual(family_balance(self.family).remaining, ZERO)
        self.assertEqual(result["lines"][0]["paid"], Decimal("30.000"))
        self.assertEqual(result["refundable"], Decimal("30.000"))
        with self.assertRaises(RefundError):
            submit_refund(self.finance, case, "70.000", "cash", "", "الأم", "أم", self.today, None)
        self._finish(case)
        with self.assertRaises(RefundError):
            submit_refund(self.finance, case, "70.000", "cash", "", "الأم", "أم", self.today, None)
        set_cheque_status(self.admin, cheque, Payment.ChequeStatus.CLEARED, None)
        case.refresh_from_db()
        self.assertEqual(settlement(case)["refundable"], Decimal("100.000"))
        bounced_family = Family.objects.create(
            father_name="حسن",
            grandfather_name="صالح",
            family_name="صك",
            father_phone="0913000088",
            address="مصراتة",
        )
        bounced = self._student("مرتجع", family=bounced_family)
        _invoice, _line, other = self._bill(bounced, "40.000")
        bad = self._pay(
            "40.000",
            method="cheque",
            installment=other,
            cheque_number="17",
            cheque_bank="الجمهورية",
            cheque_date=self.today,
        )
        set_cheque_status(self.admin, bad, Payment.ChequeStatus.BOUNCED, None)
        other_case = self._open(bounced)
        self.assertEqual(settlement(other_case)["refundable"], ZERO)

    def test_missing_year_start_and_missing_day_threshold_apply_no_band(self):
        self._policy("10.000", 0)
        student = self._student("بلاحد")
        _invoice, _line, installment = self._bill(student)
        self._pay("100.000", installment=installment)
        _role("admin")
        SchoolSetting.objects.filter(key=MONTH_KEY).update(value="")
        self.assertIsNone(month_day_threshold())
        case = self._open(student)
        result = settlement(case)
        self.assertIsNone(result["months"])
        self.assertEqual(result["lines"][0]["retained"], Decimal("100.000"))
        self.assertTrue(any("الأيام" in message for message in result["messages"]))
        self.year.start_date = None
        self.year.save(update_fields=["start_date"])
        result = settlement(case)
        self.assertIn(YEAR_START_MESSAGE, result["messages"])
        self.assertEqual(result["lines"][0]["retained"], Decimal("100.000"))
        self.client.force_login(self.admin)
        page = self.client.get(reverse("withdrawals:withdrawal_case", args=[case.pk]), **HOST)
        self.assertContains(page, YEAR_START_MESSAGE)

    def test_backdate_limit_and_both_timestamps_are_shown(self):
        student = self._student("تاريخ")
        self._bill(student)
        old = self.today - timedelta(days=10)
        near = self._student("قريب")
        self._open(near, user=self.registrar, effective=self.today - timedelta(days=2))
        with self.assertRaises(WithdrawalError):
            self._open(student, user=self.registrar, effective=old)
        with self.assertRaises(WithdrawalError):
            self._open(student, user=self.finance, effective=old)
        allowed = open_case(
            self.admin,
            student,
            "withdrawal",
            self.today,
            old,
            self.reason,
            "",
            "والد الطالب",
            "سجل قديم",
            None,
        )
        self.assertEqual(allowed.effective_date, old)
        self.assertNotEqual(allowed.recorded_at.date(), old)
        _role("admin")
        SchoolSetting.objects.filter(key="withdrawal_effective_backdate_days").update(value="")
        other = self._student("بلاحد")
        self._bill(other)
        with self.assertRaises(WithdrawalError):
            self._open(other, user=self.registrar, effective=self.today - timedelta(days=1))
        kept = open_case(
            self.admin,
            other,
            "dropped",
            self.today,
            self.today - timedelta(days=1),
            self.reason,
            "",
            "والد الطالب",
            "سبب المدير",
            None,
        )
        self._finish(kept, choice="keep")
        kept.student.refresh_from_db()
        self.assertEqual(kept.student.status, Student.Status.WITHDRAWN)
        self.client.force_login(self.registrar)
        page = self.client.get(reverse("withdrawals:withdrawal_case", args=[allowed.pk]), **HOST)
        self.assertContains(page, "وقت التسجيل")
        self.assertContains(page, str(old))

    def test_sibling_choice_is_required_and_invoices_stay(self):
        self._policy("50.000", 0)
        first = self._student("أول")
        second = self._student("ثان")
        _invoice, line, installment = self._bill(first)
        _other, sibling_line, _sibling_installment = self._bill(second, "80.000")
        original = sibling_line.final_amount
        self._pay("100.000", installment=installment)
        case = self._open(first)
        from apps.students.withdrawal import approve_case, mark_ready

        mark_ready(self.finance, case, None)
        approve_case(self.admin, case, None)
        case.refresh_from_db()
        with self.assertRaises(WithdrawalError):
            complete_case(self.admin, case, [], "", "", None)
        complete_case(self.admin, case, [], "keep", "", None)
        sibling_line.refresh_from_db()
        self.assertEqual(sibling_line.final_amount, original)
        self.assertFalse(WithdrawalSiblingFlag.objects.filter(case=case).exists())
        audit = AuditLog.objects.get(action="complete_withdrawal", row_id=str(case.pk))
        self.assertEqual(audit.new_value["sibling_choice"], "keep")
        self.assertIn(second.invoices.get().pk, audit.new_value["sibling_invoices"])
        line.refresh_from_db()
        self.assertEqual(line.final_amount, Decimal("100.000"))

    def test_recalculate_flags_the_sibling_invoice_without_changing_it(self):
        first = self._student("علم")
        second = self._student("أخ")
        self._bill(first)
        invoice, sibling_line, _installment = self._bill(second, "80.000")
        case = self._open(first)
        self._finish(case, choice="recalculate")
        sibling_line.refresh_from_db()
        self.assertEqual(sibling_line.final_amount, Decimal("80.000"))
        self.assertTrue(WithdrawalSiblingFlag.objects.filter(case=case, invoice=invoice).exists())
        audit = AuditLog.objects.get(action="complete_withdrawal", row_id=str(case.pk))
        self.assertEqual(audit.new_value["sibling_choice"], "recalculate")
        self.client.force_login(self.admin)
        page = self.client.get(reverse("finance:invoice", args=[invoice.pk]), **HOST)
        self.assertContains(page, "إعادة الاحتساب")

    def test_student_leaves_roster_reminders_and_discount_until_reinstated(self):
        first = self._student("قائمة")
        second = self._student("باقي")
        other_class = SchoolClass.objects.get(legacy_code="g1")
        second.school_class = other_class
        second.grade = other_class.legacy_code
        second.save()
        self._bill(first)
        self._bill(second)
        case = self._open(first, case_type="transfer")
        self.assertEqual(len(active_for_discount([first, second], self.year)), 2)
        before = [row["family"].pk for row in reminder_rows({"class": str(self.school_class.pk)})]
        self.assertIn(self.family.pk, before)
        self._finish(case, choice="keep")
        first.refresh_from_db()
        self.assertEqual(first.status, Student.Status.TRANSFERRED)
        enrollment = open_enrollment(first, self.year)
        self.assertEqual(enrollment.status, Enrollment.Status.TRANSFERRED)
        listed, _sections = roster(self.school_class, first.section)
        self.assertNotIn(first.pk, [row.pk for row in listed])
        after = [row["family"].pk for row in reminder_rows({"class": str(self.school_class.pk)})]
        self.assertNotIn(self.family.pk, after)
        self.assertEqual(len(active_for_discount([first, second], self.year)), 1)
        from apps.students.withdrawal import reinstate_student

        reinstate_student(self.admin, case, "عاد", None)
        first.refresh_from_db()
        self.assertEqual(first.status, Student.Status.ACTIVE)
        self.assertEqual(open_enrollment(first, self.year).status, Enrollment.Status.ACTIVE)
        self.assertTrue(InvoiceLine.objects.filter(invoice__student=first, is_reversal=False).exists())
        self.client.force_login(self.admin)
        page = self.client.get(reverse("withdrawals:withdrawal_case", args=[case.pk]), **HOST)
        self.assertContains(page, "السجلات المالية بقيت كما هي")

    def test_refund_limit_closed_day_treasury_and_voucher(self):
        self._policy("0.000", 0)
        student = self._student("صرف")
        _invoice, line, installment = self._bill(student)
        self._pay("100.000", installment=installment)
        receipt_before = ReceiptCounter.objects.filter(academic_year=self.year).values_list("last_value", flat=True).first()
        case = self._open(student)
        with self.assertRaises(RefundError):
            submit_refund(self.finance, case, "10.000", "cash", "", "الأم", "أم", self.today, None)
        self._finish(case)
        with self.assertRaises(RefundError):
            submit_refund(self.finance, case, "10.000", "cash", "", "", "أم", self.today, None)
        with self.assertRaises(RefundError):
            submit_refund(self.finance, case, "150.000", "cash", "", "الأم", "أم", self.today, None)
        refund = submit_refund(self.finance, case, "40.000", "cash", "", "الأم", "أم", self.today, None)
        DayClosing.objects.create(
            day=self.today,
            expected_cash=Decimal("0.000"),
            counted_cash=Decimal("0.000"),
            difference=Decimal("0.000"),
            note="",
            closed_by=self.admin,
        )
        with self.assertRaises(RefundError):
            approve_refund(self.admin, refund, None)
        from apps.finance.models import DayReopen

        DayReopen.objects.create(day=self.today, reason="اختبار", reopened_by=self.admin)
        before_cash = cash_balance(self.today)
        approve_refund(self.admin, refund, None)
        refund.refresh_from_db()
        self.assertEqual(refund.sequence, 1)
        self.assertTrue(refund.number.startswith("صرف-"))
        self.assertEqual(cash_balance(self.today), before_cash - Decimal("40.000"))
        self.assertEqual(expected_cash(self.today), cash_balance(self.today))
        summary = treasury_summary(self.today)
        self.assertEqual(summary["refund_total"], Decimal("40.000"))
        self.assertEqual(summary["net"], summary["income_total"] - summary["expense_total"] - summary["refund_total"])
        self.assertEqual(ReceiptCounter.objects.filter(academic_year=self.year).values_list("last_value", flat=True).first(), receipt_before)
        payload = voucher_payload(refund)
        self.assertEqual(payload["payee_name"], "الأم")
        self.assertEqual(payload["payee_relation"], "أم")
        pdf = render_voucher(refund)
        self.assertTrue(pdf.startswith(b"%PDF"))
        again = render_voucher(refund)
        self.assertTrue(again.startswith(b"%PDF"))
        refund.refresh_from_db()
        self.assertGreaterEqual(refund.print_count, 2)
        second = submit_refund(self.finance, case, "10.000", "bank_transfer", "مرجع-1", "الأب", "أب", self.today, None)
        approve_refund(self.admin, second, None)
        second.refresh_from_db()
        self.assertEqual(second.sequence, 2)
        self.assertNotEqual(second.number, refund.number)
        cancel_refund(self.admin, second, "خطأ", None)
        second.refresh_from_db()
        self.assertTrue(voucher_payload(second)["cancelled"])
        refund.amount = Decimal("1.000")
        with self.assertRaises(ValidationError):
            refund.save()
        line.refresh_from_db()
        self.assertEqual(line.final_amount, Decimal("100.000"))

    def test_family_credit_is_included_only_when_admin_chooses(self):
        self._policy("0.000", 0)
        student = self._student("دائن")
        _invoice, _line, installment = self._bill(student, "50.000")
        self._pay("80.000", installment=installment)
        case = self._open(student)
        self.assertEqual(settlement(case)["refundable"], Decimal("50.000"))
        from apps.students.withdrawal import set_family_credit

        set_family_credit(self.admin, case, True, None)
        case.refresh_from_db()
        self.assertEqual(settlement(case)["included_credit"], Decimal("30.000"))
        self.assertEqual(settlement(case)["refundable"], Decimal("80.000"))
        self._finish(case)
        refund = submit_refund(self.finance, case, "80.000", "cash", "", "الأم", "أم", self.today, None)
        approve_refund(self.admin, refund, None)
        self.assertEqual(family_balance(self.family).credit, ZERO)
        self.assertEqual(refundable_room(case), ZERO)

    def test_checklist_blocks_completion_unless_admin_overrides(self):
        WithdrawalChecklistItem.objects.create(name="إعادة الكتب", is_mandatory=True)
        student = self._student("كتب")
        self._bill(student)
        case = self._open(student)
        from apps.students.withdrawal import approve_case, mark_ready

        mark_ready(self.finance, case, None)
        approve_case(self.admin, case, None)
        case.refresh_from_db()
        with self.assertRaises(WithdrawalError):
            complete_case(self.admin, case, [], "", "", None)
        complete_case(self.admin, case, [], "", "الكتب مفقودة", None)
        case.refresh_from_db()
        self.assertEqual(case.status, WithdrawalCase.Status.COMPLETED)
        self.assertEqual(case.checklist_override_reason, "الكتب مفقودة")

    def test_cancel_leaves_the_student_and_adjustment_is_a_new_row(self):
        student = self._student("إلغاء")
        _invoice, line, _installment = self._bill(student)
        case = self._open(student)
        add_adjustment(self.finance, case, line, "25.000", "اتفاق", None)
        self.assertEqual(settlement(case)["lines"][0]["retained"], Decimal("25.000"))
        from apps.students.withdrawal import cancel_case

        cancel_case(self.admin, case, "تراجعوا", None)
        student.refresh_from_db()
        self.assertEqual(student.status, Student.Status.ACTIVE)
        line.refresh_from_db()
        self.assertEqual(line.final_amount, Decimal("100.000"))
        self.assertFalse(line.reversals.exists())

    def test_clearance_report_dashboard_and_permissions(self):
        student = self._student("تقرير")
        _invoice, _line, installment = self._bill(student, "20.000")
        self._pay("20.000", installment=installment)
        self._policy("100.000", 0)
        case = self._open(student)
        self.assertEqual(admin_context()["open_withdrawals"], 1)
        self._finish(case)
        self.assertEqual(student_balance(student).remaining, ZERO)
        self.client.force_login(self.admin)
        page = self.client.get(reverse("withdrawals:withdrawal_case", args=[case.pk]), **HOST)
        self.assertContains(page, "مخلّص")
        report = self.client.get(reverse("academics:report_withdrawals"), **HOST)
        self.assertContains(report, student.full_name)
        self.assertNotContains(report, student.national_id)
        exported = self.client.get(reverse("academics:report_withdrawals") + "?format=csv", **HOST)
        self.assertTrue(exported.content.startswith("\ufeff".encode("utf-8")))
        self.assertNotIn(student.national_id, exported.content.decode("utf-8"))
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(reverse("withdrawals:withdrawal_list"), **HOST).status_code, 403)
        self.client.force_login(self.guardian)
        self.assertEqual(self.client.get(reverse("withdrawals:withdrawal_list"), **HOST).status_code, 403)
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get(reverse("withdrawals:withdrawal_create"), **HOST).status_code, 403)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.post(reverse("withdrawals:withdrawal_approve", args=[case.pk]), **HOST).status_code, 403)

    def test_parent_former_section_hides_class_and_other_families(self):
        self._policy("0.000", 0)
        student = self._student("سابق")
        _invoice, _line, installment = self._bill(student)
        self._pay("10.000", installment=installment)
        GuardianProfile.objects.create(
            user=self.guardian,
            family=self.family,
            full_name="ولي الانسحاب",
            relation=GuardianProfile.Relation.FATHER,
        )
        from apps.academics.models import MonthlyReport

        MonthlyReport.objects.create(student=student, year=self.today.year, month=self.today.month, status=MonthlyReport.Status.PUBLISHED)
        case = self._open(student)
        self._finish(case)
        refund = submit_refund(self.finance, case, "10.000", "cash", "", "الأم", "أم", self.today, None)
        approve_refund(self.admin, refund, None)
        self.client.force_login(self.guardian)
        home = self.client.get(reverse("parents:home"), **HOST)
        self.assertContains(home, "سابقًا")
        self.assertContains(home, student.full_name)
        self.assertContains(home, "لا يوجد أبناء نشطون")
        self.assertNotContains(home, self.school_class.name)
        former = self.client.get(reverse("parents:former", args=[student.pk]), **HOST)
        self.assertContains(former, student.full_name)
        self.assertContains(former, "سند الصرف")
        self.assertNotContains(former, self.school_class.name)
        self.assertNotContains(former, "الحضور")
        self.assertNotContains(former, "الكشوف")
        attendance = self.client.get(reverse("parents:attendance"), **HOST)
        self.assertNotContains(attendance, student.full_name)
        report = self.client.get(reverse("parents:report", args=[student.monthly_reports.get().pk]), **HOST)
        self.assertEqual(report.status_code, 404)
        voucher = self.client.get(reverse("parents:refund_voucher", args=[refund.pk]), **HOST)
        self.assertEqual(voucher.status_code, 200)
        self.assertTrue(voucher.content.startswith(b"%PDF"))
        other_family = Family.objects.create(
            father_name="سالم",
            grandfather_name="عمر",
            family_name="أخرى",
            father_phone="0913000099",
            address="بنغازي",
        )
        other = User.objects.create_user("wd-other", "wd-other@example.com", "pass", role=User.Role.GUARDIAN)
        GuardianProfile.objects.create(
            user=other,
            family=other_family,
            full_name="ولي آخر",
            relation=GuardianProfile.Relation.FATHER,
        )
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("parents:former", args=[student.pk]), **HOST).status_code, 404)
        self.assertEqual(self.client.get(reverse("parents:refund_voucher", args=[refund.pk]), **HOST).status_code, 404)
        self.assertNotContains(self.client.get(reverse("parents:home"), **HOST), student.full_name)


class RefundConcurrencyTests(TransactionTestCase):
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

    def test_two_cashiers_do_not_receive_the_same_voucher_number(self):
        _role("admin")
        year = AcademicYear.objects.create(name="صرف-تزامن", start_year=2042)
        numbers = []
        errors = []

        def worker():
            try:
                connection.close()
                numbers.append(next_refund_sequence(year))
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
