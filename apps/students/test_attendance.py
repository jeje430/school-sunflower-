"""الحضور اليومي: يوم الدراسة، المهلة، والعدّ من العلامات المحفوظة فقط."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import unquote

from django.db import connection
from django.test import TestCase

from apps.academics.models import AcademicYear, AuditLog, ClassSection, Holiday, MonthlyReport, SchoolClass, SchoolSetting
from apps.academics.profile import format_when
from apps.accounts.models import GuardianProfile, User
from apps.students.attendance import attendance_summary
from apps.students.models import AttendanceMark, Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}
TODAY = date(2026, 10, 25)


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


class AttendanceTests(TestCase):
    def setUp(self):
        self.clocks = [
            patch("apps.students.attendance.school_today", return_value=TODAY),
            patch("apps.accounts.attendance_views.school_today", return_value=TODAY),
            patch("apps.accounts.parent_views.school_today", return_value=TODAY),
        ]
        for item in self.clocks:
            item.start()
        _role("admin")
        self.admin = User.objects.create_user(
            "att-admin", "att-admin@example.com", "pass", role=User.Role.ADMIN, first_name="مدير", last_name="الحضور"
        )
        self.registrar = User.objects.create_user(
            "att-reg", "att-reg@example.com", "pass", role=User.Role.REGISTRAR, first_name="مسجل", last_name="الحضور"
        )
        self.general = User.objects.create_user(
            "att-general", "att-general@example.com", "pass", role=User.Role.GENERAL_STAFF
        )
        self.finance = User.objects.create_user("att-fin", "att-fin@example.com", "pass", role=User.Role.FINANCE)
        self.teacher = User.objects.create_user("att-teacher", "att-teacher@example.com", "pass", role=User.Role.TEACHER)
        self.year = AcademicYear.objects.create(name="2040-2041", start_year=2040)
        self.nursery = SchoolClass.objects.get(legacy_code="nursery")
        self.plain = SchoolClass.objects.create(name="صف بلا شعب", sort_order=80)
        self.section = ClassSection.objects.create(year=self.year, school_class=self.nursery, name="أ")
        self.other_section = ClassSection.objects.create(year=self.year, school_class=self.nursery, name="ب")
        self.family = Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name="الحضور",
            mother_name="فاطمة",
            father_phone="0913000000",
            address="طرابلس",
            whatsapp_number="218913000000",
        )
        self.other = Family.objects.create(
            father_name="سالم",
            grandfather_name="عمر",
            family_name="أخرى",
            mother_name="مريم",
            father_phone="0913000001",
            address="طرابلس",
        )
        self.child = self._student(self.family, "يوسف", "A-1", self.nursery, self.section)
        self.sibling = self._student(self.family, "ليلى", "A-2", self.nursery, self.section)
        self.plain_child = self._student(self.family, "بلاشعبة", "A-3", self.plain, None)
        self.outsider = self._student(self.other, "طفل-آخر", "A-4", self.nursery, self.other_section)
        self.guardian = User.objects.create_user(
            "g-att-parent", "att-parent@example.com", "pass", role=User.Role.GUARDIAN
        )
        GuardianProfile.objects.create(
            user=self.guardian,
            family=self.family,
            full_name="ولي الحضور",
            relation=GuardianProfile.Relation.FATHER,
        )

    def tearDown(self):
        for item in self.clocks:
            item.stop()

    def _student(self, family, name, seat, school_class, section):
        return Student.objects.create(
            given_name=name,
            father_name=family.father_name,
            grandfather_name=family.grandfather_name,
            family_name=family.family_name,
            mother_name=family.mother_name,
            father_phone=family.father_phone,
            mother_phone="0923000000",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            gender=Student.Gender.MALE,
            birth_date=date(2016, 1, 2),
            grade=school_class.legacy_code or "nursery",
            registration_year=2040,
            annual_fee=Decimal("0.000"),
            school_class=school_class,
            section=section,
            seat_number=seat,
            family=family,
            status=Student.Status.ACTIVE,
        )

    def _save(self, user, day, school_class, section, statuses, reason=""):
        self.client.force_login(user)
        payload = {
            "action": "save",
            "day": day.isoformat(),
            "school_class": school_class.pk,
            "edit_reason": reason,
        }
        if section is not None:
            payload["section"] = section.pk
        payload.update(statuses)
        return self.client.post("/attendance/", payload, **HOST)

    def test_only_school_days_can_be_marked_and_the_summary_ignores_blanks(self):
        friday = TODAY - timedelta(days=2)
        blocked = self._save(self.registrar, friday, self.nursery, self.section, {f"status-{self.child.pk}": "absent"})
        self.assertEqual(blocked.status_code, 200)
        self.assertContains(blocked, "ليس يوم دراسة")
        self.assertFalse(AttendanceMark.objects.filter(student=self.child).exists())
        _role("admin")
        Holiday.objects.create(name="عطلة الاختبار", start_date=TODAY, end_date=TODAY)
        holiday = self._save(self.registrar, TODAY, self.nursery, self.section, {f"status-{self.child.pk}": "absent"})
        self.assertContains(holiday, "ليس يوم دراسة")
        Holiday.objects.all().delete()
        saved = self._save(
            self.registrar,
            TODAY,
            self.nursery,
            self.section,
            {
                "mark_all": "present",
                f"status-{self.child.pk}": "absent",
                f"note-{self.child.pk}": "STAFF-NOTE-SECRET",
            },
        )
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(AttendanceMark.objects.get(student=self.child, day=TODAY).status, "absent")
        self.assertEqual(AttendanceMark.objects.get(student=self.sibling, day=TODAY).status, "present")
        self.assertFalse(AttendanceMark.objects.filter(student=self.outsider, day=TODAY).exists())
        summary = attendance_summary(self.child, TODAY)
        self.assertEqual(summary["absent"], 1)
        self.assertEqual(summary["present"], 0)
        self.assertEqual(summary["absence_dates"], [TODAY])
        self.assertEqual(attendance_summary(self.sibling, TODAY)["present"], 1)
        plain = self._save(self.registrar, TODAY, self.plain, None, {f"status-{self.plain_child.pk}": "late"})
        self.assertEqual(plain.status_code, 302)
        self.assertEqual(attendance_summary(self.plain_child, TODAY)["late"], 1)
        self.assertEqual(attendance_summary(self.plain_child, TODAY)["absent"], 0)

    def test_edit_window_audit_and_reports(self):
        recent = TODAY - timedelta(days=3)
        old = TODAY - timedelta(days=10)
        self._save(self.registrar, recent, self.nursery, self.section, {f"status-{self.child.pk}": "absent"})
        denied = self._save(self.registrar, old, self.nursery, self.section, {f"status-{self.child.pk}": "absent"})
        self.assertContains(denied, "للمدير فقط")
        needs_reason = self._save(self.admin, old, self.nursery, self.section, {f"status-{self.child.pk}": "absent"})
        self.assertContains(needs_reason, "يحتاج سببًا")
        allowed = self._save(
            self.admin, old, self.nursery, self.section, {f"status-{self.child.pk}": "late"}, reason="تصحيح متأخر"
        )
        self.assertEqual(allowed.status_code, 302)
        changed = self._save(self.registrar, recent, self.nursery, self.section, {f"status-{self.child.pk}": "excused"})
        self.assertEqual(changed.status_code, 302)
        audit = AuditLog.objects.filter(action="attendance_mark", new_value__status="excused").latest("id")
        self.assertEqual(audit.old_value["status"], "absent")
        self.assertEqual(audit.new_value["status"], "excused")
        _role("admin")
        SchoolSetting.objects.update_or_create(key="attendance_edit_days", defaults={"value": "0"})
        closed = self._save(self.registrar, recent, self.nursery, self.section, {f"status-{self.child.pk}": "absent"})
        self.assertContains(closed, "للمدير فقط")
        SchoolSetting.objects.filter(key="attendance_absence_threshold").delete()
        for offset in range(4):
            AttendanceMark.objects.update_or_create(
                student=self.sibling,
                day=TODAY - timedelta(days=offset),
                defaults={"status": AttendanceMark.Status.ABSENT, "note": ""},
            )
        self.client.force_login(self.registrar)
        page = self.client.get(
            f"/attendance/reports/?month=2026-10&school_class={self.nursery.pk}&section={self.section.pk}&day={TODAY.isoformat()}",
            **HOST,
        )
        self.assertContains(page, "ليلى")
        self.assertContains(page, "بلا علامة")
        self.assertNotContains(page, "بلاشعبة")
        exported = self.client.get(
            f"/attendance/reports/?month=2026-10&school_class={self.nursery.pk}&section={self.section.pk}&export=csv",
            **HOST,
        )
        self.assertTrue(exported.content.startswith(b"\xef\xbb\xbf"))
        self.assertIn("ليلى", exported.content.decode("utf-8-sig"))
        pdf = self.client.get(
            f"/attendance/reports/?month=2026-10&school_class={self.nursery.pk}&section={self.section.pk}&export=pdf",
            **HOST,
        )
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_absence_whatsapp_and_parent_sees_dates_without_notes(self):
        self._save(
            self.registrar,
            TODAY,
            self.nursery,
            self.section,
            {f"status-{self.child.pk}": "absent", f"note-{self.child.pk}": "STAFF-NOTE-SECRET"},
        )
        self._save(self.registrar, TODAY, self.nursery, self.section, {f"status-{self.sibling.pk}": "late"})
        self.client.force_login(self.registrar)
        page = self.client.get("/attendance/absences/", **HOST)
        self.assertContains(page, "يوسف")
        self.assertNotContains(page, "ليلى")
        self.assertContains(page, "https://wa.me/218913000000?text=")
        link = page.content.decode().split("https://wa.me/218913000000?text=", 1)[1].split('"', 1)[0]
        self.assertIn("يوسف", unquote(link))
        self.assertIn("الحضور", unquote(link))
        notified = self.client.post(
            "/attendance/absences/",
            {"action": "notify", "student": self.child.pk},
            **HOST,
        )
        self.assertEqual(notified.status_code, 302)
        again = self.client.get("/attendance/absences/", **HOST)
        self.assertContains(again, "مسجل الحضور")
        repeat = self.client.post(
            "/attendance/absences/",
            {"action": "notify", "student": self.child.pk},
            **HOST,
            follow=True,
        )
        self.assertContains(repeat, "مسبقًا")
        self.client.force_login(self.guardian)
        portal = self.client.get("/parents/attendance/", **HOST)
        self.assertContains(portal, "يوسف")
        self.assertContains(portal, format_when(TODAY))
        self.assertNotContains(portal, "STAFF-NOTE-SECRET")
        self.assertNotContains(portal, "طفل-آخر")
        self.assertEqual(self.client.get(f"/parents/attendance/{self.outsider.pk}/", **HOST).status_code, 404)
        own = self.client.get(f"/parents/attendance/{self.child.pk}/", **HOST)
        self.assertContains(own, format_when(TODAY))
        self.assertNotContains(own, "STAFF-NOTE-SECRET")

    def test_repeat_absence_badge_and_the_month_sheet_reads_attendance(self):
        _role("admin")
        for offset in (3, 4, 5):
            AttendanceMark.objects.create(
                student=self.child,
                day=TODAY - timedelta(days=offset),
                status=AttendanceMark.Status.ABSENT,
                note="",
            )
        MonthlyReport.objects.create(student=self.child, year=TODAY.year, month=TODAY.month, absence_days=0)
        self.client.force_login(self.registrar)
        page = self.client.get(
            f"/attendance/?day={TODAY.isoformat()}&school_class={self.nursery.pk}",
            **HOST,
        )
        self.assertContains(page, "غياب متكرر (3+ أيام)")
        self.assertContains(page, "● حاضر")
        self.assertContains(page, "غائب")
        self.assertContains(page, "حفظ حضور اليوم")
        self.assertContains(page, "رصد الحضور اليومي")
        self.assertNotContains(page, "سبب التعديل")
        self.assertNotContains(page, "سبب العذر")
        self.assertNotContains(page, "أيام الدراسة")
        month = self.client.get(
            f"/attendance/?tab=month&school_class={self.nursery.pk}&month=2026-10",
            **HOST,
        )
        self.assertContains(month, "كشف وسجل الغياب الشهري")
        self.assertContains(month, "إجمالي أيام الغياب هذا الشهر")
        self.assertContains(month, "يوسف")
        self.assertContains(month, "⚠️ غياب متكرر")
        self.assertContains(month, "تصدير كشف الغياب Excel")
        book = self.client.get(
            f"/attendance/?tab=month&school_class={self.nursery.pk}&month=2026-10&export=xlsx",
            **HOST,
        )
        self.assertTrue(book.content.startswith(b"PK"))
        self.assertIn("يوسف", book.content.decode("utf-8", "ignore"))
        printed = self.client.get(
            f"/attendance/?tab=month&school_class={self.nursery.pk}&month=2026-10&export=pdf",
            **HOST,
        )
        self.assertTrue(printed.content.startswith(b"%PDF"))
        saved = self._save(self.registrar, TODAY, self.nursery, self.section, {f"status-{self.child.pk}": "absent"})
        self.assertEqual(saved.status_code, 302)
        _role("admin")
        report = MonthlyReport.objects.get(student=self.child, year=TODAY.year, month=TODAY.month)
        self.assertEqual(report.absence_days, 4)
        self.client.force_login(self.admin)
        sheet = self.client.get(f"/reports/?student={self.child.pk}&period={TODAY.strftime('%Y-%m')}", **HOST)
        self.assertContains(sheet, "عدد أيام الغياب")
        self.assertContains(sheet, ">4<")

    def test_finance_and_teachers_cannot_open_attendance_and_admin_saves_settings(self):
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get("/attendance/", **HOST).status_code, 403)
        self.assertEqual(self.client.get("/attendance/absences/", **HOST).status_code, 403)
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get("/attendance/reports/", **HOST).status_code, 403)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/attendance/settings/", **HOST).status_code, 403)
        self.client.force_login(self.admin)
        saved = self.client.post(
            "/attendance/settings/",
            {
                "action": "days",
                "day-sun": "on",
                "day-mon": "on",
                "day-tue": "on",
                "day-wed": "on",
                "day-thu": "on",
                "window": "9",
                "threshold": "2",
            },
            **HOST,
        )
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(SchoolSetting.objects.get(key="attendance_edit_days").value, "9")
        self.assertEqual(SchoolSetting.objects.get(key="attendance_absence_threshold").value, "2")
        added = self.client.post(
            "/attendance/settings/",
            {"action": "reason", "name": "موعد طبي"},
            **HOST,
            follow=True,
        )
        self.assertContains(added, "موعد طبي")
        self.client.force_login(self.guardian)
        self.assertEqual(self.client.get("/attendance/", **HOST).status_code, 403)

    def test_general_staff_can_record_attendance_but_not_change_attendance_settings(self):
        saved = self._save(
            self.general,
            TODAY,
            self.nursery,
            self.section,
            {f"status-{self.child.pk}": AttendanceMark.Status.PRESENT},
        )
        self.assertEqual(saved.status_code, 302)
        mark = AttendanceMark.objects.get(student=self.child, day=TODAY)
        self.assertEqual(mark.recorded_by_id, self.general.pk)
        self.client.force_login(self.general)
        self.assertEqual(self.client.get("/attendance/settings/", **HOST).status_code, 403)
