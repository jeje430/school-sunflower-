"""لوحات الدخول ومركز التقارير. الأرقام من الدوال الأصلية فقط."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.formats import localize
from django.utils import timezone

from apps.academics.models import AcademicYear, SchoolSetting
from apps.academics.profile import school_today
from apps.accounts.dashboards import ATTENTION_KEY, _late_mark_rows, family_figures
from apps.accounts.models import LoginLock, User
from apps.accounts.security import LOCK_AFTER
from apps.finance.balances import family_balance
from apps.finance.models import FeeItem, FeeType, Installment, Invoice, InvoiceLine, Payment
from apps.finance.payments import cancel_payment, record_payment
from apps.finance.treasury import (
    UNALLOCATED,
    close_day,
    expected_cash,
    set_opening_balance,
    treasury_summary,
    unclosed_school_days,
)
from apps.students.attendance import is_school_day
from apps.students.models import AbsenceNotice, AttendanceMark, Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


class LateMarkDashboardTests(TestCase):
    @patch("apps.academics.marks.late_rows")
    def test_summarized_rows_keep_each_whatsapp_reminder(self, late_rows):
        late_rows.return_value = [
            {
                "month": "October",
                "section": "حضانة / أ",
                "subject": "الرياضيات",
                "link": "https://wa.me/218910000001?text=math",
            },
            {
                "month": "October",
                "section": "حضانة / أ",
                "subject": "العلوم",
                "link": "https://wa.me/218910000002?text=science",
            },
        ]

        rows = _late_mark_rows()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["count"], 2)
        self.assertEqual(rows[0]["link"], "https://wa.me/218910000001?text=math")
        self.assertEqual(
            rows[0]["links"],
            [
                {"url": "https://wa.me/218910000001?text=math", "subject": "الرياضيات"},
                {"url": "https://wa.me/218910000002?text=science", "subject": "العلوم"},
            ],
        )


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


def _sum_rows(rows):
    total = Decimal("0.000")
    for row in rows:
        total += row["total"]
    return total


class DashboardReportTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("dash-admin", "dash-admin@example.com", "pass", role=User.Role.ADMIN)
        self.finance = User.objects.create_user("dash-fin", "dash-fin@example.com", "pass", role=User.Role.FINANCE)
        self.registrar = User.objects.create_user("dash-reg", "dash-reg@example.com", "pass", role=User.Role.REGISTRAR)
        self.teacher = User.objects.create_user("dash-teacher", "dash-teacher@example.com", "pass", role=User.Role.TEACHER)
        self.guardian = User.objects.create_user(
            "dash-guard", "dash-guard@example.com", "pass", role=User.Role.GUARDIAN
        )
        _role("admin")
        self.year = AcademicYear.objects.create(name="2040-2041", start_year=2040)
        self.old_year = AcademicYear.objects.create(name="2038-2039", start_year=2038)
        self.family = Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name="التقرير",
            mother_name="فاطمة",
            father_phone="0913222222",
            address="طرابلس",
        )
        self.today = school_today()
        self.school_class = Student.school_class.field.related_model.objects.get(legacy_code="nursery")

    def _student(self, name, seat, year=None, national_id="", family=None):
        year = year or self.year
        return Student.objects.create(
            given_name=name,
            father_name="أحمد",
            grandfather_name="علي",
            family_name="التقرير",
            mother_name="فاطمة",
            father_phone="0913222222",
            mother_phone="0923222222",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            gender=Student.Gender.MALE,
            birth_date=date(2018, 5, 5),
            grade=self.school_class.legacy_code,
            registration_year=year.start_year,
            annual_fee=Decimal("0.000"),
            school_class=self.school_class,
            seat_number=seat,
            family=family or self.family,
            status=Student.Status.ACTIVE,
            national_id=national_id,
            health_details="HEALTH-NOTE-EXCLUDE",
        )

    def _lined_installment(self, student, amount, due, year=None):
        year = year or self.year
        family = student.family
        fee_type = FeeType.objects.create(name=f"رسم {student.given_name}", pricing_mode=FeeType.Mode.FLAT)
        item = FeeItem.objects.create(
            academic_year=year,
            fee_type=fee_type,
            name=fee_type.name,
            amount=Decimal(amount),
        )
        invoice, _created = Invoice.objects.get_or_create(
            student=student,
            academic_year=year,
            defaults={"family": family},
        )
        line = InvoiceLine.objects.create(
            invoice=invoice,
            fee_item=item,
            description=fee_type.name,
            base_amount=Decimal(amount),
            discount_amount=Decimal("0.000"),
            final_amount=Decimal(amount),
        )
        return Installment.objects.create(
            invoice=invoice,
            line=line,
            sequence=invoice.installments.count() + 1,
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
            data.pop("payment_date", self.today),
            data,
            None,
        )

    def test_collection_groups_reconcile_with_income(self):
        student = self._student("سالم", "D-1")
        self._lined_installment(student, "100.000", self.today - timedelta(days=2))
        self._pay("120.000")
        cancelled_student = self._student("ملغى", "D-2")
        self._lined_installment(cancelled_student, "40.000", self.today - timedelta(days=2))
        cancelled = self._pay("40.000")
        cancel_payment(self.admin, cancelled, "تجربة إلغاء", None)
        cheque_student = self._student("صك", "D-3")
        self._lined_installment(cheque_student, "55.000", self.today - timedelta(days=2))
        self._pay(
            "55.000",
            method="cheque",
            cheque_number="901",
            cheque_bank="الجمهورية",
            cheque_date=self.today,
        )
        summary = treasury_summary(self.today)
        self.assertEqual(summary["income_total"], Decimal("120.000"))
        self.assertEqual(_sum_rows(summary["income_by_class"]), summary["income_total"])
        self.assertEqual(_sum_rows(summary["income_by_fee_type"]), summary["income_total"])
        class_loose = next(row for row in summary["income_by_class"] if row["name"] == UNALLOCATED)
        fee_loose = next(row for row in summary["income_by_fee_type"] if row["name"] == UNALLOCATED)
        self.assertEqual(class_loose["total"], Decimal("20.000"))
        self.assertEqual(fee_loose["total"], Decimal("20.000"))
        self.assertEqual(
            next(row["total"] for row in summary["income_by_class"] if row["name"] == self.school_class.name),
            Decimal("100.000"),
        )
        self.assertTrue(any(row["name"].startswith("رسم") for row in summary["income_by_fee_type"]))
        self.assertEqual(summary["pending_cheques"], Decimal("55.000"))

    def test_unclosed_days_start_at_the_opening_balance(self):
        self.assertIsNone(unclosed_school_days(self.today))
        self.client.force_login(self.finance)
        finance_home = self.client.get(reverse("accounts:welcome"), **HOST)
        self.assertContains(finance_home, "حدّد الرصيد الافتتاحي ليبدأ عدّ الأيام غير المقفلة.")

    def test_unclosed_days_follow_opening_and_skip_closed_days(self):
        _role("admin")
        set_opening_balance(self.admin, "cash", "0.000", self.today, None)
        self.assertEqual(unclosed_school_days(self.today), [])
        self.client.force_login(self.finance)
        finance_home = self.client.get(reverse("accounts:welcome"), **HOST)
        self.assertNotContains(finance_home, "حدّد الرصيد الافتتاحي ليبدأ عدّ الأيام غير المقفلة.")
        self.assertContains(finance_home, "أيام غير مقفلة")

    def test_unclosed_days_never_precede_the_opening(self):
        start = self.today - timedelta(days=14)
        _role("admin")
        set_opening_balance(self.admin, "cash", "0.000", start, None)
        days = unclosed_school_days(self.today)
        self.assertTrue(all(day >= start for day in days))
        self.assertNotIn(self.today, days)
        before = start - timedelta(days=1)
        while not is_school_day(before):
            before -= timedelta(days=1)
        self.assertNotIn(before, days)
        self.assertTrue(all(is_school_day(day) for day in days))
        if is_school_day(start):
            self.assertIn(start, days)
        closed = next(day for day in days)
        close_day(self.admin, closed, expected_cash(closed), "", None)
        self.assertNotIn(closed, unclosed_school_days(self.today))

    def test_dashboard_matches_source_functions(self):
        older = self._student("قديم", "D-4", year=self.old_year)
        younger = self._student("صغير", "D-5")
        self._lined_installment(older, "70.000", self.today - timedelta(days=400), year=self.old_year)
        self._lined_installment(younger, "30.000", self.today - timedelta(days=10))
        self._lined_installment(younger, "25.000", self.today - timedelta(days=100))
        balance = family_balance(self.family, self.today)
        figures = family_figures(self.today)
        self.assertEqual(len(figures["rows"]), 1)
        self.assertEqual(figures["total"], balance.overdue_amount)
        self.assertEqual(figures["total"], Decimal("125.000"))
        self.assertEqual(figures["rows"][0]["bucket"], "90+")
        samples = (
            ("قريب", 10, "12.000", "1-30"),
            ("متوسط", 45, "18.000", "31-60"),
            ("بعيد", 75, "22.000", "61-90"),
        )
        for index, (name, days_ago, amount, bucket) in enumerate(samples, start=1):
            sample_family = Family.objects.create(
                father_name=name,
                grandfather_name="علي",
                family_name="الشريحة",
                mother_name="فاطمة",
                father_phone=f"091330000{index}",
                address="طرابلس",
            )
            sample_student = self._student(name, f"B-{index}", family=sample_family)
            self._lined_installment(sample_student, amount, self.today - timedelta(days=days_ago))
        sampled = family_figures(self.today)
        for name, _days_ago, amount, bucket in samples:
            row = next(item for item in sampled["rows"] if item["name"].startswith(name))
            self.assertEqual(row["bucket"], bucket)
            self.assertEqual(row["overdue"], Decimal(amount))
        cheque = self._pay(
            "15.000",
            method="cheque",
            cheque_number="902",
            cheque_bank="الجمهورية",
            cheque_date=self.today,
        )
        self.assertEqual(cheque.cheque_status, Payment.ChequeStatus.RECEIVED)
        balance = family_balance(self.family, self.today)
        summary = treasury_summary(self.today)
        LoginLock.objects.create(
            kind=LoginLock.Kind.ACCOUNT,
            key="hidden-lock-key@example.com",
            failures=LOCK_AFTER,
            locked_until=timezone.now() + timedelta(minutes=10),
        )
        self.client.force_login(self.admin)
        with CaptureQueriesContext(connection) as captured:
            home = self.client.get(reverse("accounts:welcome"), **HOST)
        self.assertEqual(home.status_code, 200)
        self.assertLess(len(captured), 500, f"queries={len(captured)}")
        self.assertContains(home, localize(summary["income_total"]))
        self.assertContains(home, localize(family_figures(self.today)["total"]))
        self.assertContains(home, localize(balance.pending_cheques))
        self.assertNotContains(home, "hidden-lock-key@example.com")
        self.assertNotContains(home, "الأرقام من رصيد العائلة وملخص الصندوق وملخص الحضور.")
        _role("admin")
        saved = self.client.post(
            reverse("accounts:welcome"),
            {"action": "attention", "amount": "20.000"},
            **HOST,
        )
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(SchoolSetting.objects.get(key=ATTENTION_KEY).value, "20.000")

    def test_roles_and_exports(self):
        marked = self._student("حاضر", "D-6", national_id="NID-EXCLUDE-991")
        other = self._student("بلاعلامة", "D-7")
        self.assertEqual(other.status, Student.Status.ACTIVE)
        AttendanceMark.objects.create(
            student=marked,
            day=self.today,
            status=AttendanceMark.Status.ABSENT,
        )
        AbsenceNotice.objects.create(student=marked, day=self.today, notified_at=timezone.now())
        self.client.force_login(self.finance)
        finance_home = self.client.get(reverse("accounts:welcome"), **HOST)
        self.assertContains(finance_home, "لوحة الحسابات")
        self.assertNotContains(finance_home, "/students/")
        self.assertNotContains(finance_home, "غياب")
        self.assertEqual(self.client.get(reverse("accounts:attendance_reports"), **HOST).status_code, 403)
        self.assertEqual(self.client.get(reverse("academics:report_students"), **HOST).status_code, 403)
        self.client.force_login(self.registrar)
        registrar_home = self.client.get(reverse("accounts:welcome"), **HOST)
        self.assertContains(registrar_home, "الحضور")
        self.assertNotContains(registrar_home, "د.ل")
        if is_school_day(self.today):
            self.assertContains(registrar_home, "تم الإبلاغ")
            self.assertContains(registrar_home, marked.full_name)
            self.assertNotContains(registrar_home, "لم يُبلَّغ")
        self.assertEqual(self.client.get(reverse("accounts:attendance_reports"), **HOST).status_code, 200)
        self.assertEqual(self.client.get(reverse("academics:report_collections"), **HOST).status_code, 403)
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(reverse("academics:reports_center"), **HOST).status_code, 403)
        self.client.force_login(self.guardian)
        self.assertEqual(self.client.get(reverse("academics:reports_center"), **HOST).status_code, 403)
        self.client.force_login(self.admin)
        _role("admin")
        exported = self.client.get(reverse("academics:report_students") + "?format=csv", **HOST)
        self.assertEqual(exported["Content-Type"], "text/csv; charset=utf-8")
        self.assertEqual(exported.content[:3], b"\xef\xbb\xbf")
        self.assertNotIn("NID-EXCLUDE-991", exported.content.decode("utf-8"))
        self.assertNotIn("HEALTH-NOTE-EXCLUDE", exported.content.decode("utf-8"))
        self.assertNotIn("ذكر", exported.content.decode("utf-8"))
        pdf = self.client.get(reverse("academics:report_students") + "?format=pdf", **HOST)
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertNotIn("NID-EXCLUDE-991".encode("utf-8"), pdf.content)

    def test_financial_cards_and_report_tabs_are_role_scoped(self):
        student = self._student("نطاق", "D-11")
        self._lined_installment(student, "40.000", self.today - timedelta(days=10))
        self._pay("10.000")

        self.client.force_login(self.finance)
        payments = self.client.get(reverse("finance:payments"), **HOST)
        self.assertContains(payments, "إجمالي المقبوضات")
        self.assertNotContains(payments, "إجمالي المتأخرات")
        self.assertNotContains(payments, "نسبة التحصيل")
        self.assertContains(payments, "/reports/center/")
        self.assertNotContains(payments, "/fees/expenses/")
        self.assertEqual(self.client.get(reverse("academics:report_collections"), **HOST).status_code, 200)
        self.assertEqual(self.client.get(reverse("academics:report_students"), **HOST).status_code, 403)
        self.assertEqual(self.client.get(reverse("academics:report_staff"), **HOST).status_code, 403)
        self.assertEqual(self.client.get(reverse("finance:expenses"), **HOST).status_code, 403)

        self.client.force_login(self.registrar)
        students = self.client.get(reverse("academics:report_students"), **HOST)
        self.assertEqual(students.status_code, 200)
        self.assertContains(students, "/reports/center/")
        self.assertNotContains(students, "/fees/expenses/")
        self.assertNotContains(students, "إجمالي المتأخرات")
        self.assertNotContains(students, "نسبة التحصيل")
        self.assertEqual(self.client.get(reverse("academics:report_collections"), **HOST).status_code, 403)
        self.assertEqual(self.client.get(reverse("academics:report_staff"), **HOST).status_code, 403)

        self.client.force_login(self.teacher)
        teacher_home = self.client.get(reverse("accounts:welcome"), **HOST)
        self.assertNotContains(teacher_home, "/reports/center/")
        self.assertNotContains(teacher_home, "/fees/expenses/")

        self.client.force_login(self.admin)
        admin_payments = self.client.get(reverse("finance:payments"), **HOST)
        self.assertContains(admin_payments, "إجمالي المتبقي للتحصيل")
        self.assertNotContains(admin_payments, "نسبة التحصيل")
        self.assertContains(admin_payments, "/fees/management/")
        self.assertEqual(self.client.get(reverse("academics:report_staff"), **HOST).status_code, 200)

    def test_payments_total_stays_on_treasury_figure(self):
        student = self._student("دفعة", "D-8")
        self._lined_installment(student, "80.000", self.today)
        self._pay("80.000")
        extra = self._student("ملغاة", "D-9")
        self._lined_installment(extra, "10.000", self.today)
        cancelled = self._pay("10.000")
        cancel_payment(self.admin, cancelled, "لا تُحسب", None)
        start = self.today.replace(day=1)
        summary = treasury_summary((start, self.today))
        self.client.force_login(self.finance)
        page = self.client.get(
            reverse("academics:report_collections") + f"?start={start}&end={self.today}",
            **HOST,
        )
        self.assertContains(page, localize(summary["income_total"]))
        self.assertNotEqual(summary["income_total"], Decimal("10.000"))

    def test_student_report_paginates_and_export_keeps_every_row(self):
        for index in range(26):
            self._student(f"سجل{index:02d}", f"S-{index}")
        self.client.force_login(self.registrar)
        first = self.client.get(reverse("academics:report_students"), **HOST)
        second = self.client.get(reverse("academics:report_students") + "?page=2", **HOST)
        self.assertContains(first, "عدد الصفوف: 26")
        self.assertContains(second, "2 / 2")
        exported = self.client.get(reverse("academics:report_students") + "?format=csv", **HOST)
        text = exported.content.decode("utf-8")
        self.assertIn("سجل00", text)
        self.assertIn("سجل25", text)

    def test_report_center_search_covers_every_tab(self):
        student = self._student("بحثية", "SEAT-777", national_id="1199000011")
        self._lined_installment(student, "50.000", self.today)
        payment = self._pay("50.000")
        receipt_number = payment.receipt.number
        self.teacher.first_name = "معلممميز"
        self.teacher.last_name = "الفريد"
        self.teacher.phone = "0915550101"
        self.teacher.save()
        self.client.force_login(self.admin)

        by_seat = self.client.get(reverse("academics:report_students") + "?q=SEAT-777", **HOST)
        self.assertContains(by_seat, "بحثية")
        by_national = self.client.get(reverse("academics:report_students") + "?q=1199000011", **HOST)
        self.assertContains(by_national, "بحثية")
        by_parent_phone = self.client.get(reverse("academics:report_students") + "?q=0913222222", **HOST)
        self.assertContains(by_parent_phone, "بحثية")
        no_student = self.client.get(reverse("academics:report_students") + "?q=ZZZ-NOPE", **HOST)
        self.assertNotContains(no_student, "بحثية")

        period = f"start={self.today.replace(day=1)}&end={self.today}"
        by_receipt = self.client.get(reverse("academics:report_collections") + f"?q={receipt_number}&{period}", **HOST)
        self.assertContains(by_receipt, receipt_number)
        by_family = self.client.get(reverse("academics:report_collections") + f"?q=التقرير&{period}", **HOST)
        self.assertContains(by_family, receipt_number)
        no_receipt = self.client.get(reverse("academics:report_collections") + f"?q=NO-RECEIPT&{period}", **HOST)
        self.assertNotContains(no_receipt, receipt_number)

        by_staff_name = self.client.get(reverse("academics:report_staff") + "?q=معلممميز", **HOST)
        self.assertContains(by_staff_name, "معلممميز")
        by_staff_phone = self.client.get(reverse("academics:report_staff") + "?q=0915550101", **HOST)
        self.assertContains(by_staff_phone, "معلممميز")
        by_staff_role = self.client.get(reverse("academics:report_staff") + "?q=موظف مالية", **HOST)
        self.assertContains(by_staff_role, self.finance.username)
        no_staff = self.client.get(reverse("academics:report_staff") + "?q=لا-يوجد-أحد", **HOST)
        self.assertNotContains(no_staff, "معلممميز")
