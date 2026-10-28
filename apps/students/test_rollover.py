"""إغلاق السنة: القيد هو التاريخ، والمؤشر يتبعه، والإيصال من سنة التسجيل."""

from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import RequestFactory, TestCase
from django.urls import reverse

from apps.academics.models import AcademicYear, AuditLog, ClassSection, ClassStep, Holiday, SchoolClass, SchoolSetting
from apps.academics.profile import school_today
from apps.accounts.models import GuardianProfile, User
from apps.finance.balances import family_balance
from apps.finance.billing import CURRENT_YEAR_KEY, generate_invoices
from apps.finance.models import FeeItem, FeeType, Installment, Invoice, InvoiceLine, Payment, Receipt, ReceiptCounter
from apps.finance.payments import record_payment
from apps.students.attendance import roster
from apps.students.enrollment import (
    CONFIRM_PHRASE,
    RolloverError,
    apply_bulk,
    apply_pointer,
    backfill_enrollments,
    confirm_rollover,
    decision_counts,
    ensure_decisions,
    open_draft,
    open_enrollment,
    pointer_mismatches,
    save_class_sequence,
    save_decisions,
    undo_rollover,
)
from apps.students.models import AttendanceMark, Enrollment, Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


def _span(today):
    start_year = today.year if today.month >= 9 else today.year - 1
    start = date(start_year, 9, 1)
    end = date(start_year + 1, 6, 30)
    if not start <= today <= end:
        start = date(today.year, 1, 1)
        end = date(today.year, 12, 31)
    nxt = date(end.year, 9, 1)
    if nxt <= end:
        nxt = date(end.year + 1, 9, 1)
    return start, end, nxt, date(nxt.year + 1, 6, 30)


class RolloverTests(TestCase):
    def setUp(self):
        self.today = school_today()
        self.span_start, self.span_end, self.next_start, self.next_end = _span(self.today)
        self.later_start = date(self.next_end.year, 9, 1)
        if self.later_start <= self.next_end:
            self.later_start = date(self.next_end.year + 1, 9, 1)
        self.later_end = date(self.later_start.year + 1, 6, 30)
        self.admin = User.objects.create_user("roll-admin", "roll-admin@example.com", "pass", role=User.Role.ADMIN)
        self.registrar = User.objects.create_user(
            "roll-registrar", "roll-registrar@example.com", "pass", role=User.Role.REGISTRAR
        )
        self.finance = User.objects.create_user("roll-finance", "roll-finance@example.com", "pass", role=User.Role.FINANCE)
        self.teacher = User.objects.create_user("roll-teacher", "roll-teacher@example.com", "pass", role=User.Role.TEACHER)
        self.guardian = User.objects.create_user(
            "roll-guardian", "roll-guardian@example.com", "pass", role=User.Role.GUARDIAN
        )
        _role("admin")
        self.source = AcademicYear.objects.create(
            name="إغلاق-المصدر",
            start_year=self.span_start.year,
            start_date=self.span_start,
            end_date=self.span_end,
        )
        SchoolSetting.objects.update_or_create(key=CURRENT_YEAR_KEY, defaults={"value": str(self.source.pk)})
        self.nursery = SchoolClass.objects.get(legacy_code="nursery")
        self.pre_kg = SchoolClass.objects.get(legacy_code="pre_kg")
        self.kg1 = SchoolClass.objects.get(legacy_code="kg1")
        self.kg2 = SchoolClass.objects.get(legacy_code="kg2")
        self.g1 = SchoolClass.objects.get(legacy_code="g1")
        self.g2 = SchoolClass.objects.get(legacy_code="g2")
        self.g3 = SchoolClass.objects.get(legacy_code="g3")
        self.s3 = SchoolClass.objects.get(legacy_code="s3")
        if not ClassStep.objects.filter(school_class=self.s3).exists():
            import importlib

            from django.apps import apps

            importlib.import_module("apps.academics.migrations.0008_year_rollover").seed_steps(apps, None)
        final = ClassStep.objects.get(school_class=self.s3)
        final.is_final = True
        final.save(update_fields=["is_final"])
        self.old_section = ClassSection.objects.create(
            year=self.source, school_class=self.g1, name="قديمة", grade="g1"
        )
        Holiday.objects.create(name="عطلة منسوخة", start_date=date(self.span_start.year, 12, 20), end_date=date(self.span_start.year, 12, 21))
        self.fee_type = FeeType.objects.create(
            name="رسوم إغلاق السنة",
            pricing_mode=FeeType.Mode.PER_CLASS,
            is_optional=False,
            applies_sibling_discount=True,
            follows_installment_plan=False,
        )
        due = date(self.span_start.year, 11, 15)
        for klass, amount in ((self.pre_kg, "100.000"), (self.kg1, "80.000"), (self.s3, "50.000"), (self.g2, "70.000")):
            FeeItem.objects.create(
                academic_year=self.source,
                fee_type=self.fee_type,
                school_class=klass,
                name=f"رسم {klass.name}",
                amount=Decimal(amount),
                due_date=due,
            )
        self.arrears_family = self._family("عمر", "0916100001")
        self.other_family = self._family("سالم", "0916100002")
        self.sibling_family = self._family("كريم", "0916100003")
        GuardianProfile.objects.create(
            user=self.guardian,
            family=self.arrears_family,
            full_name="ولي المتأخر",
            relation=GuardianProfile.Relation.FATHER,
        )
        self.arrears = self._student("ليلى", self.arrears_family, self.g1, self.old_section)
        self.repeat = self._student("هدى", self.other_family, self.nursery, None)
        self.leave = self._student("خالد", self.other_family, self.kg2, None)
        self.blank = self._student("بلا", self.other_family, None, None)
        self.sib_a = self._student("يوسف", self.sibling_family, self.nursery, None)
        self.sib_b = self._student("سارة", self.sibling_family, self.pre_kg, None)
        self.sib_c = self._student("منى", self.sibling_family, self.s3, None)
        self.old_invoice = Invoice.objects.create(
            student=self.arrears, family=self.arrears_family, academic_year=self.source
        )
        self.old_installment = Installment.objects.create(
            invoice=self.old_invoice,
            sequence=1,
            due_date=self.today + timedelta(days=40),
            amount=Decimal("40.000"),
        )
        self.mark = AttendanceMark.objects.create(
            student=self.arrears,
            day=self.today,
            status=AttendanceMark.Status.ABSENT,
            recorded_by=self.admin,
        )

    def _family(self, father, phone):
        return Family.objects.create(
            father_name=father,
            grandfather_name="علي",
            family_name="الإغلاق",
            mother_name="فاطمة",
            father_phone=phone,
            address="طرابلس",
        )

    def _student(self, name, family, school_class, section):
        return Student.objects.create(
            given_name=name,
            father_name=family.father_name,
            grandfather_name="علي",
            family_name="الإغلاق",
            mother_name="فاطمة",
            father_phone=family.father_phone,
            mother_phone="",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            gender=Student.Gender.FEMALE,
            birth_date=date(2016, 1, 2),
            grade=school_class.legacy_code if school_class is not None else Student.Grade.NURSERY,
            registration_year=self.source.start_year,
            annual_fee=Decimal("0.000"),
            school_class=school_class,
            section=section,
            family=family,
            status=Student.Status.ACTIVE,
        )

    def _request(self):
        request = RequestFactory().post("/students/rollover/")
        request.user = self.admin
        request.META["REMOTE_ADDR"] = "127.0.0.1"
        return request

    def _open(self, name, start, end):
        self.client.force_login(self.admin)
        opened = self.client.post(
            reverse("students:year_rollover_open"),
            {"name": name, "start": start.isoformat(), "end": end.isoformat()},
            **HOST,
        )
        self.assertRedirects(opened, reverse("students:year_rollover"), fetch_redirect_response=False)
        _role("admin")
        return open_draft()

    def _post_decisions(self, overrides=None, reasons=None):
        overrides = overrides or {}
        reasons = reasons or {}
        draft = open_draft()
        ensure_decisions(draft)
        payload = {}
        for row in draft.decisions.select_related("student"):
            decision = overrides.get(row.student_id, row.decision)
            payload[f"decision-{row.pk}"] = decision
            if decision == "promote" and row.target_class_id:
                payload[f"class-{row.pk}"] = str(row.target_class_id)
            if decision == "repeat" and row.student.school_class_id:
                payload[f"class-{row.pk}"] = str(row.student.school_class_id)
            reason = reasons.get(row.student_id)
            if reason:
                payload[f"reason-{row.pk}"] = reason
        self.client.force_login(self.admin)
        saved = self.client.post(reverse("students:year_rollover_promote"), payload, **HOST)
        self.assertRedirects(saved, reverse("students:year_rollover_promote"), fetch_redirect_response=False)
        _role("admin")

    def _standard_overrides(self):
        return {
            self.repeat.pk: "repeat",
            self.leave.pk: "not_returning",
            self.blank.pk: "not_returning",
        }

    def test_pointer_matches_enrollment_or_the_command_reports_it(self):
        Enrollment.objects.filter(student=self.repeat).delete()
        self.repeat._skip_enrollment_sync = True
        self.repeat.save()
        self.assertIsNone(open_enrollment(self.repeat, self.source))
        self.assertEqual(backfill_enrollments(), 1)
        self.assertEqual(open_enrollment(self.repeat, self.source).school_class, self.nursery)

        self.repeat.school_class = self.g3
        self.repeat.save()
        self.repeat.refresh_from_db()
        self.assertEqual(open_enrollment(self.repeat, self.source).school_class, self.g3)
        self.assertEqual(pointer_mismatches(), [])

        row = open_enrollment(self.repeat, self.source)
        row.school_class = self.nursery
        row.save(update_fields=["school_class"])
        apply_pointer(self.repeat, row)
        self.repeat.refresh_from_db()
        self.assertEqual(self.repeat.school_class, self.nursery)
        self.assertEqual(pointer_mismatches(), [])

        with patch("apps.students.enrollment.sync_enrollment_from_student", side_effect=RuntimeError("sync failed")):
            with self.assertRaises(RuntimeError):
                self.repeat.school_class = self.g3
                self.repeat.save()
        self.repeat.refresh_from_db()
        self.assertEqual(self.repeat.school_class, self.nursery)
        self.assertEqual(open_enrollment(self.repeat, self.source).school_class, self.nursery)

        self.repeat.school_class = self.g3
        self.repeat._skip_enrollment_sync = True
        self.repeat.save()
        mismatched = pointer_mismatches()
        self.assertIn(self.repeat, mismatched)
        output = StringIO()
        call_command("check_enrollment_pointers", stdout=output)
        self.assertIn(self.repeat.number, output.getvalue())
        self.repeat.school_class = self.nursery
        self.repeat.save()
        clean = StringIO()
        call_command("check_enrollment_pointers", stdout=clean)
        self.assertIn("المؤشر يطابق قيد السنة الحالية.", clean.getvalue())

    def test_rollover_history_arrears_invoices_receipts_and_correction(self):
        balance = family_balance(self.arrears_family)
        self.assertEqual(balance.overdue_amount, Decimal("0.000"))
        self.assertEqual(balance.remaining, Decimal("40.000"))
        draft = self._open("إغلاق-الهدف", self.next_start, self.next_end)
        copied = self.client.post(reverse("students:year_rollover_copy"), **HOST)
        self.assertRedirects(copied, reverse("students:year_rollover"), fetch_redirect_response=False)
        _role("admin")
        target = draft.target_year
        self.assertTrue(FeeItem.objects.filter(academic_year=target, school_class=self.pre_kg, amount=Decimal("100.000")).exists())
        self.assertTrue(
            Holiday.objects.filter(name="عطلة منسوخة", start_date=date(self.span_start.year + 1, 12, 20)).exists()
        )
        screen = self.client.get(reverse("students:year_rollover_promote"), **HOST)
        self.assertContains(screen, "إغلاق-المصدر")
        self.assertContains(screen, "تنبيه فقط")
        body = screen.content.decode()
        self.assertTrue("40.000" in body or "40,000" in body)
        prior = record_payment(
            self.admin,
            self.arrears_family,
            self.source,
            Decimal("5.000"),
            Payment.Method.CASH,
            self.today,
            {"installment_id": self.old_installment.pk},
            self._request(),
        )
        self.assertEqual(prior.academic_year, self.source)
        self.assertEqual(prior.receipt.sequence, 1)
        self.assertIn(str(self.source.start_year), prior.receipt.number)

        blocked = self.client.post(reverse("students:year_rollover_confirm"), {"phrase": "لا"}, **HOST)
        self.assertContains(blocked, "اكتب عبارة التأكيد كما هي.")
        partial = self._standard_overrides()
        partial.pop(self.blank.pk)
        self._post_decisions(partial)
        premature = self.client.post(reverse("students:year_rollover_confirm"), {"phrase": CONFIRM_PHRASE}, **HOST)
        self.assertContains(premature, "حدّد قرار")
        self._post_decisions(self._standard_overrides())
        counts = decision_counts(open_draft())
        self.assertEqual(counts["promote"], 3)
        self.assertEqual(counts["repeat"], 1)
        self.assertEqual(counts["graduate"], 1)
        self.assertEqual(counts["not_returning"], 2)

        policy = self.client.post(reverse("students:year_rollover_sequence"), {"policy": "block"}, **HOST)
        self.assertRedirects(policy, reverse("students:year_rollover"), fetch_redirect_response=False)
        refused = self.client.post(reverse("students:year_rollover_confirm"), {"phrase": CONFIRM_PHRASE}, **HOST)
        self.assertContains(refused, "متبقي سنوات سابقة يمنع إعادة قيد")
        self._post_decisions(self._standard_overrides(), {self.arrears.pk: "تجاوز متبقي السنة السابقة"})
        confirmed = self.client.post(reverse("students:year_rollover_confirm"), {"phrase": CONFIRM_PHRASE}, **HOST)
        self.assertRedirects(confirmed, reverse("students:year_rollover_invoices"), fetch_redirect_response=False)
        _role("admin")

        self.arrears.refresh_from_db()
        self.repeat.refresh_from_db()
        self.leave.refresh_from_db()
        self.sib_c.refresh_from_db()
        self.assertEqual(self.arrears.school_class, self.g2)
        self.assertEqual(self.arrears.status, Student.Status.ACTIVE)
        self.assertEqual(self.repeat.school_class, self.nursery)
        self.assertEqual(self.leave.status, Student.Status.ARCHIVED)
        self.assertEqual(self.sib_c.status, Student.Status.GRADUATED)
        self.assertEqual(self.sib_c.school_class, self.s3)
        old = open_enrollment(self.arrears, self.source)
        self.assertEqual(old.school_class, self.g1)
        self.assertEqual(old.section, self.old_section)
        self.assertEqual(old.status, Enrollment.Status.ACTIVE)
        new = open_enrollment(self.arrears, target)
        self.assertEqual(new.school_class, self.g2)
        self.assertEqual(new.status, Enrollment.Status.ACTIVE)
        self.assertEqual(open_enrollment(self.sib_c, target).status, Enrollment.Status.GRADUATED)
        self.assertEqual(SchoolSetting.objects.get(key=CURRENT_YEAR_KEY).value, str(target.pk))
        self.old_installment.refresh_from_db()
        self.assertEqual(self.old_installment.amount, Decimal("40.000"))
        self.assertEqual(self.old_invoice.academic_year, self.source)
        self.mark.refresh_from_db()
        self.assertEqual(self.mark.day, self.today)
        self.assertEqual(self.mark.status, AttendanceMark.Status.ABSENT)
        self.assertEqual(pointer_mismatches(), [])

        detail = self.client.get(reverse("students:detail", args=[self.arrears.pk]), **HOST)
        self.assertContains(detail, "إغلاق-المصدر")
        self.assertContains(detail, "إغلاق-الهدف")
        self.assertContains(detail, "فصل أول")
        self.assertContains(detail, "فصل ثاني")
        old_page = self.client.get(reverse("finance:invoice", args=[self.old_invoice.pk]), **HOST)
        self.assertContains(old_page, "فصل أول")
        report = self.client.get(
            reverse("academics:report_attendance") + f"?month={self.today.strftime('%Y-%m')}",
            **HOST,
        )
        self.assertContains(report, "قديمة")
        listed, _sections = roster(self.g2, None)
        self.assertIn(self.arrears.pk, list(listed.values_list("pk", flat=True)))
        self.assertFalse(Student.objects.filter(pk=self.arrears.pk, school_class=self.g1).exists())
        self.client.force_login(self.guardian)
        parent = self.client.get("/parents/", **HOST)
        self.assertContains(parent, "فصل ثاني")
        self.assertNotContains(parent, "فصل أول")
        self.client.force_login(self.admin)
        _role("admin")

        first = record_payment(
            self.admin,
            self.arrears_family,
            self.source,
            Decimal("5.000"),
            Payment.Method.CASH,
            self.today,
            {"installment_id": self.old_installment.pk},
            self._request(),
        )
        self.assertEqual(first.academic_year, target)
        self.assertEqual(first.receipt.academic_year, target)
        self.assertEqual(first.receipt.sequence, 1)
        self.assertIn(str(target.start_year), first.receipt.number)
        self.assertEqual(first.allocations.get(is_reversal=False).installment.invoice.academic_year, self.source)

        _role("admin")
        generate_invoices([self.sib_a, self.sib_b, self.sib_c], target, None, "فواتير السنة الجديدة", self._request())
        again = generate_invoices([self.sib_a, self.sib_b, self.sib_c], target, None, "فواتير السنة الجديدة", self._request())
        self.assertEqual(again, "")
        self.assertEqual(Invoice.objects.filter(student=self.sib_a, academic_year=target).count(), 1)
        self.assertFalse(Invoice.objects.filter(student=self.sib_c, academic_year=target).exists())
        elder = InvoiceLine.objects.get(invoice__student=self.sib_a, invoice__academic_year=target)
        younger = InvoiceLine.objects.get(invoice__student=self.sib_b, invoice__academic_year=target)
        self.assertEqual(elder.base_amount, Decimal("100.000"))
        self.assertEqual(elder.final_amount, Decimal("80.000"))
        self.assertEqual(younger.final_amount, Decimal("80.000"))
        self.assertFalse(Invoice.objects.filter(student=self.arrears, academic_year=self.source).exclude(pk=self.old_invoice.pk).exists())

        generate_invoices([self.arrears], target, None, "فواتير السنة الجديدة", self._request())
        fresh = InvoiceLine.objects.get(invoice__student=self.arrears, invoice__academic_year=target)
        self.assertEqual(fresh.final_amount, Decimal("70.000"))
        posted = self.client.post(reverse("students:year_rollover_invoices"), **HOST)
        self.assertRedirects(posted, reverse("students:year_rollover_invoices"), fetch_redirect_response=False)
        self.assertEqual(Invoice.objects.filter(student=self.sib_a, academic_year=target).count(), 1)

        bare = self.client.post(
            reverse("students:year_rollover_correct", args=[new.pk]),
            {"school_class": self.g3.pk, "reason": ""},
            **HOST,
        )
        self.assertContains(bare, "تصحيح الصف يحتاج سببًا.")
        self.assertEqual(fresh.final_amount, Decimal("70.000"))
        corrected = self.client.post(
            reverse("students:year_rollover_correct", args=[new.pk]),
            {"school_class": self.g3.pk, "reason": "نقل بعد التأكيد"},
            **HOST,
        )
        self.assertContains(corrected, "تغيّر الصف في القيد. الفاتورة لم تُمس. أعد الاحتساب من شاشة الفاتورة إن لزم فرق السعر.")
        self.assertContains(corrected, reverse("finance:invoice", args=[fresh.invoice_id]))
        fresh.refresh_from_db()
        self.assertEqual(fresh.final_amount, Decimal("70.000"))
        self.arrears.refresh_from_db()
        self.assertEqual(self.arrears.school_class, self.g3)
        self.assertEqual(open_enrollment(self.arrears, target).school_class, self.g3)
        self.assertEqual(open_enrollment(self.arrears, self.source).school_class, self.g1)
        audit = AuditLog.objects.filter(action="correct_enrollment").order_by("-id").first()
        self.assertIn("نقل بعد التأكيد", str(audit.new_value))

        second = record_payment(
            self.admin,
            self.arrears_family,
            self.source,
            Decimal("5.000"),
            Payment.Method.CASH,
            self.today,
            {"installment_id": self.old_installment.pk},
            self._request(),
        )
        self.assertEqual(second.receipt.academic_year, target)
        self.assertEqual(second.receipt.sequence, 2)
        self.assertEqual(second.allocations.get(is_reversal=False).installment.invoice.academic_year, self.source)
        self.assertNotEqual(prior.receipt.number, first.receipt.number)
        self.assertNotEqual(first.receipt.number, second.receipt.number)
        self.assertEqual(
            list(Receipt.objects.filter(academic_year=target).order_by("sequence").values_list("sequence", flat=True)),
            [1, 2],
        )
        self.assertEqual(
            list(Receipt.objects.filter(academic_year=self.source).order_by("sequence").values_list("sequence", flat=True)),
            [1],
        )
        self.assertEqual(ReceiptCounter.objects.get(academic_year=target).last_value, 2)
        self.assertEqual(ReceiptCounter.objects.get(academic_year=self.source).last_value, 1)

    def test_undo_allowed_until_the_new_year_has_records(self):
        draft = self._open("إغلاق-الهدف", self.next_start, self.next_end)
        copied = self.client.post(reverse("students:year_rollover_copy"), **HOST)
        self.assertRedirects(copied, reverse("students:year_rollover"), fetch_redirect_response=False)
        self._post_decisions(self._standard_overrides())
        confirmed = self.client.post(reverse("students:year_rollover_confirm"), {"phrase": CONFIRM_PHRASE}, **HOST)
        self.assertRedirects(confirmed, reverse("students:year_rollover_invoices"), fetch_redirect_response=False)
        _role("admin")
        target = draft.target_year
        self.assertTrue(FeeItem.objects.filter(academic_year=target).exists())
        undone = self.client.post(reverse("students:year_rollover_undo"), **HOST)
        self.assertRedirects(undone, reverse("students:year_rollover"), fetch_redirect_response=False)
        _role("admin")
        self.arrears.refresh_from_db()
        self.sib_c.refresh_from_db()
        self.assertEqual(self.arrears.school_class, self.g1)
        self.assertEqual(self.arrears.section, self.old_section)
        self.assertEqual(self.arrears.status, Student.Status.ACTIVE)
        self.assertEqual(self.sib_c.status, Student.Status.ACTIVE)
        self.assertEqual(SchoolSetting.objects.get(key=CURRENT_YEAR_KEY).value, str(self.source.pk))
        self.assertEqual(
            Enrollment.objects.get(student=self.arrears, academic_year=target).status,
            Enrollment.Status.REVERTED,
        )
        self.assertTrue(FeeItem.objects.filter(academic_year=target).exists())
        self.assertTrue(Holiday.objects.filter(name="عطلة منسوخة", start_date=date(self.span_start.year + 1, 12, 20)).exists())

        again = self._open("إغلاق-التالي", self.later_start, self.later_end)
        self._post_decisions(self._standard_overrides())
        confirmed = self.client.post(reverse("students:year_rollover_confirm"), {"phrase": CONFIRM_PHRASE}, **HOST)
        self.assertRedirects(confirmed, reverse("students:year_rollover_invoices"), fetch_redirect_response=False)
        _role("admin")
        Invoice.objects.create(student=self.repeat, family=self.other_family, academic_year=again.target_year)
        refused = self.client.post(reverse("students:year_rollover_undo"), **HOST)
        self.assertContains(refused, "لا تراجع: في السنة الجديدة فاتورة أو دفعة أو حضور.")
        self.assertEqual(SchoolSetting.objects.get(key=CURRENT_YEAR_KEY).value, str(again.target_year_id))

    def test_section_is_required_when_the_new_class_has_sections(self):
        draft = self._open("إغلاق-شعب", self.next_start, self.next_end)
        self._post_decisions(self._standard_overrides())
        ClassSection.objects.create(year=draft.target_year, school_class=self.g2, name="جديدة", grade="g2")
        refused = self.client.post(reverse("students:year_rollover_confirm"), {"phrase": CONFIRM_PHRASE}, **HOST)
        self.assertContains(refused, "شعبة")
        self.assertContains(refused, self.arrears.full_name)

    def test_bulk_update_does_not_reset_other_students(self):
        draft = self._open("إغلاق-جماعي", self.next_start, self.next_end)
        ensure_decisions(draft)
        custom = draft.decisions.get(student=self.leave)
        save_decisions(
            self.admin,
            draft,
            {f"decision-{custom.pk}": "promote", f"class-{custom.pk}": str(self.nursery.pk)},
            self._request(),
        )
        apply_bulk(
            self.admin,
            draft,
            {"bulk_decision": "repeat", "bulk_class": str(self.nursery.pk)},
            self._request(),
        )
        custom.refresh_from_db()
        self.assertEqual(custom.decision, "promote")
        self.assertEqual(custom.target_class, self.nursery)
        repeated = draft.decisions.get(student=self.repeat)
        self.assertEqual(repeated.decision, "repeat")
        self.assertEqual(repeated.target_class, self.nursery)

    def test_next_class_ladder_stores_one_graduation_step(self):
        classes = list(SchoolClass.objects.filter(is_active=True).order_by("sort_order", "id"))
        posted = {}
        for index, item in enumerate(classes):
            posted[f"next-{item.pk}"] = str(classes[index + 1].pk) if index + 1 < len(classes) else "final"
        save_class_sequence(self.admin, posted, self._request())
        steps = list(ClassStep.objects.order_by("position"))
        self.assertEqual([step.school_class_id for step in steps], [item.pk for item in classes])
        self.assertEqual([step.is_final for step in steps].count(True), 1)
        self.assertTrue(steps[-1].is_final)
        broken = dict(posted)
        broken[f"next-{classes[0].pk}"] = "final"
        with self.assertRaises(RolloverError):
            save_class_sequence(self.admin, broken, self._request())
        self.client.force_login(self.admin)
        page = self.client.get(reverse("students:year_rollover"), **HOST)
        self.assertContains(page, "ينتقل تلقائياً إلى")
        self.assertContains(page, "مرحلة تخرج نهائية")
        self.assertContains(page, "تأكيد ترفيع الطلاب وبدء السنة الجديدة")
        self.assertNotContains(page, "سياسة المتأخرات عند إعادة القيد")
        self.assertNotContains(page, 'name="next-')
        self.assertNotContains(page, 'name="position-')
        self.assertNotContains(page, 'name="final-')

    def test_other_roles_cannot_run_the_wizard(self):
        draft = self._open("إغلاق-صلاحيات", self.next_start, self.next_end)
        ensure_decisions(draft)
        for user in (self.finance, self.teacher, self.guardian):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("students:year_rollover"), **HOST).status_code, 403)
            self.assertEqual(self.client.get(reverse("students:year_rollover_invoices"), **HOST).status_code, 403)
        self.client.force_login(self.finance)
        welcome = self.client.get("/welcome/", **HOST)
        self.assertNotContains(welcome, "/students/")
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get(reverse("students:year_rollover"), **HOST).status_code, 200)
        self.assertContains(self.client.get(reverse("students:year_rollover"), **HOST), "إغلاق السنة")
        saved = self.client.post(
            reverse("students:year_rollover_promote"),
            {"bulk_decision": "repeat", "bulk_class": str(self.nursery.pk)},
            **HOST,
        )
        self.assertRedirects(saved, reverse("students:year_rollover_promote"), fetch_redirect_response=False)
        self.assertEqual(self.client.post(reverse("students:year_rollover_confirm"), {"phrase": CONFIRM_PHRASE}, **HOST).status_code, 403)
        self.client.force_login(self.admin)
        missing = self.client.get(reverse("students:year_rollover_correct", args=[999999]), **HOST)
        self.assertEqual(missing.status_code, 404)
        anonymous = self.client
        anonymous.logout()
        login = anonymous.get(reverse("students:year_rollover"), **HOST)
        self.assertEqual(login.status_code, 302)
        self.assertIn("next=", login.url)

    def test_confirm_service_refuses_a_reverted_path(self):
        draft = self._open("إغلاق-خدمة", self.next_start, self.next_end)
        with self.assertRaises(RolloverError):
            undo_rollover(self.admin, draft, self._request())
        with self.assertRaises(RolloverError):
            confirm_rollover(self.admin, draft, "عبارة ناقصة", self._request())
