"""خدمات التقدير وتوزيع المعلمين، وهاب الدرجات بتبويبين، وحدود الأدوار."""

from datetime import date
from decimal import Decimal

from django.db import connection
from django.test import TestCase
from django.urls import reverse

from apps.academics.grading import (
    GradingError,
    add_term,
    close_month,
    confirm_assignment,
    copy_assignments_as_draft,
    copy_structure,
    coverage_count,
    needs_reassignment,
    program_total_max,
    reassign_teacher,
    replace_teacher_assignment,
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

    def test_second_teacher_needs_confirmation(self):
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

    def test_bulk_reassignment_moves_active_assignments(self):
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        save_assignment(self.admin, self.year, self.section, self.english, self.program, self.stopped, False, None)
        save_assignment(self.admin, self.year, self.other_section, self.english, self.program, self.stopped, False, None)
        self.stopped.is_active = False
        self.stopped.save(update_fields=["is_active"])
        self.assertEqual(needs_reassignment(self.year).count(), 2)
        moved = reassign_teacher(self.admin, self.year, self.stopped, self.teacher, None)
        self.assertEqual(len(moved), 2)
        self.assertEqual(TeacherAssignment.objects.filter(teacher=self.teacher, status=TeacherAssignment.Status.ACTIVE).count(), 2)
        self.assertTrue(AuditLog.objects.filter(action="reassign_teachers").exists())

    def test_replacing_teacher_updates_only_selected_assignment_and_compensation(self):
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        assignment, _ = save_assignment(
            self.admin, self.year, self.section, self.english, self.program, self.teacher, False, None
        )
        assignment.weekly_classes = 4
        assignment.class_rate = Decimal("50.00")
        assignment.save(update_fields=["weekly_classes", "class_rate"])
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("academics:subject_list"),
            {
                "action": "replace_teacher",
                "assignment": str(assignment.pk),
                "teacher": str(self.other.pk),
                "weekly_classes": "6",
                "class_rate": "75.25",
            },
            **HOST,
        )

        self.assertRedirects(response, reverse("academics:subject_list"), fetch_redirect_response=False)
        assignment.refresh_from_db()
        self.assertEqual(assignment.teacher_id, self.other.pk)
        self.assertEqual(assignment.weekly_classes, 6)
        self.assertEqual(assignment.class_rate, Decimal("75.25"))
        self.assertEqual(
            TeacherAssignment.objects.filter(
                section=self.section,
                subject=self.english,
                status=TeacherAssignment.Status.ACTIVE,
            ).count(),
            1,
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action="replace_teacher_assignment",
                row_id=str(assignment.pk),
            ).exists()
        )

    def test_replacement_is_blocked_if_target_already_has_same_assignment(self):
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        current, _ = save_assignment(
            self.admin, self.year, self.section, self.english, self.program, self.teacher, False, None
        )
        save_assignment(
            self.admin, self.year, self.section, self.english, self.program, self.other, True, None
        )

        with self.assertRaises(GradingError):
            replace_teacher_assignment(
                self.admin,
                current,
                self.other,
                5,
                Decimal("40.00"),
                None,
            )

        current.refresh_from_db()
        self.assertEqual(current.teacher_id, self.teacher.pk)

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
            weekly_classes=6,
            class_rate=Decimal("125.50"),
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
        self.assertEqual(draft.weekly_classes, 6)
        self.assertEqual(draft.class_rate, Decimal("125.50"))
        self.assertEqual(coverage_count(self.year), coverage_count(self.year))
        confirm_assignment(self.admin, draft, False, None)
        draft.refresh_from_db()
        self.assertEqual(draft.status, TeacherAssignment.Status.ACTIVE)

    def test_admin_can_add_subject_and_assign_teacher_with_compensation(self):
        self.client.force_login(self.admin)
        created = self.client.post(
            reverse("academics:subject_list"),
            {"action": "create_subject", "name": "علوم تطبيقية", "grading_type": Subject.GradingType.NUMERIC},
            **HOST,
        )
        self.assertRedirects(
            created,
            reverse("academics:subject_list"),
            fetch_redirect_response=False,
        )
        subject = Subject.objects.get(name="علوم تطبيقية")
        assigned = self.client.post(
            reverse("academics:subject_list"),
            {
                "action": "assign_teacher",
                "subject": str(subject.pk),
                "year": str(self.year.pk),
                "school_class": str(self.school_class.pk),
                "section": self.section.name,
                "program": str(self.program.pk),
                "teacher": str(self.teacher.pk),
                "weekly_classes": "5",
                "class_rate": "42.50",
                "final_grade": "100",
            },
            **HOST,
        )
        self.assertRedirects(
            assigned,
            reverse("academics:subject_list"),
            fetch_redirect_response=False,
        )
        class_subject = ClassSubject.objects.get(
            academic_year=self.year,
            school_class=self.school_class,
            program=self.program,
            subject=subject,
        )
        self.assertEqual(class_subject.final_grade, Decimal("100.000"))
        assignment = TeacherAssignment.objects.get(
            academic_year=self.year,
            section=self.section,
            subject=subject,
            teacher=self.teacher,
            status=TeacherAssignment.Status.ACTIVE,
        )
        self.assertEqual(assignment.weekly_classes, 5)
        self.assertEqual(assignment.class_rate, Decimal("42.50"))
        self.assertTrue(AuditLog.objects.filter(action="create_subject", row_id=str(subject.pk)).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                action="update_teacher_assignment_compensation",
                row_id=str(assignment.pk),
            ).exists()
        )

    def test_descriptive_subject_uses_the_standard_rating_scale(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("academics:subject_list"),
            {
                "action": "assign_teacher",
                "subject": str(self.rating_subject.pk),
                "year": str(self.year.pk),
                "school_class": str(self.school_class.pk),
                "section": self.section.name,
                "program": str(self.program.pk),
                "teacher": str(self.teacher.pk),
                "weekly_classes": "4",
                "class_rate": "30.00",
            },
            **HOST,
        )

        self.assertRedirects(response, reverse("academics:subject_list"), fetch_redirect_response=False)
        class_subject = ClassSubject.objects.get(
            academic_year=self.year,
            school_class=self.school_class,
            program=self.program,
            subject=self.rating_subject,
        )
        self.assertEqual(class_subject.rating_scale.name, "التقدير العام")
        self.assertEqual(
            list(class_subject.rating_scale.labels.order_by("position").values_list("text", flat=True)),
            ["ممتاز", "جيد جدًا", "جيد", "مقبول"],
        )

    def test_subject_management_is_admin_only(self):
        self.client.force_login(self.finance)
        self.assertEqual(
            self.client.get(reverse("academics:subject_list"), **HOST).status_code,
            403,
        )

    def test_only_unreferenced_subjects_can_be_deleted(self):
        used = self._subject_row(self.english, self.year, self.school_class, "40.000")
        unused = Subject.objects.create(name="مادة غير مستخدمة", grading_type=Subject.GradingType.NUMERIC)
        self.client.force_login(self.admin)
        delete_url = reverse("academics:delete_subject", args=[unused.pk])
        self.assertEqual(self.client.get(delete_url, **HOST).status_code, 405)
        self.assertEqual(
            self.client.post(
                reverse("academics:delete_subject", args=[self.english.pk]),
                **HOST,
            ).status_code,
            302,
        )
        self.assertTrue(Subject.objects.filter(pk=self.english.pk).exists())
        self.assertEqual(self.client.post(delete_url, **HOST).status_code, 302)
        self.assertFalse(Subject.objects.filter(pk=unused.pk).exists())
        self.assertTrue(ClassSubject.objects.filter(pk=used.pk).exists())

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

    def test_grading_hub_shows_two_tabs(self):
        self.client.force_login(self.admin)
        page = self.client.get("/grading/", **HOST)
        self.assertContains(page, "درجات وصحائف الشهرية")
        self.assertContains(page, "رصد درجات المواد")
        self.assertContains(page, "اعتماد وطباعة الصحائف")
        self.assertContains(page, "/grades/entry/")
        self.client.force_login(self.teacher)
        teacher_page = self.client.get("/grading/", **HOST)
        self.assertContains(teacher_page, "رصد درجات المواد")
        self.assertNotContains(teacher_page, "اعتماد وطباعة الصحائف")

    def test_exams_coordinator_opens_hub_and_is_blocked_from_admin_only_screens(self):
        self.client.force_login(self.exams)
        home = self.client.get("/welcome/", **HOST)
        self.assertContains(home, "منسق الامتحانات")
        self.assertNotContains(home, "د.ل")
        self.assertEqual(self.client.get("/grading/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/grades/entry/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/reports/monthly/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/grading/settings/", **HOST).status_code, 403)
        self.assertEqual(self.client.get("/fees/", **HOST).status_code, 403)

    def test_teacher_sees_only_assigned_students_and_other_roles_are_blocked(self):
        self._subject_row(self.english, self.year, self.school_class, "40.000")
        save_assignment(self.admin, self.year, self.section, self.english, self.program, self.teacher, False, None)
        term = GradingTerm.objects.create(academic_year=self.year, name="الأول", position=0)
        month = GradingMonth.objects.create(
            academic_year=self.year,
            term=term,
            name="تشرين",
            start_date=date(2042, 10, 1),
            end_date=date(2042, 10, 31),
            status=GradingMonth.Status.OPEN,
        )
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
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get("/grading/mine/", **HOST).status_code, 200)
        entry = self.client.get(
            f"/grading/entry/{month.pk}/{self.section.pk}/{self.program.pk}/{self.english.pk}/",
            **HOST,
        )
        self.assertEqual(entry.status_code, 200)
        admin_section = self.client.get(f"/grading/mine/sections/{self.other_section.pk}/", **HOST)
        self.assertEqual(admin_section.status_code, 200)
        self.assertContains(admin_section, other.full_name)
        admin_student = self.client.get(f"/grading/mine/students/{other.pk}/", **HOST)
        self.assertEqual(admin_student.status_code, 200)
        self.assertContains(admin_student, other.full_name)
        self.client.force_login(self.guardian)
        self.assertEqual(self.client.get("/grading/mine/", **HOST).status_code, 403)
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/grading/", **HOST).status_code, 403)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/grading/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/grading/settings/", **HOST).status_code, 403)
