"""نشر الصحيفة الشهرية: اللقطة، البوابة، والملفات."""

from datetime import date
from decimal import Decimal

import pypdfium2 as pdfium
from django.db import connection
from django.test import TestCase

from apps.academics.grading import program_total_max
from apps.academics.marks import approve_set, round_for_display, student_month_summary
from apps.academics.models import (
    AcademicYear,
    AuditLog,
    ClassSection,
    ClassSubject,
    EvaluationItem,
    EvaluationMark,
    EvaluationSet,
    GradingMonth,
    GradingTerm,
    Mark,
    MarkSet,
    Program,
    RatingLabel,
    RatingScale,
    ReportAcknowledgement,
    ReportNoticeTemplate,
    ReportSnapshot,
    ReportTemplate,
    SchoolClass,
    SchoolSetting,
    Subject,
)
from apps.academics.sheets import PORTAL_KEY, SheetError, notice_text, program_rows, yearly_sheet
from apps.accounts.models import GuardianProfile, User
from apps.finance.billing import CURRENT_YEAR_KEY
from apps.students.models import AttendanceMark, Enrollment, Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class MonthlySheetTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("sheet-admin", "sheet-admin@example.com", "pass", role=User.Role.ADMIN, first_name="مدير")
        self.registrar = User.objects.create_user("sheet-reg", "sheet-reg@example.com", "pass", role=User.Role.REGISTRAR, first_name="مسجل")
        self.exams = User.objects.create_user("sheet-exams", "sheet-exams@example.com", "pass", role=User.Role.EXAMS, first_name="نسقة")
        self.teacher = User.objects.create_user("sheet-teacher", "sheet-teacher@example.com", "pass", role=User.Role.TEACHER)
        self.finance = User.objects.create_user("sheet-fin", "sheet-fin@example.com", "pass", role=User.Role.FINANCE)
        self.guardian = User.objects.create_user("sheet-guard", "sheet-guard@example.com", "pass", role=User.Role.GUARDIAN)
        self.other_guardian = User.objects.create_user("sheet-other", "sheet-other@example.com", "pass", role=User.Role.GUARDIAN)
        _role("admin")
        self.school_class = SchoolClass.objects.order_by("sort_order", "id").first()
        self.year = AcademicYear.objects.create(
            name="صحيفة-2091",
            start_year=2091,
            start_date=date(2091, 9, 1),
            end_date=date(2092, 6, 30),
        )
        SchoolSetting.objects.update_or_create(key=CURRENT_YEAR_KEY, defaults={"value": str(self.year.pk)})
        self.ministry = Program.objects.create(title="وزارة الاختبار", direction=Program.Direction.RTL, show_total=True, position=0)
        self.international = Program.objects.create(title="International", direction=Program.Direction.LTR, show_total=False, position=1)
        self.club = Program.objects.create(title="Club", direction=Program.Direction.LTR, show_total=True, position=2)
        self.calc = Subject.objects.create(name="حساب", grading_type=Subject.GradingType.NUMERIC)
        self.skip = Subject.objects.create(name="إعفاء", grading_type=Subject.GradingType.NUMERIC)
        self.away = Subject.objects.create(name="غياب", grading_type=Subject.GradingType.NUMERIC)
        self.blank = Subject.objects.create(name="ناقص", grading_type=Subject.GradingType.NUMERIC)
        self.behavior = Subject.objects.create(name="سلوك", grading_type=Subject.GradingType.RATING)
        self.english = Subject.objects.create(name="English World", grading_type=Subject.GradingType.NUMERIC)
        self.italian = Subject.objects.create(name="Matemàtica", grading_type=Subject.GradingType.NUMERIC)
        self.scale = RatingScale.objects.create(name="سلم صحيفة")
        self.label = RatingLabel.objects.create(scale=self.scale, text="ممتاز", position=0)
        self.rows = {
            self.calc: self._subject(self.ministry, self.calc, "20.000"),
            self.skip: self._subject(self.ministry, self.skip, "10.000"),
            self.away: self._subject(self.ministry, self.away, "10.000"),
            self.blank: self._subject(self.ministry, self.blank, "5.000"),
            self.behavior: self._subject(self.ministry, self.behavior, None, self.scale),
            self.english: self._subject(self.international, self.english, "30.000"),
            self.italian: self._subject(self.club, self.italian, "10.000"),
        }
        self.section = ClassSection.objects.create(year=self.year, school_class=self.school_class, name="أ")
        term = GradingTerm.objects.create(academic_year=self.year, name="الأول", position=0)
        self.month = GradingMonth.objects.create(
            academic_year=self.year, term=term, name="أكتوبر", start_date=date(2091, 10, 1), end_date=date(2091, 10, 31)
        )
        self.later = GradingMonth.objects.create(
            academic_year=self.year, term=term, name="نوفمبر", start_date=date(2091, 11, 1), end_date=date(2091, 11, 30)
        )
        self.family = self._family("0917000001")
        self.other_family = self._family("0917000002")
        GuardianProfile.objects.create(user=self.guardian, family=self.family, full_name="ولي الصحيفة", relation=GuardianProfile.Relation.FATHER)
        GuardianProfile.objects.create(user=self.other_guardian, family=self.other_family, full_name="ولي آخر", relation=GuardianProfile.Relation.FATHER)
        self.student = self._student(self.family, "داخل", "0917000011")
        self.sibling = self._student(self.family, "أخ", "0917000012")
        self.outsider = self._student(self.other_family, "غريب", "0917000013")
        self.left = self._student(self.family, "منسحب", "0917000014")
        enrollment = Enrollment.objects.get(student=self.left, academic_year=self.year)
        enrollment.status = Enrollment.Status.WITHDRAWN
        enrollment.ended_on = date(2091, 9, 1)
        enrollment.save(update_fields=["status", "ended_on"])
        self.absence = EvaluationItem.objects.create(
            academic_year=self.year, school_class=self.school_class, name="أيام الغياب", source="absence", position=0
        )
        self.participation = EvaluationItem.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            name="المشاركة",
            rating_scale=self.scale,
            position=1,
        )
        self._marks(self.student)
        AttendanceMark.objects.create(student=self.student, day=date(2091, 10, 4), status=AttendanceMark.Status.ABSENT)
        self._approve(self.month)

    def _family(self, phone):
        return Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name="صحيفة",
            mother_name="فاطمة",
            father_phone=phone,
            whatsapp_number=phone,
            address="طرابلس",
        )

    def _student(self, family, name, phone):
        student = Student.objects.create(
            given_name=name,
            father_name="أحمد",
            grandfather_name="علي",
            family_name="صحيفة",
            mother_name="فاطمة",
            father_phone=phone,
            mother_phone="0927000099",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            national_id=f"SH-{phone}",
            gender=Student.Gender.FEMALE,
            birth_date=date(2018, 4, 2),
            grade=self.school_class.legacy_code or "nursery",
            registration_year=2091,
            annual_fee=Decimal("0.000"),
            school_class=self.school_class,
            section=self.section,
            seat_number=f"SH-{name}",
            family=family,
            status=Student.Status.ACTIVE,
        )
        Enrollment.objects.filter(student=student, academic_year=self.year).update(started_on=date(2091, 9, 1))
        return student

    def _subject(self, program, subject, grade, scale=None):
        return ClassSubject.objects.create(
            academic_year=self.year,
            school_class=self.school_class,
            program=program,
            subject=subject,
            final_grade=None if grade is None else Decimal(grade),
            rating_scale=scale,
        )

    def _marks(self, student):
        Mark.objects.create(student=student, class_subject=self.rows[self.calc], month=self.month, state=Mark.State.ENTERED, value=Decimal("10.000"))
        Mark.objects.create(student=student, class_subject=self.rows[self.skip], month=self.month, state=Mark.State.EXEMPT)
        Mark.objects.create(student=student, class_subject=self.rows[self.away], month=self.month, state=Mark.State.ABSENT)
        Mark.objects.create(student=student, class_subject=self.rows[self.behavior], month=self.month, state=Mark.State.ENTERED, rating_label=self.label)
        Mark.objects.create(student=student, class_subject=self.rows[self.english], month=self.month, state=Mark.State.ENTERED, value=Decimal("15.000"))
        Mark.objects.create(student=student, class_subject=self.rows[self.italian], month=self.month, state=Mark.State.ENTERED, value=Decimal("8.000"))
        EvaluationMark.objects.create(student=student, item=self.participation, month=self.month, rating_label=self.label)

    def _approve(self, month):
        for row in ClassSubject.objects.filter(academic_year=self.year, school_class=self.school_class):
            mark_set, _created = MarkSet.objects.get_or_create(section=self.section, class_subject=row, month=month)
            if mark_set.status != MarkSet.Status.APPROVED:
                approve_set(self.exams, mark_set, None)
        evaluation, _created = EvaluationSet.objects.get_or_create(section=self.section, month=month)
        if evaluation.status != EvaluationSet.Status.APPROVED:
            approve_set(self.exams, evaluation, None)

    def _publish(self):
        self.client.force_login(self.registrar)
        response = self.client.post(f"/grading/sheets/publish/{self.section.pk}/{self.month.pk}/", **HOST)
        self.assertEqual(response.status_code, 302)
        return response

    def test_snapshot_layout_files_and_scope(self):
        self.client.force_login(self.registrar)
        preview = self.client.get(f"/grading/sheets/publish/{self.section.pk}/{self.month.pk}/", **HOST)
        self.assertContains(preview, "أخ")
        self.assertContains(preview, "منسحب")
        self.assertNotContains(preview, "متوسط الشعبة")
        self.client.force_login(self.exams)
        self.assertEqual(self.client.post(f"/grading/sheets/publish/{self.section.pk}/{self.month.pk}/", **HOST).status_code, 403)
        self._publish()
        self.assertFalse(ReportSnapshot.objects.filter(student=self.left).exists())
        self.assertTrue(ReportSnapshot.objects.filter(student=self.sibling, is_current=True).exists())
        snapshot = ReportSnapshot.objects.get(student=self.student, month=self.month)
        titles = [row["title"] for row in snapshot.payload["programs"]]
        self.assertEqual(titles, ["وزارة الاختبار", "International", "Club"])
        directions = {row["title"]: row["direction"] for row in snapshot.payload["programs"]}
        self.assertEqual(directions["Club"], "ltr")
        self.assertTrue(snapshot.payload["programs"][2]["show_total"])
        stored = snapshot.payload["programs"][0]["subjects"]
        by_name = {row["name"]: row["display"] for row in stored}
        self.assertEqual(by_name["إعفاء"], "معفى")
        self.assertEqual(by_name["غياب"], "غائب")
        self.assertEqual(by_name["ناقص"], "—")
        self.assertEqual(by_name["سلوك"], "ممتاز")
        summary = student_month_summary(self.student, self.month, self.ministry)
        self.assertEqual(snapshot.payload["programs"][0]["total"]["display"], format(summary["display_total"], "f"))
        Mark.objects.filter(student=self.student, class_subject=self.rows[self.calc]).update(value=Decimal("19.000"))
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.payload["programs"][0]["subjects"][0]["display"], by_name["حساب"])
        self.client.force_login(self.guardian)
        home = self.client.get("/parents/", **HOST)
        self.assertContains(home, "جديدة")
        self.assertContains(home, "الصحيفة الشهرية")
        self.assertNotContains(home, ">الكشوف<")
        page = self.client.get(f"/parents/sheets/{self.student.pk}/", **HOST)
        self.assertContains(page, "وزارة الاختبار")
        self.assertContains(page, "International")
        self.assertContains(page, "Club")
        self.assertContains(page, 'dir="ltr"')
        self.assertContains(page, "معفى")
        self.assertContains(page, "غائب")
        self.assertContains(page, "ممتاز")
        self.assertContains(page, "—")
        self.assertContains(page, "Matemàtica")
        self.assertContains(page, "Subject")
        self.assertContains(page, "Final Grade")
        self.assertContains(page, "المواد الدراسية")
        self.assertContains(page, "تم الاطلاع")
        self.assertContains(page, format(summary["display_total"], "f"))
        self.assertContains(page, "أيام الغياب")
        self.assertNotContains(page, "متوسط الشعبة")
        self.assertNotContains(page, ">الترتيب<")
        self.client.get(f"/parents/sheets/{self.sibling.pk}/", **HOST)
        again = self.client.get("/parents/", **HOST)
        self.assertNotContains(again, "جديدة")
        pdf = self.client.get(f"/parents/sheets/{self.student.pk}/pdf/", **HOST)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertIn(b"sheet-%d.pdf" % self.student.pk, pdf["Content-Disposition"].encode())
        document = pdfium.PdfDocument(pdf.content)
        text = document[0].get_textpage().get_text_bounded()
        document.close()
        self.assertIn("International", text)
        self.assertIn("Club", text)
        self.assertIn("Matemàtica", text)
        image = self.client.get(f"/parents/sheets/{self.student.pk}/png/", **HOST)
        self.assertTrue(image.content.startswith(b"\x89PNG"))
        self.assertIn(b"sheet-%d.png" % self.student.pk, image["Content-Disposition"].encode())
        self.client.force_login(self.other_guardian)
        self.assertEqual(self.client.get(f"/parents/sheets/{self.student.pk}/", **HOST).status_code, 404)
        self.assertEqual(self.client.get(f"/parents/sheets/{self.student.pk}/pdf/", **HOST).status_code, 404)
        self.assertEqual(self.client.get(f"/parents/sheets/{self.student.pk}/png/", **HOST).status_code, 404)
        for user in (self.teacher, self.finance):
            self.client.force_login(user)
            self.assertEqual(self.client.get(f"/grading/sheets/student/{self.student.pk}/", **HOST).status_code, 403, user.role)
            self.assertEqual(self.client.get(f"/grading/sheets/student/{self.student.pk}/pdf/", **HOST).status_code, 403, user.role)
        self.assertTrue(AuditLog.objects.filter(action="publish_sheets", actor=self.registrar).exists())
        _role("admin")
        SchoolSetting.objects.filter(key="report_batch_row_cap").update(value="1")
        self.client.force_login(self.registrar)
        batch = self.client.get(f"/grading/sheets/batch/{self.section.pk}/{self.year.pk}/", **HOST)
        self.assertIn(b"sheets-%d.pdf" % self.section.pk, batch["Content-Disposition"].encode())
        document = pdfium.PdfDocument(batch.content)
        self.assertEqual(len(document), 1)
        document.close()
        blank = self.client.get(f"/grading/sheets/blank/{self.year.pk}/{self.school_class.pk}/", **HOST)
        self.assertTrue(blank.content.startswith(b"%PDF"))
        self.assertIn(b"blank-%d.pdf" % self.school_class.pk, blank["Content-Disposition"].encode())

    def test_reissue_keeps_acknowledgement_and_portal_url(self):
        self._publish()
        self.client.force_login(self.guardian)
        self.client.get(f"/parents/sheets/{self.student.pk}/", **HOST)
        self.client.post(f"/parents/sheets/{self.student.pk}/ack/", **HOST)
        old = ReportSnapshot.objects.get(student=self.student, month=self.month, version=1)
        self.assertTrue(ReportAcknowledgement.objects.filter(snapshot=old, guardian_name="ولي الصحيفة").exists())
        self.assertTrue(AuditLog.objects.filter(action="acknowledge_sheet", actor=self.guardian).exists())
        self._marks_for_later()
        self._approve(self.later)
        self.client.force_login(self.registrar)
        self.client.post(f"/grading/sheets/publish/{self.section.pk}/{self.later.pk}/", **HOST)
        page = self.client.get(f"/grading/sheets/student/{self.student.pk}/", **HOST)
        self.assertContains(page, "أكتوبر")
        self.assertContains(page, "نوفمبر")
        self.client.force_login(self.exams)
        reissued = self.client.post(
            f"/grading/sheets/student/{self.student.pk}/reissue/",
            {"month": self.month.pk, "reason": "تصحيح درجة"},
            **HOST,
        )
        self.assertEqual(reissued.status_code, 302)
        old.refresh_from_db()
        self.assertFalse(old.is_current)
        self.assertTrue(ReportAcknowledgement.objects.filter(snapshot=old, guardian=self.guardian).exists())
        current = ReportSnapshot.objects.get(student=self.student, month=self.month, is_current=True)
        self.assertEqual(current.version, 2)
        self.assertFalse(current.acknowledgements.exists())
        self.client.force_login(self.guardian)
        revised = self.client.get(f"/parents/sheets/{self.student.pk}/?month={self.month.pk}", **HOST)
        self.assertContains(revised, "نسخة معدّلة")
        self.assertContains(revised, "ولي الصحيفة")
        self.assertContains(revised, "النسخة 1")
        self.assertContains(revised, "تم الاطلاع")
        self.client.post(f"/parents/sheets/{self.student.pk}/ack/", **HOST)
        current.refresh_from_db()
        self.assertTrue(current.acknowledgements.filter(guardian=self.guardian, guardian_name="ولي الصحيفة").exists())
        self.assertTrue(ReportAcknowledgement.objects.filter(snapshot=old, guardian=self.guardian).exists())
        kept = self.client.get(f"/parents/sheets/{self.student.pk}/?month={self.month.pk}", **HOST)
        self.assertContains(kept, "نسخة معدّلة")
        self.assertContains(kept, "اطلاع ولي الصحيفة على النسخة 1")
        self.client.force_login(self.registrar)
        notify = self.client.get(f"/grading/sheets/notify/?month={self.month.pk}", **HOST)
        self.assertContains(notify, "يشير إلى هذا الجهاز")
        with self.assertRaises(SheetError):
            notice_text(self.student, self.month)
        _role("admin")
        SchoolSetting.objects.update_or_create(key=PORTAL_KEY, defaults={"value": "http://127.0.0.1:8000"})
        with self.assertRaises(SheetError):
            notice_text(self.student, self.month)
        SchoolSetting.objects.update_or_create(key=PORTAL_KEY, defaults={"value": "http://localhost/parents"})
        with self.assertRaises(SheetError):
            notice_text(self.student, self.month)
        SchoolSetting.objects.filter(key=PORTAL_KEY).update(value="https://parents.example")
        text = notice_text(self.student, self.month)
        self.assertIn("https://parents.example/parents/login/", text)
        self.assertIn("داخل", text)
        self.assertNotIn("10.000", text)
        self.assertNotIn("19.000", text)
        self.client.force_login(self.registrar)
        linked = self.client.get(f"/grading/sheets/notify/?month={self.month.pk}", **HOST)
        self.assertContains(linked, "https://wa.me/")
        self.assertNotContains(linked, "10.000")
        current = ReportSnapshot.objects.get(student=self.student, month=self.month, is_current=True)
        posted = self.client.post(
            "/grading/sheets/notify/",
            {"month": self.month.pk, "snapshot": current.pk},
            **HOST,
        )
        self.assertEqual(posted.status_code, 302)
        told = self.client.get(f"/grading/sheets/notify/?month={self.month.pk}", **HOST)
        self.assertTrue(self._row_says(told, "داخل", "أُبلغ من قبل"))
        self.assertFalse(self._row_says(told, "أخ", "أُبلغ من قبل"))
        other_month = self.client.get(f"/grading/sheets/notify/?month={self.later.pk}", **HOST)
        self.assertFalse(self._row_says(other_month, "داخل", "أُبلغ من قبل"))
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(f"/grading/sheets/notify/?month={self.month.pk}", **HOST).status_code, 403)
        self.assertTrue(AuditLog.objects.filter(action="reissue_sheets", actor=self.exams).exists())

    def _marks_for_later(self):
        for student in (self.student, self.sibling):
            for subject, row in self.rows.items():
                if subject.grading_type == Subject.GradingType.RATING:
                    Mark.objects.create(student=student, class_subject=row, month=self.later, state=Mark.State.ENTERED, rating_label=self.label)
                elif subject == self.blank:
                    continue
                else:
                    Mark.objects.create(student=student, class_subject=row, month=self.later, state=Mark.State.ENTERED, value=Decimal("1.000"))
            EvaluationMark.objects.create(student=student, item=self.participation, month=self.later, rating_label=self.label)

    def _row_says(self, response, name, text):
        html = response.content.decode()
        for chunk in html.split("<li>")[1:]:
            if name in chunk.split("</li>", 1)[0]:
                return text in chunk.split("</li>", 1)[0]
        return False

    def _template_form(self, **overrides):
        template = ReportTemplate.objects.get()
        notice = ReportNoticeTemplate.objects.get()
        data = {
            "header_lines": template.header_lines,
            "title": template.title,
            "subject_heading": template.subject_heading,
            "final_heading": template.final_heading,
            "subject_heading_ltr": template.subject_heading_ltr,
            "final_heading_ltr": template.final_heading_ltr,
            "evaluation_title": template.evaluation_title,
            "block_order": template.block_order,
            "signoff_admin": template.signoff_admin,
            "signoff_exams": template.signoff_exams,
            "signoff_parent": template.signoff_parent,
            "batch_cap": "40",
            "portal_base": "",
            "notice_body": notice.body,
        }
        if template.show_evaluation:
            data["show_evaluation"] = "1"
        if template.show_signoff:
            data["show_signoff"] = "1"
        if template.show_average:
            data["show_average"] = "1"
        if template.show_rank:
            data["show_rank"] = "1"
        for key, value in overrides.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        return data

    def test_admin_edits_seeded_report_template(self):
        template = ReportTemplate.objects.get()
        self.assertEqual(template.title, "تقرير تقييم شهري")
        self.assertIn("وزارة التربية والتعليم", template.header_lines)
        self.assertTrue(template.show_evaluation)
        self.assertTrue(template.show_signoff)
        self.assertFalse(template.show_average)
        self.assertFalse(template.show_rank)
        self.assertEqual(template.block_order, "programs,evaluation,signoff")
        self.assertEqual(template.signoff_admin, "الإدارة المدرسية")
        self.assertEqual(template.signoff_exams, "منسقة الامتحانات")
        self.assertEqual(template.signoff_parent, "ولي الامر")
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/grading/sheets/template/", **HOST).status_code, 403)
        self.client.force_login(self.admin)
        saved = self.client.post(
            "/grading/sheets/template/",
            self._template_form(
                header_lines="سطر ترويسة جديد",
                title="كشف معدّل",
                block_order="signoff,programs,evaluation",
                signoff_admin="ختم الإدارة",
                show_evaluation=None,
            ),
            **HOST,
        )
        self.assertEqual(saved.status_code, 302, saved.content[:400])
        template.refresh_from_db()
        self.assertEqual(template.version, 2)
        self.assertFalse(template.show_evaluation)
        self._publish()
        snapshot = ReportSnapshot.objects.get(student=self.student, month=self.month)
        self.assertEqual(snapshot.payload["template"]["title"], "كشف معدّل")
        self.assertEqual(snapshot.payload["template"]["block_order"], ["signoff", "programs", "evaluation"])
        self.assertFalse(snapshot.payload["template"]["show_evaluation"])
        self.client.force_login(self.guardian)
        page = self.client.get(f"/parents/sheets/{self.student.pk}/", **HOST)
        body = page.content.decode()
        self.assertContains(page, "سطر ترويسة جديد")
        self.assertContains(page, "كشف معدّل")
        self.assertContains(page, "ختم الإدارة")
        self.assertNotContains(page, "أيام الغياب")
        self.assertLess(body.find("ختم الإدارة"), body.find("وزارة الاختبار"))
        self.client.force_login(self.admin)
        self.client.post("/grading/sheets/template/", self._template_form(title="عنوان لاحق"), **HOST)
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.payload["template"]["title"], "كشف معدّل")

    def test_issued_sheet_keeps_subjects_grades_and_labels(self):
        self._publish()
        snapshot = ReportSnapshot.objects.get(student=self.student, month=self.month)
        stored = snapshot.payload["programs"][0]["subjects"]
        by_name = {row["name"]: row for row in stored}
        self.assertEqual(by_name["حساب"]["display"], "10.00")
        final = by_name["حساب"]["final"]
        self.assertEqual(by_name["سلوك"]["display"], "ممتاز")
        Subject.objects.filter(pk=self.calc.pk).update(name="مادة معدلة")
        ClassSubject.objects.filter(pk=self.rows[self.calc].pk).update(final_grade=Decimal("99.000"))
        RatingLabel.objects.filter(pk=self.label.pk).update(text="ضعيف")
        Mark.objects.filter(student=self.student, class_subject=self.rows[self.calc]).update(value=Decimal("19.000"))
        snapshot.refresh_from_db()
        again = {row["name"]: row for row in snapshot.payload["programs"][0]["subjects"]}
        self.assertEqual(again["حساب"]["display"], "10.00")
        self.assertEqual(again["حساب"]["final"], final)
        self.assertEqual(again["سلوك"]["display"], "ممتاز")
        self.client.force_login(self.guardian)
        page = self.client.get(f"/parents/sheets/{self.student.pk}/", **HOST)
        self.assertContains(page, "حساب")
        self.assertContains(page, final)
        self.assertContains(page, "ممتاز")
        self.assertNotContains(page, "مادة معدلة")
        self.assertNotContains(page, "99.00")
        self.assertNotContains(page, "ضعيف")
        self.assertNotContains(page, "19.00")

    def test_unpublished_month_stays_blank(self):
        self._publish()
        sheet = yearly_sheet(self.student)
        blank = {column["month_name"]: column["blank"] for column in sheet["columns"]}
        self.assertFalse(blank["أكتوبر"])
        self.assertTrue(blank["نوفمبر"])
        table = next(row for row in program_rows(sheet) if row["title"] == "وزارة الاختبار")
        cells = {row["name"]: row["cells"] for row in table["rows"]}
        self.assertEqual(cells["حساب"], ["10.00", ""])
        self.assertEqual(cells["إعفاء"], ["معفى", ""])
        self.assertEqual(cells["غياب"], ["غائب", ""])
        self.assertEqual(cells["ناقص"], ["—", ""])
        self.assertEqual(cells["سلوك"], ["ممتاز", ""])
        self.client.force_login(self.guardian)
        page = self.client.get(f"/parents/sheets/{self.student.pk}/", **HOST)
        self.assertContains(page, "نوفمبر")
        self.assertEqual(page.content.decode().count("معفى"), 1)

    def test_totals_follow_summary_and_program_max(self):
        self._publish()
        snapshot = ReportSnapshot.objects.get(student=self.student, month=self.month)
        ministry = snapshot.payload["programs"][0]
        summary = student_month_summary(self.student, self.month, self.ministry)
        base = program_total_max(self.school_class, self.year, self.ministry)
        exempt = self.rows[self.skip].final_grade
        self.assertEqual(summary["maximum"], (base - exempt).quantize(Decimal("0.001")))
        self.assertEqual(ministry["total"]["display"], format(summary["display_total"], "f"))
        self.assertEqual(ministry["total"]["maximum"], format(summary["display_maximum"], "f"))
        club = snapshot.payload["programs"][2]
        club_summary = student_month_summary(self.student, self.month, self.club)
        self.assertEqual(club_summary["maximum"], program_total_max(self.school_class, self.year, self.club))
        self.assertEqual(club["total"]["display"], format(club_summary["display_total"], "f"))
        self.assertIsNone(snapshot.payload["programs"][1]["total"])

    def test_average_and_rank_when_template_enables_them(self):
        self.client.force_login(self.admin)
        saved = self.client.post(
            "/grading/sheets/template/",
            self._template_form(show_average="1", show_rank="1"),
            **HOST,
        )
        self.assertEqual(saved.status_code, 302, saved.content[:400])
        self._publish()
        snapshot = ReportSnapshot.objects.get(student=self.student, month=self.month)
        ministry = snapshot.payload["programs"][0]
        totals = [
            student_month_summary(person, self.month, self.ministry)["total"]
            for person in month_roster_people(self)
        ]
        raw = sum(totals, Decimal("0")) / Decimal(len(totals))
        shown = round_for_display(raw)
        self.assertEqual(ministry["average"], format(shown, "f"))
        self.assertEqual(ministry["rank"], "1")
        self.client.force_login(self.guardian)
        page = self.client.get(f"/parents/sheets/{self.student.pk}/", **HOST)
        self.assertContains(page, "متوسط الشعبة")
        self.assertContains(page, ">الترتيب<")
        self.assertContains(page, format(shown, "f"))

    def test_withdrawn_child_keeps_an_issued_sheet(self):
        mid = self._student(self.family, "منتصف", "0917000015")
        enrollment = Enrollment.objects.get(student=mid, academic_year=self.year)
        enrollment.status = Enrollment.Status.WITHDRAWN
        enrollment.ended_on = date(2091, 10, 15)
        enrollment.save(update_fields=["status", "ended_on"])
        mid.status = Student.Status.WITHDRAWN
        mid.save(update_fields=["status"])
        self._publish()
        self.assertTrue(ReportSnapshot.objects.filter(student=mid, month=self.month, is_current=True).exists())
        self.assertFalse(ReportSnapshot.objects.filter(student=self.left).exists())
        self.student.status = Student.Status.WITHDRAWN
        self.student.save(update_fields=["status"])
        self.client.force_login(self.guardian)
        home = self.client.get("/parents/", **HOST)
        self.assertContains(home, "سابقًا")
        self.assertContains(home, "داخل")
        listed = self.client.get("/parents/sheets/", **HOST)
        self.assertContains(listed, "داخل")
        page = self.client.get(f"/parents/sheets/{self.student.pk}/", **HOST)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "تم الاطلاع")
        pdf = self.client.get(f"/parents/sheets/{self.student.pk}/pdf/", **HOST)
        png = self.client.get(f"/parents/sheets/{self.student.pk}/png/", **HOST)
        self.assertEqual(pdf.status_code, 200)
        self.assertIn(b"sheet-%d.pdf" % self.student.pk, pdf["Content-Disposition"].encode())
        self.assertEqual(png.status_code, 200)
        self.assertIn(b"sheet-%d.png" % self.student.pk, png["Content-Disposition"].encode())
        self.client.force_login(self.other_guardian)
        self.assertEqual(self.client.get(f"/parents/sheets/{self.student.pk}/", **HOST).status_code, 404)
        self.assertEqual(self.client.get(f"/parents/sheets/{self.student.pk}/pdf/", **HOST).status_code, 404)
        self.assertEqual(self.client.get(f"/parents/sheets/{self.student.pk}/png/", **HOST).status_code, 404)

    def test_unacknowledged_list_drops_a_child_after_ack(self):
        self._publish()
        self.client.force_login(self.registrar)
        pending = self.client.get(f"/grading/sheets/pending/?month={self.month.pk}", **HOST)
        self.assertContains(pending, "لم يطّلعوا")
        self.assertContains(pending, "داخل")
        self.client.force_login(self.guardian)
        self.client.post(f"/parents/sheets/{self.student.pk}/ack/", **HOST)
        self.client.force_login(self.registrar)
        later = self.client.get(f"/grading/sheets/pending/?month={self.month.pk}", **HOST)
        self.assertNotContains(later, "داخل")
        self.assertContains(later, "أخ")
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get("/grading/sheets/pending/", **HOST).status_code, 403)
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/grading/sheets/pending/", **HOST).status_code, 403)

    def test_registrar_prints_and_only_admin_or_exams_reissue(self):
        self._publish()
        self.client.force_login(self.registrar)
        pdf = self.client.get(f"/grading/sheets/student/{self.student.pk}/pdf/", **HOST)
        self.assertEqual(pdf.status_code, 200)
        self.assertIn(b"sheet-%d.pdf" % self.student.pk, pdf["Content-Disposition"].encode())
        denied = self.client.post(
            f"/grading/sheets/student/{self.student.pk}/reissue/",
            {"month": self.month.pk, "reason": "لا"},
            **HOST,
        )
        self.assertEqual(denied.status_code, 403)
        self.client.force_login(self.admin)
        issued = self.client.post(
            f"/grading/sheets/student/{self.student.pk}/reissue/",
            {"month": self.month.pk, "reason": "تصحيح إداري"},
            **HOST,
        )
        self.assertEqual(issued.status_code, 302)
        current = ReportSnapshot.objects.get(student=self.student, month=self.month, is_current=True)
        self.assertEqual(current.version, 2)
        self.assertTrue(AuditLog.objects.filter(action="reissue_sheets", actor=self.admin).exists())
        self.assertTrue(AuditLog.objects.filter(action="publish_sheets", actor=self.registrar).exists())


def month_roster_people(case):
    return (case.student, case.sibling, case.outsider)
