"""إدخال الدرجات: التحقق، الحالات، التعارض، والمجموع."""

from datetime import date, timedelta
from decimal import Decimal

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.academics.grading import GradingError, close_month
from apps.academics.marks import (
    round_for_display,
    section_ready,
    student_month_summary,
)
from apps.academics.models import (
    AcademicYear,
    AuditLog,
    ClassSection,
    ClassSubject,
    EvaluationItem,
    GradingMonth,
    GradingTerm,
    HomeroomTeacher,
    IssuedReport,
    Mark,
    MarkSet,
    Program,
    RatingLabel,
    RatingScale,
    SchoolClass,
    SchoolSetting,
    Subject,
    TeacherAssignment,
)
from apps.accounts.activity import purge_login_history
from apps.accounts.dashboards import admin_context
from apps.accounts.models import User
from apps.finance.billing import CURRENT_YEAR_KEY
from apps.students.attendance import attendance_summary
from apps.students.models import AttendanceMark, Enrollment, Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class MarkEntryTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("m9-admin", "m9-admin@example.com", "pass", role=User.Role.ADMIN)
        self.teacher = User.objects.create_user(
            "m9-teacher", "m9-teacher@example.com", "pass", role=User.Role.TEACHER, first_name="سلمى", phone="0915550001"
        )
        self.other = User.objects.create_user(
            "m9-other", "m9-other@example.com", "pass", role=User.Role.TEACHER, first_name="هند", phone="0915550002"
        )
        self.exams = User.objects.create_user("m9-exams", "m9-exams@example.com", "pass", role=User.Role.EXAMS)
        self.finance = User.objects.create_user("m9-fin", "m9-fin@example.com", "pass", role=User.Role.FINANCE)
        self.registrar = User.objects.create_user("m9-reg", "m9-reg@example.com", "pass", role=User.Role.REGISTRAR)
        self.guardian = User.objects.create_user("m9-guard", "m9-guard@example.com", "pass", role=User.Role.GUARDIAN)
        _role("admin")
        self.school_class = SchoolClass.objects.order_by("sort_order", "id").first()
        self.year = AcademicYear.objects.create(
            name="درجات-2042",
            start_year=2042,
            start_date=date(2042, 9, 1),
            end_date=date(2043, 6, 30),
        )
        SchoolSetting.objects.update_or_create(key=CURRENT_YEAR_KEY, defaults={"value": str(self.year.pk)})
        self.program = Program.objects.create(title="وزاري", direction=Program.Direction.RTL, show_total=True)
        self.subject = Subject.objects.create(name="رياضيات", grading_type=Subject.GradingType.NUMERIC)
        self.rating = Subject.objects.create(name="سلوك", grading_type=Subject.GradingType.RATING)
        self.scale = RatingScale.objects.create(name="رباعي")
        self.label = RatingLabel.objects.create(scale=self.scale, text="ممتاز", position=0)
        self.row = ClassSubject.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            program=self.program,
            subject=self.subject,
            final_grade=Decimal("40.000"),
        )
        self.rating_row = ClassSubject.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            program=self.program,
            subject=self.rating,
            rating_scale=self.scale,
        )
        self.section = ClassSection.objects.create(year=self.year, school_class=self.school_class, name="أ")
        self.other_section = ClassSection.objects.create(year=self.year, school_class=self.school_class, name="ب")
        term = GradingTerm.objects.create(academic_year=self.year, name="الأول", position=0)
        self.month = GradingMonth.objects.create(
            academic_year=self.year,
            term=term,
            name="تشرين",
            start_date=date(2042, 10, 1),
            end_date=date(2042, 10, 31),
        )
        self.later = GradingMonth.objects.create(
            academic_year=self.year,
            term=term,
            name="تشرين الثاني",
            start_date=date(2042, 11, 1),
            end_date=date(2042, 11, 30),
        )
        TeacherAssignment.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            section=self.section,
            subject=self.subject,
            program=self.program,
            teacher=self.teacher,
        )
        TeacherAssignment.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            section=self.section,
            subject=self.rating,
            program=self.program,
            teacher=self.other,
        )
        self.student = self._student("داخل", "0919000001")
        self.second = self._student("ثاني", "0919000002")
        self.path = f"/grading/entry/{self.month.pk}/{self.section.pk}/{self.program.pk}/{self.subject.pk}/"

    def _student(self, name, phone):
        family = Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name=name,
            mother_name="فاطمة",
            father_phone=phone,
            address="طرابلس",
        )
        student = Student.objects.create(
            given_name=name,
            father_name="أحمد",
            grandfather_name="علي",
            family_name=name,
            mother_name="فاطمة",
            father_phone=phone,
            mother_phone="0923000099",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            national_id=f"M9-{phone}",
            gender=Student.Gender.MALE,
            birth_date=date(2018, 4, 2),
            grade=self.school_class.legacy_code or "nursery",
            registration_year=2042,
            annual_fee=Decimal("0.000"),
            school_class=self.school_class,
            section=self.section,
            seat_number=f"SEAT-{name}",
            family=family,
            status=Student.Status.ACTIVE,
            health_details=f"HEALTH-{name}",
        )
        Enrollment.objects.filter(student=student, academic_year=self.year).update(started_on=date(2042, 9, 1))
        return student

    def _post(self, **extra):
        payload = {
            "version": "0",
            "action": "save",
            f"value-{self.student.pk}": "",
            f"state-{self.student.pk}": "",
            f"value-{self.second.pk}": "",
            f"state-{self.second.pk}": "",
        }
        payload.update(extra)
        self.client.force_login(self.teacher)
        return self.client.post(self.path, payload, **HOST)

    def test_validation_blank_zero_and_edges(self):
        self.client.force_login(self.teacher)
        page = self.client.get(self.path, **HOST)
        self.assertContains(page, self.student.full_name)
        self.assertContains(page, "SEAT-داخل")
        self.assertNotContains(page, "0919000001")
        self.assertNotContains(page, "M9-0919000001")
        self.assertNotContains(page, "HEALTH-داخل")
        self.assertContains(page, "data-mark-input")
        saved = self._post(**{f"value-{self.student.pk}": "0", f"value-{self.second.pk}": ""})
        self.assertEqual(saved.status_code, 302)
        zero = Mark.objects.get(student=self.student)
        self.assertEqual(zero.value, Decimal("0.000"))
        self.assertFalse(Mark.objects.filter(student=self.second).exists())
        version = str(MarkSet.objects.get().version)
        over = self._post(**{"version": version, f"value-{self.student.pk}": "40.5"})
        self.assertContains(over, "أكبر من الدرجة النهائية")
        step = self._post(**{"version": version, f"value-{self.student.pk}": "1.3"})
        self.assertContains(step, "خطوة")
        self.assertEqual(Mark.objects.get(student=self.student).value, Decimal("0.000"))

    def _version(self):
        row = MarkSet.objects.filter(section=self.section, class_subject=self.row, month=self.month).first()
        return "0" if row is None else str(row.version)

    def test_states_lock_and_submit_lists_missing(self):
        missing = self._post(**{f"value-{self.student.pk}": "10", "action": "submit"})
        self.assertContains(missing, "الناقص")
        blocked = self._post(**{f"value-{self.student.pk}": "10", "version": self._version(), "action": "submit"})
        self.assertContains(blocked, "الناقص")
        both = self._post(
            **{
                "version": self._version(),
                f"value-{self.student.pk}": "10",
                f"value-{self.second.pk}": "20",
                "action": "submit",
            }
        )
        self.assertEqual(both.status_code, 302)
        self.assertEqual(MarkSet.objects.get(class_subject=self.row).status, MarkSet.Status.SUBMITTED)
        locked = self._post(**{"version": self._version(), f"value-{self.student.pk}": "15"})
        self.assertContains(locked, "مقفلة")
        self.assertEqual(Mark.objects.get(student=self.student).value, Decimal("10.000"))
        self.assertTrue(AuditLog.objects.filter(action="save_mark", actor=self.teacher).exists())

    def test_conflict_shows_both_values_and_other_teacher_banner(self):
        TeacherAssignment.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            section=self.section,
            subject=self.subject,
            program=self.program,
            teacher=self.other,
        )
        self._post(**{f"value-{self.student.pk}": "10"})
        self.client.force_login(self.teacher)
        conflict = self.client.post(
            self.path,
            {
                "version": "0",
                "action": "save",
                f"value-{self.student.pk}": "20",
                f"value-{self.second.pk}": "",
            },
            **HOST,
        )
        self.assertContains(conflict, "10.000")
        self.assertContains(conflict, "20")
        self.assertContains(conflict, "هند")
        self.assertEqual(Mark.objects.get(student=self.student).value, Decimal("10.000"))
        chosen = self.client.post(
            f"{self.path}choose/",
            {
                "version": "1",
                f"choice-{self.student.pk}": "submitted",
                f"submitted-value-{self.student.pk}": "20",
                f"current-value-{self.student.pk}": "10.000",
                f"choice-{self.second.pk}": "current",
            },
            **HOST,
        )
        self.assertEqual(chosen.status_code, 302)
        self.assertEqual(Mark.objects.get(student=self.student).value, Decimal("20.000"))

    def test_paste_previews_before_saving(self):
        self.client.force_login(self.teacher)
        preview = self.client.post(self.path, {"action": "preview", "version": "0", "paste": "10\n"}, **HOST)
        self.assertContains(preview, "عدد الأسطر")
        self.assertFalse(Mark.objects.exists())
        applied = self.client.post(
            self.path,
            {"action": "apply", "version": "0", "paste": "10\nغائب\n"},
            **HOST,
        )
        self.assertEqual(applied.status_code, 302)
        self.assertEqual(Mark.objects.filter(state=Mark.State.ENTERED, value=Decimal("10.000")).count(), 1)
        self.assertEqual(Mark.objects.filter(state=Mark.State.ABSENT).count(), 1)

    def test_summary_exempt_absent_and_rounding(self):
        Mark.objects.create(student=self.student, class_subject=self.row, month=self.month, state=Mark.State.ENTERED, value=Decimal("20.000"))
        Mark.objects.create(student=self.student, class_subject=self.rating_row, month=self.month, state=Mark.State.ENTERED, rating_label=self.label)
        summary = student_month_summary(self.student, self.month, self.program)
        self.assertEqual(summary["total"], Decimal("20.000"))
        self.assertEqual(summary["maximum"], Decimal("40.000"))
        Mark.objects.filter(class_subject=self.row).update(state=Mark.State.EXEMPT, value=None)
        exempt = student_month_summary(self.student, self.month, self.program)
        self.assertEqual(exempt["total"], Decimal("0.000"))
        self.assertEqual(exempt["maximum"], Decimal("0.000"))
        Mark.objects.filter(class_subject=self.row).update(state=Mark.State.ABSENT, value=None)
        absent = student_month_summary(self.student, self.month, self.program)
        self.assertEqual(absent["total"], Decimal("0.000"))
        self.assertEqual(absent["maximum"], Decimal("40.000"))
        _role("admin")
        SchoolSetting.objects.filter(key="grading_absent_counts_as_zero").update(value="0")
        excluded = student_month_summary(self.student, self.month, self.program)
        self.assertEqual(excluded["maximum"], Decimal("0.000"))
        SchoolSetting.objects.filter(key="grading_decimal_places").update(value="0")
        SchoolSetting.objects.filter(key="grading_rounding_mode").update(value="half_even")
        self.assertEqual(round_for_display(Decimal("2.5")), Decimal("2"))
        SchoolSetting.objects.filter(key="grading_rounding_mode").update(value="half_up")
        self.assertEqual(round_for_display(Decimal("2.5")), Decimal("3"))
        SchoolSetting.objects.filter(key="grading_decimal_places").update(value="1")
        self.assertEqual(round_for_display(Decimal("1.25")), Decimal("1.3"))
        self.assertEqual(summary["display_total"], Decimal("20.00"))

    def test_enrollment_dates_and_absence_and_ready_flag(self):
        enrollment = Enrollment.objects.get(student=self.student, academic_year=self.year)
        enrollment.started_on = date(2042, 12, 1)
        enrollment.save(update_fields=["started_on"])
        self.client.force_login(self.teacher)
        page = self.client.get(self.path, **HOST)
        self.assertNotContains(page, self.student.full_name)
        enrollment.started_on = None
        enrollment.ended_on = date(2042, 9, 1)
        enrollment.save(update_fields=["started_on", "ended_on"])
        Enrollment.objects.filter(pk=enrollment.pk).update(created_at=timezone.now() - timedelta(days=800))
        hidden = self.client.get(self.path, **HOST)
        self.assertNotContains(hidden, self.student.full_name)
        enrollment.ended_on = date(2042, 10, 15)
        enrollment.started_on = date(2042, 9, 1)
        enrollment.save(update_fields=["started_on", "ended_on"])
        shown = self.client.get(self.path, **HOST)
        self.assertContains(shown, self.student.full_name)
        enrollment.status = Enrollment.Status.REVERTED
        enrollment.save(update_fields=["status"])
        gone = self.client.get(self.path, **HOST)
        self.assertNotContains(gone, self.student.full_name)
        enrollment.status = Enrollment.Status.ACTIVE
        enrollment.ended_on = None
        enrollment.save(update_fields=["status", "ended_on"])
        AttendanceMark.objects.create(student=self.second, day=date(2042, 10, 5), status=AttendanceMark.Status.ABSENT)
        self.assertEqual(attendance_summary(self.second, (self.month.start_date, self.month.end_date))["absent"], 1)
        item = EvaluationItem.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            name="المشاركة",
            rating_scale=self.scale,
            position=1,
        )
        HomeroomTeacher.objects.create(academic_year=self.year, section=self.section, teacher=self.teacher)
        self.client.force_login(self.teacher)
        evaluation = self.client.get(f"/grading/evaluation/{self.month.pk}/{self.section.pk}/", **HOST)
        self.assertContains(evaluation, ">1<")
        self.assertNotContains(evaluation, 'name="absence"')
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(f"/grading/evaluation/{self.month.pk}/{self.section.pk}/", **HOST).status_code, 404)
        self.client.force_login(self.teacher)
        self.client.post(
            self.path,
            {
                "version": "0",
                "action": "submit",
                f"value-{self.student.pk}": "10",
                f"state-{self.second.pk}": "exempt",
            },
            **HOST,
        )
        self.client.post(
            f"/grading/evaluation/{self.month.pk}/{self.section.pk}/",
            {
                "version": "0",
                "action": "submit",
                f"label-{self.student.pk}-{item.pk}": self.label.pk,
                f"label-{self.second.pk}-{item.pk}": self.label.pk,
            },
            **HOST,
        )
        self.client.force_login(self.other)
        self.client.post(
            f"/grading/entry/{self.month.pk}/{self.section.pk}/{self.program.pk}/{self.rating.pk}/",
            {
                "version": "0",
                "action": "submit",
                f"label-{self.student.pk}": self.label.pk,
                f"label-{self.second.pk}": self.label.pk,
            },
            **HOST,
        )
        self.assertFalse(section_ready(self.section, self.month))
        self.client.force_login(self.exams)
        for mark_set in MarkSet.objects.all():
            self.client.post(f"/grading/review/marks/{mark_set.pk}/approve/", **HOST)
        from apps.academics.models import EvaluationSet

        evaluation_set = EvaluationSet.objects.get()
        self.client.post(f"/grading/review/evaluations/{evaluation_set.pk}/approve/", **HOST)
        self.assertTrue(section_ready(self.section, self.month))
        IssuedReport.objects.create(section=self.section, month=self.month, status="published")
        detail = self.client.get(f"/grading/review/marks/{MarkSet.objects.filter(class_subject=self.row).get().pk}/", **HOST)
        self.assertContains(detail, "تبقى كما هي")
        self.client.post(
            f"/grading/review/marks/{MarkSet.objects.filter(class_subject=self.row).get().pk}/unlock/",
            {"reason": "تصحيح"},
            **HOST,
        )
        self.assertFalse(section_ready(self.section, self.month))
        self.assertTrue(IssuedReport.objects.filter(status="published").exists())

    def test_permissions_closed_month_and_late_reminder(self):
        closed = f"/grading/entry/{self.later.pk}/{self.section.pk}/{self.program.pk}/{self.subject.pk}/"
        self.month.status = GradingMonth.Status.CLOSED
        self.month.save(update_fields=["status"])
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(self.path, **HOST).status_code, 404)
        self.month.status = GradingMonth.Status.OPEN
        self.month.save(update_fields=["status"])
        self.assertEqual(
            self.client.get(f"/grading/entry/{self.month.pk}/{self.other_section.pk}/{self.program.pk}/{self.subject.pk}/", **HOST).status_code,
            404,
        )
        stranger = self._post(**{f"value-{self.student.pk}": "10", "value-999999": "5"})
        self.assertContains(stranger, "خارج هذه الشعبة")
        self.assertFalse(Mark.objects.filter(value=Decimal("5")).exists())
        for user in (self.finance, self.registrar, self.guardian, self.exams):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.path, **HOST).status_code, 403, user.role)
        self.client.force_login(self.exams)
        self._post(**{f"value-{self.student.pk}": "10", f"value-{self.second.pk}": "10", "action": "submit", "version": "0"})
        mark_set = MarkSet.objects.get(class_subject=self.row)
        self.client.force_login(self.exams)
        self.assertEqual(self.client.post(f"/grading/review/marks/{mark_set.pk}/edit/", {"reason": "لا", "version": "1"}, **HOST).status_code, 403)
        returned = self.client.post(f"/grading/review/marks/{mark_set.pk}/return/", {"note": "راجع الجمع"}, **HOST)
        self.assertEqual(returned.status_code, 302)
        self.client.force_login(self.teacher)
        home = self.client.get("/welcome/", **HOST)
        self.assertContains(home, "راجع الجمع")
        with self.assertRaises(GradingError):
            close_month(self.exams, self.month, None)
        close_month(self.exams, self.month, None, "بقي ناقص")
        self.month.refresh_from_db()
        self.assertEqual(self.month.status, GradingMonth.Status.CLOSED)
        self.later.end_date = timezone.localdate()
        self.later.save(update_fields=["end_date"])
        context = admin_context()
        self.assertIn("late_mark_rows", context)
        self.assertTrue(any(row["link"].startswith("https://wa.me/") for row in context["late_mark_rows"]))
        self.assertEqual(context["missing_mark_settings"], [])

    def test_grid_query_count_stays_flat_and_mark_audits_are_kept(self):
        self.client.force_login(self.teacher)
        self.client.get(self.path, **HOST)
        with CaptureQueriesContext(connection) as first:
            self.client.get(self.path, **HOST)
        self._student("ثالث", "0919000003")
        self._student("رابع", "0919000004")
        with CaptureQueriesContext(connection) as second:
            self.client.get(self.path, **HOST)
        self.assertEqual(len(first), len(second))
        self.assertLess(len(second), 40)
        self._post(**{f"value-{self.student.pk}": "5"})
        old = AuditLog.objects.filter(action="save_mark").order_by("-id").first()
        AuditLog.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=400))
        login = AuditLog.objects.create(
            actor=self.teacher,
            actor_role=User.Role.TEACHER,
            action="login_success",
            table_name="accounts_user",
            row_id=str(self.teacher.pk),
        )
        AuditLog.objects.filter(pk=login.pk).update(created_at=timezone.now() - timedelta(days=400))
        purge_login_history()
        self.assertTrue(AuditLog.objects.filter(pk=old.pk).exists())
        self.assertFalse(AuditLog.objects.filter(pk=login.pk).exists())
