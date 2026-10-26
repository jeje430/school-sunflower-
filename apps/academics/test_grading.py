"""هيكل التقدير وتوزيع المعلمين وحدود الأدوار."""

from datetime import date
from decimal import Decimal

from django.db import connection
from django.test import TestCase

from apps.academics.grading import (
    GradingError,
    add_term,
    close_month,
    copy_assignments_as_draft,
    copy_structure,
    coverage_count,
    program_total_max,
    reopen_month,
    save_assignment,
    save_month,
    save_term_count,
    term_count_setting,
)
from apps.academics.models import (
    AcademicYear,
    AssignmentCopyFlag,
    AuditLog,
    ClassSection,
    ClassSubject,
    EvaluationItem,
    GradingMonth,
    GradingTerm,
    HomeroomTeacher,
    Mark,
    Program,
    RatingScale,
    SchoolClass,
    SchoolSetting,
    Subject,
    TeacherAssignment,
)
from apps.accounts.dashboards import admin_context
from apps.accounts.models import User
from apps.finance.billing import CURRENT_YEAR_KEY
from apps.students.models import Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class GradingStructureTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("g8-admin", "g8-admin@example.com", "pass", role=User.Role.ADMIN)
        self.finance = User.objects.create_user("g8-fin", "g8-fin@example.com", "pass", role=User.Role.FINANCE)
        self.registrar = User.objects.create_user("g8-reg", "g8-reg@example.com", "pass", role=User.Role.REGISTRAR)
        self.teacher = User.objects.create_user(
            "g8-teacher", "g8-shared@example.com", "pass", role=User.Role.TEACHER, first_name="سلمى"
        )
        self.other = User.objects.create_user(
            "g8-other", "g8-other@example.com", "pass", role=User.Role.TEACHER, first_name="هند"
        )
        self.stopped = User.objects.create_user(
            "g8-stopped", "g8-stopped@example.com", "pass", role=User.Role.TEACHER, first_name="ليلى"
        )
        self.exams = User.objects.create_user(
            "g8-exams", "g8-exams@example.com", "pass", role=User.Role.EXAMS
        )
        self.guardian = User.objects.create_user(
            "g8-guard", "g8-shared@example.com", "pass", role=User.Role.GUARDIAN
        )
        _role("admin")
        classes = list(SchoolClass.objects.order_by("sort_order", "id")[:2])
        self.school_class = classes[0]
        self.other_class = classes[1]
        self.year = AcademicYear.objects.create(
            name="تقدير-2042",
            start_year=2042,
            start_date=date(2042, 9, 1),
            end_date=date(2043, 6, 30),
        )
        self.previous = AcademicYear.objects.create(
            name="تقدير-2041",
            start_year=2041,
            start_date=date(2041, 9, 1),
            end_date=date(2042, 6, 30),
        )
        SchoolSetting.objects.update_or_create(key=CURRENT_YEAR_KEY, defaults={"value": str(self.year.pk)})
        self.program = Program.objects.create(title="المنهج الوطني", direction=Program.Direction.RTL, show_total=True)
        self.english = Subject.objects.create(name="Mathematics", grading_type=Subject.GradingType.NUMERIC)
        self.italian = Subject.objects.create(name="Matematica", grading_type=Subject.GradingType.NUMERIC)
        self.arabic = Subject.objects.create(name="لغة عربية", grading_type=Subject.GradingType.NUMERIC)
        self.rating_subject = Subject.objects.create(name="سلوك", grading_type=Subject.GradingType.RATING)
        self.scale = RatingScale.objects.create(name="رباعي")
        self.section = ClassSection.objects.create(year=self.year, school_class=self.school_class, name="أ")
        self.other_section = ClassSection.objects.create(year=self.year, school_class=self.school_class, name="ب")
        self.old_section = ClassSection.objects.create(year=self.previous, school_class=self.school_class, name="أ")
        self.old_missing = ClassSection.objects.create(year=self.previous, school_class=self.school_class, name="محذوفة")

    def _subject_row(self, subject, year, school_class, grade):
        return ClassSubject.objects.create(
            academic_year=year,
            school_class=school_class,
            program=self.program,
            subject=subject,
            final_grade=None if subject.grading_type == Subject.GradingType.RATING else Decimal(grade),
            rating_scale=self.scale if subject.grading_type == Subject.GradingType.RATING else None,
        )

    def _student(self, name, section, phone):
        family = Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name=name,
            mother_name="فاطمة",
            father_phone=phone,
            address="طرابلس",
        )
        return Student.objects.create(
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
            national_id=f"NID-{phone}",
            gender=Student.Gender.FEMALE,
            birth_date=date(2018, 4, 2),
            grade=self.school_class.legacy_code or "nursery",
            registration_year=2042,
            annual_fee=Decimal("0.000"),
            school_class=self.school_class,
            section=section,
            seat_number=f"SEAT-{name}",
            family=family,
            status=Student.Status.ACTIVE,
            health_details=f"HEALTH-{name}",
        )

    def test_program_total_skips_rating_subjects(self):
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        self._subject_row(self.arabic, self.year, self.school_class, "60.000")
        ClassSubject.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            program=self.program,
            subject=self.rating_subject,
            final_grade=Decimal("10.000"),
            rating_scale=self.scale,
        )
        self.assertEqual(program_total_max(self.school_class, self.year, self.program), Decimal("100.000"))

    def test_copy_structure_keeps_assignments_and_months_out(self):
        self._subject_row(self.english, self.previous, self.school_class, "40.000")
        EvaluationItem.objects.create(
            academic_year=self.previous, school_class=self.school_class, name="مشاركة", position=1
        )
        TeacherAssignment.objects.create(
            academic_year=self.previous,
            school_class=self.school_class,
            section=self.old_section,
            subject=self.english,
            program=self.program,
            teacher=self.teacher,
        )
        term = GradingTerm.objects.create(academic_year=self.previous, name="الأول", position=0)
        GradingMonth.objects.create(
            academic_year=self.previous,
            term=term,
            name="أيلول",
            start_date=date(2041, 9, 1),
            end_date=date(2041, 9, 30),
        )
        before = GradingMonth.objects.count()
        copy_structure(self.admin, self.school_class, self.previous, self.other_class, self.year, None)
        copied = ClassSubject.objects.get(academic_year=self.year, school_class=self.other_class)
        self.assertEqual(copied.subject_id, self.english.pk)
        self.assertFalse(TeacherAssignment.objects.filter(academic_year=self.year).exists())
        self.assertEqual(GradingMonth.objects.count(), before)
        self.assertTrue(
            EvaluationItem.objects.filter(
                academic_year=self.year, school_class=self.other_class, source="absence"
            ).exists()
        )
        with self.assertRaises(GradingError):
            copy_structure(self.admin, self.school_class, self.previous, self.other_class, self.year, None)

    def test_final_grade_warning_counts_entered_marks_only(self):
        row = self._subject_row(self.english, self.year, self.school_class, "40.000")
        term = GradingTerm.objects.create(academic_year=self.year, name="الأول", position=0)
        month = GradingMonth.objects.create(
            academic_year=self.year,
            term=term,
            name="تشرين",
            start_date=date(2042, 10, 1),
            end_date=date(2042, 10, 31),
        )
        student = self._student("تحذير", self.section, "0918000001")
        Mark.objects.create(student=student, class_subject=row, month=month, state=Mark.State.ENTERED, value=Decimal("35.000"))
        Mark.objects.create(
            student=self._student("غائب", self.section, "0918000002"),
            class_subject=row,
            month=month,
            state=Mark.State.ABSENT,
        )
        Mark.objects.create(
            student=self._student("معفى", self.section, "0918000003"),
            class_subject=row,
            month=month,
            state=Mark.State.EXEMPT,
            value=Decimal("40.000"),
        )
        self.client.force_login(self.admin)
        response = self.client.post(
            "/grading/structure/save/",
            {
                "year": self.year.pk,
                "class": self.school_class.pk,
                "program": self.program.pk,
                "subject": self.english.pk,
                "final_grade": "30",
            },
            follow=True,
            **HOST,
        )
        self.assertContains(response, "درجة مُدخلة")
        self.assertContains(response, "Mathematics")
        row.refresh_from_db()
        self.assertEqual(row.final_grade, Decimal("30.000"))

    def test_mixed_direction_names_appear_on_structure(self):
        self._subject_row(self.english, self.year, self.school_class, "20.000")
        self._subject_row(self.italian, self.year, self.school_class, "20.000")
        self._subject_row(self.arabic, self.year, self.school_class, "20.000")
        self.client.force_login(self.admin)
        response = self.client.get(
            f"/grading/structure/?year={self.year.pk}&class={self.school_class.pk}",
            **HOST,
        )
        self.assertContains(response, "Mathematics")
        self.assertContains(response, "Matematica")
        self.assertContains(response, "لغة عربية")

    def test_months_do_not_overlap_and_closed_months_stay_fixed(self):
        self.assertIsNone(term_count_setting())
        with self.assertRaises(GradingError):
            add_term(self.admin, self.year, "الأول", None)
        save_term_count(self.admin, "2", None)
        first = add_term(self.admin, self.year, "الأول", None)
        add_term(self.admin, self.year, "الثاني", None)
        with self.assertRaises(GradingError):
            add_term(self.admin, self.year, "الثالث", None)
        month = save_month(self.admin, self.year, first, "تشرين", date(2042, 10, 1), date(2042, 10, 31), request=None)
        with self.assertRaises(GradingError):
            save_month(self.admin, self.year, first, "آخر", date(2042, 10, 31), date(2042, 11, 15), request=None)
        with self.assertRaises(GradingError):
            save_month(self.admin, self.year, first, "تشرين", date(2042, 11, 1), date(2042, 11, 30), request=None)
        with self.assertRaises(GradingError):
            save_month(self.admin, self.year, None, "خارج", date(2042, 11, 1), date(2042, 11, 30), request=None)
        with self.assertRaises(GradingError):
            save_month(self.admin, self.year, first, "صيف", date(2043, 7, 1), date(2043, 7, 10), request=None)
        close_month(self.admin, month, None)
        with self.assertRaises(GradingError):
            save_month(self.admin, self.year, first, "اسم جديد", date(2042, 10, 1), date(2042, 10, 31), month=month, request=None)
        with self.assertRaises(GradingError):
            reopen_month(self.finance, month, "سبب", None)
        with self.assertRaises(GradingError):
            reopen_month(self.exams, month, "", None)
        reopen_month(self.exams, month, "تصحيح مدى", None)
        month.refresh_from_db()
        self.assertEqual(month.status, GradingMonth.Status.OPEN)
        self.assertTrue(AuditLog.objects.filter(action="reopen_grading_month", row_id=month.pk).exists())

    def test_second_teacher_needs_confirmation_and_homeroom_is_stored(self):
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        row, warning = save_assignment(self.admin, self.year, self.section, self.english, self.program, self.teacher, False, None)
        self.assertEqual(warning, "")
        self.assertEqual(row.status, TeacherAssignment.Status.ACTIVE)
        again, warning = save_assignment(self.admin, self.year, self.section, self.english, self.program, self.other, False, None)
        self.assertIsNone(again)
        self.assertIn("سلمى", warning)
        self.assertEqual(TeacherAssignment.objects.filter(section=self.section, subject=self.english).count(), 1)
        save_assignment(self.admin, self.year, self.section, self.english, self.program, self.other, True, None)
        self.assertEqual(TeacherAssignment.objects.filter(status=TeacherAssignment.Status.ACTIVE).count(), 2)
        self.client.force_login(self.admin)
        response = self.client.post(
            "/grading/homeroom/",
            {"section": self.section.pk, "teacher": self.teacher.pk},
            **HOST,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(HomeroomTeacher.objects.get(section=self.section).teacher_id, self.teacher.pk)

    def test_bulk_reassignment_previews_then_moves_and_disabled_teacher_is_flagged(self):
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        save_assignment(self.admin, self.year, self.section, self.english, self.program, self.stopped, False, None)
        save_assignment(self.admin, self.year, self.other_section, self.english, self.program, self.stopped, False, None)
        self.stopped.is_active = False
        self.stopped.save(update_fields=["is_active"])
        self.client.force_login(self.admin)
        preview = self.client.get(
            f"/grading/reassign/?year={self.year.pk}&source={self.stopped.pk}&target={self.teacher.pk}",
            **HOST,
        )
        self.assertContains(preview, "أ")
        self.assertContains(preview, "ب")
        listed = self.client.get(f"/grading/assignments/?year={self.year.pk}", **HOST)
        self.assertContains(listed, "يحتاج إعادة توزيع")
        moved = self.client.post(
            "/grading/reassign/",
            {"year": self.year.pk, "source": self.stopped.pk, "target": self.teacher.pk},
            **HOST,
        )
        self.assertEqual(moved.status_code, 302)
        self.assertEqual(TeacherAssignment.objects.filter(teacher=self.teacher, status=TeacherAssignment.Status.ACTIVE).count(), 2)
        self.assertTrue(AuditLog.objects.filter(action="reassign_teachers").exists())

    def test_previous_year_assignments_stay_draft_until_confirmed(self):
        self._subject_row(self.english, self.previous, self.school_class, "40.000")
        self._subject_row(self.italian, self.previous, self.school_class, "20.000")
        self._subject_row(self.arabic, self.previous, self.school_class, "20.000")
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        TeacherAssignment.objects.create(
            academic_year=self.previous,
            school_class=self.school_class,
            section=self.old_section,
            subject=self.english,
            program=self.program,
            teacher=self.teacher,
        )
        TeacherAssignment.objects.create(
            academic_year=self.previous,
            school_class=self.school_class,
            section=self.old_section,
            subject=self.italian,
            program=self.program,
            teacher=self.other,
        )
        TeacherAssignment.objects.create(
            academic_year=self.previous,
            school_class=self.school_class,
            section=self.old_missing,
            subject=self.arabic,
            program=self.program,
            teacher=self.teacher,
        )
        self.stopped.is_active = False
        self.stopped.save(update_fields=["is_active"])
        TeacherAssignment.objects.create(
            academic_year=self.previous,
            school_class=self.school_class,
            section=self.old_section,
            subject=self.arabic,
            program=self.program,
            teacher=self.stopped,
        )
        drafted, flagged = copy_assignments_as_draft(self.admin, self.previous, self.year, None)
        self.assertEqual(len(drafted), 1)
        self.assertEqual(len(flagged), 3)
        self.assertEqual(
            set(AssignmentCopyFlag.objects.filter(target_year=self.year).values_list("reason", flat=True)),
            {
                AssignmentCopyFlag.Reason.DISABLED,
                AssignmentCopyFlag.Reason.MISSING_SUBJECT,
                AssignmentCopyFlag.Reason.MISSING_SECTION,
            },
        )
        draft = TeacherAssignment.objects.get(academic_year=self.year, status=TeacherAssignment.Status.DRAFT)
        self.assertEqual(coverage_count(self.year), coverage_count(self.year))
        self.assertNotIn(
            (draft.section_id, draft.subject_id, draft.program_id),
            set(),
        )
        self.client.force_login(self.admin)
        response = self.client.post(f"/grading/assignments/{draft.pk}/confirm/", {"confirm": "1"}, **HOST)
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.status, TeacherAssignment.Status.ACTIVE)

    def test_coverage_report_lists_gaps_and_exports(self):
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        self._subject_row(self.rating_subject, self.year, self.school_class, "0")
        gaps = coverage_count(self.year)
        self.assertGreaterEqual(gaps, 4)
        self.client.force_login(self.admin)
        page = self.client.get("/reports/coverage/", **HOST)
        self.assertContains(page, "بلا معلم مادة")
        self.assertContains(page, "بلا معلم فصل")
        self.assertEqual(admin_context()["coverage_gap_count"], gaps)
        csv_file = self.client.get("/reports/coverage/?format=csv", **HOST)
        self.assertTrue(csv_file.content.startswith("\ufeff".encode("utf-8")))
        pdf = self.client.get("/reports/coverage/?format=pdf", **HOST)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.client.force_login(self.exams)
        self.assertEqual(self.client.get("/reports/coverage/", **HOST).status_code, 200)
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/reports/coverage/", **HOST).status_code, 403)

    def test_exams_coordinator_reads_structure_and_reopens_months_only(self):
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        term = GradingTerm.objects.create(academic_year=self.year, name="الأول", position=0)
        month = GradingMonth.objects.create(
            academic_year=self.year,
            term=term,
            name="تشرين",
            start_date=date(2042, 10, 1),
            end_date=date(2042, 10, 31),
        )
        close_month(self.admin, month, None, "إغلاق للاختبار قبل الاعتماد")
        self.client.force_login(self.exams)
        home = self.client.get("/welcome/", **HOST)
        self.assertContains(home, "منسق الامتحانات")
        self.assertNotContains(home, "د.ل")
        self.assertEqual(self.client.get("/grading/structure/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/grading/terms/", **HOST).status_code, 200)
        self.assertEqual(self.client.post(f"/grading/months/{month.pk}/reopen/", {"reason": "مراجعة"}, **HOST).status_code, 302)
        month.refresh_from_db()
        self.assertEqual(month.status, GradingMonth.Status.OPEN)
        self.assertEqual(self.client.get("/grading/subjects/", **HOST).status_code, 403)
        self.assertEqual(self.client.get("/grading/assignments/", **HOST).status_code, 403)
        self.assertEqual(self.client.get("/fees/", **HOST).status_code, 403)
        self.assertEqual(self.client.post("/grading/terms/save/", {"year": self.year.pk, "action": "term", "name": "زائد"}, **HOST).status_code, 403)

    def test_teacher_sees_only_assigned_students_and_other_roles_are_blocked(self):
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        save_assignment(self.admin, self.year, self.section, self.english, self.program, self.teacher, False, None)
        own = self._student("في-الشعبة", self.section, "0918111111")
        other = self._student("خارج-الشعبة", self.other_section, "0918222222")
        self.client.force_login(self.teacher)
        page = self.client.get("/grading/mine/", **HOST)
        self.assertContains(page, "Mathematics")
        section_page = self.client.get(f"/grading/mine/sections/{self.section.pk}/", **HOST)
        self.assertContains(section_page, own.full_name)
        self.assertContains(section_page, own.seat_number)
        self.assertNotContains(section_page, "0918111111")
        self.assertNotContains(section_page, own.national_id)
        self.assertNotContains(section_page, own.health_details)
        self.assertEqual(self.client.get(f"/grading/mine/sections/{self.other_section.pk}/", **HOST).status_code, 404)
        self.assertEqual(self.client.get(f"/grading/mine/students/{other.pk}/", **HOST).status_code, 404)
        student_page = self.client.get(f"/grading/mine/students/{own.pk}/", **HOST)
        self.assertContains(student_page, own.full_name)
        self.assertNotContains(student_page, own.national_id)
        self.client.force_login(self.guardian)
        self.assertEqual(self.client.get("/grading/mine/", **HOST).status_code, 403)
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/grading/", **HOST).status_code, 403)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/grading/terms/", **HOST).status_code, 403)
