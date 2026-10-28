"""بوابة ولي الأمر. الحساب منفصل عن الموظف حتى لو تطابق البريد."""

from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client, TestCase
from django.utils import timezone

from apps.academics.models import AcademicYear, AuditLog, MonthlyReport, ReportLine, SchoolSetting
from apps.academics.profile import school_today
from apps.accounts.models import GuardianProfile, LoginLock, User
from apps.accounts.security import (
    GENERIC_LOGIN_ERROR,
    LOCK_AFTER,
    account_is_locked,
    account_key,
    require_code_change,
)
from apps.finance.models import Installment, Invoice
from apps.finance.payments import record_payment
from apps.students.models import Family, Student

HOST = {"HTTP_HOST": "127.0.0.1"}


def _role(value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", [value])


def _at(ip):
    return {**HOST, "REMOTE_ADDR": ip}


class ParentPortalTests(TestCase):
    def setUp(self):
        _role("admin")
        self.admin = User.objects.create_user(
            "portal-admin",
            "portal-admin@example.com",
            "pass",
            role=User.Role.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        self.finance = User.objects.create_user(
            "portal-fin",
            "portal-fin@example.com",
            "pass",
            role=User.Role.FINANCE,
            first_name="محصل",
            last_name="الإيصال",
        )
        self.year = AcademicYear.objects.create(name="2038-2039", start_year=2038)
        self.old_year = AcademicYear.objects.create(name="2036-2037", start_year=2036)
        SchoolSetting.objects.update_or_create(
            key="current_academic_year_id",
            defaults={"value": str(self.year.pk)},
        )
        self.family = self._family("سالم")
        self.other = self._family("عبد الله")
        self.school_class = Student.school_class.field.related_model.objects.get(legacy_code="nursery")
        self.child = self._student(self.family, "يوسف", "G-1", national_id="NID-SECRET-77", health="HEALTH-SECRET-77")
        self.archived = self._student(self.family, "مؤرشف-مخفي", "G-2", status=Student.Status.ARCHIVED)
        self.other_child = self._student(self.other, "طفل-العائلة-الأخرى", "G-3")
        self.guardian, self.guardian_code = self._guardian(self.family, "parent.one@example.com", "ولي سالم")
        self.second, self.second_code = self._guardian(self.family, "parent.two@example.com", "ولي ثان")
        self.other_guardian, self.other_code = self._guardian(self.other, "parent.other@example.com", "ولي آخر")

    def _family(self, name):
        return Family.objects.create(
            father_name="أحمد",
            grandfather_name="علي",
            family_name=name,
            mother_name="فاطمة",
            father_phone="0913000000",
            address="طرابلس",
            whatsapp_number="218913000000",
        )

    def _student(self, family, name, seat, national_id="", health="", status=Student.Status.ACTIVE):
        return Student.objects.create(
            given_name=name,
            father_name="أحمد",
            grandfather_name="علي",
            family_name=family.family_name,
            mother_name="فاطمة",
            father_phone="0913000000",
            mother_phone="0923000000",
            second_phone="",
            address="طرابلس",
            nationality="ليبية",
            national_id=national_id,
            gender=Student.Gender.MALE,
            has_health_note=bool(health),
            health_details=health,
            birth_date=date(2016, 1, 2),
            grade=self.school_class.legacy_code,
            registration_year=self.year.start_year,
            annual_fee=Decimal("0.000"),
            school_class=self.school_class,
            seat_number=seat,
            family=family,
            status=status,
        )

    def _guardian(self, family, email, name, code="Parent-code-1"):
        account = User.objects.create_user(
            f"g-{email.split('@', 1)[0]}",
            email,
            code,
            role=User.Role.GUARDIAN,
            first_name=name,
        )
        GuardianProfile.objects.create(
            user=account,
            family=family,
            full_name=name,
            relation=GuardianProfile.Relation.MOTHER,
        )
        return account, code

    def _installment(self, student, year, amount, due, sequence=1):
        _role("admin")
        invoice, _created = Invoice.objects.get_or_create(
            student=student,
            academic_year=year,
            defaults={"family": student.family},
        )
        return Installment.objects.create(
            invoice=invoice,
            sequence=sequence,
            due_date=due,
            amount=Decimal(amount),
        )

    def _login(self, email, code, ip="10.2.0.1"):
        client = Client()
        response = client.post(
            "/parents/login/",
            {"identifier": email, "code": code},
            **_at(ip),
        )
        return client, response

    def test_parent_sees_only_own_family_children_fees_and_receipt(self):
        today = school_today()
        self._installment(self.child, self.old_year, "10.000", today + timedelta(days=30), sequence=1)
        self._installment(self.child, self.year, "25.000", today + timedelta(days=3), sequence=1)
        self._installment(self.other_child, self.year, "40.000", today + timedelta(days=3))
        _role("admin")
        payment = record_payment(
            self.finance,
            self.family,
            self.year,
            Decimal("5.000"),
            "cheque",
            today,
            {
                "cheque_number": "55",
                "cheque_bank": "الجمهورية",
                "cheque_date": today,
                "notes": "NOTE-SECRET-77",
            },
            None,
        )
        other_payment = record_payment(
            self.finance,
            self.other,
            self.year,
            Decimal("5.000"),
            "cash",
            today,
            {},
            None,
        )
        published = MonthlyReport.objects.create(
            student=self.child,
            year=2038,
            month=10,
            status=MonthlyReport.Status.PUBLISHED,
            notes="NOTE-SECRET-77",
        )
        ReportLine.objects.create(report=published, position=1, subject="عربي", score="جيد")
        draft = MonthlyReport.objects.create(
            student=self.child,
            year=2038,
            month=9,
            status=MonthlyReport.Status.DRAFT,
            notes="DRAFT-SECRET-77",
        )
        other_report = MonthlyReport.objects.create(
            student=self.other_child,
            year=2038,
            month=10,
            status=MonthlyReport.Status.PUBLISHED,
            notes="OTHER-SECRET-77",
        )
        client, entered = self._login(self.guardian.email, self.guardian_code)
        self.assertRedirects(entered, "/parents/", fetch_redirect_response=False)
        home = client.get("/parents/", **HOST)
        self.assertContains(home, "يوسف")
        self.assertContains(home, self.school_class.name)
        self.assertNotContains(home, "مؤرشف-مخفي")
        self.assertNotContains(home, "طفل-العائلة-الأخرى")
        self.assertNotContains(home, "NID-SECRET-77")
        self.assertNotContains(home, "HEALTH-SECRET-77")
        fees = client.get(f"/parents/fees/?family={self.other.pk}", **HOST)
        self.assertContains(fees, "يوسف")
        self.assertContains(fees, "قسط يستحق قريبًا")
        self.assertContains(fees, "متأخرات سنوات سابقة")
        self.assertContains(fees, "قيد التحصيل")
        self.assertContains(fees, "محصل الإيصال")
        self.assertNotContains(fees, "طفل-العائلة-الأخرى")
        self.assertNotContains(fees, "NOTE-SECRET-77")
        self.assertNotContains(fees, "NID-SECRET-77")
        self.assertNotContains(fees, "HEALTH-SECRET-77")
        self.assertNotContains(fees, "portal-fin")
        receipt = client.get(f"/parents/receipts/{payment.pk}/", **HOST)
        self.assertEqual(receipt.status_code, 200)
        self.assertEqual(receipt["Content-Type"], "application/pdf")
        self.assertTrue(receipt.content.startswith(b"%PDF"))
        self.assertNotIn(b"NOTE-SECRET-77", receipt.content)
        self.assertNotIn(b"NID-SECRET-77", receipt.content)
        payment.receipt.refresh_from_db()
        self.assertEqual(payment.receipt.print_count, 0)
        self.assertEqual(client.get(f"/parents/receipts/{other_payment.pk}/", **HOST).status_code, 404)
        reports = client.get("/parents/reports/", **HOST)
        self.assertContains(reports, "يوسف")
        self.assertNotContains(reports, "طفل-العائلة-الأخرى")
        self.assertNotContains(reports, "DRAFT-SECRET-77")
        self.assertNotContains(reports, "NOTE-SECRET-77")
        detail = client.get(f"/parents/reports/{published.pk}/", **HOST)
        self.assertContains(detail, "عربي")
        self.assertNotContains(detail, "NOTE-SECRET-77")
        self.assertEqual(client.get(f"/parents/reports/{draft.pk}/", **HOST).status_code, 404)
        self.assertEqual(client.get(f"/parents/reports/{other_report.pk}/", **HOST).status_code, 404)
        second, second_home = self._login(self.second.email, self.second_code, ip="10.2.0.2")
        self.assertRedirects(second_home, "/parents/", fetch_redirect_response=False)
        self.assertContains(second.get("/parents/", **HOST), "يوسف")

    def test_overdue_banner_uses_the_balance_date(self):
        self._installment(self.child, self.year, "12.000", school_today() - timedelta(days=1))
        client, _entered = self._login(self.guardian.email, self.guardian_code, ip="10.2.0.3")
        fees = client.get("/parents/fees/", **HOST)
        self.assertContains(fees, "يوجد قسط متأخر")
        self.assertNotContains(fees, "قسط يستحق قريبًا")

    def test_parent_is_forbidden_on_staff_urls_and_staff_on_parent_urls(self):
        client, _entered = self._login(self.guardian.email, self.guardian_code, ip="10.2.0.4")
        self.assertEqual(client.get("/students/", **HOST).status_code, 403)
        self.assertEqual(client.get("/welcome/", **HOST).status_code, 403)
        self.assertEqual(client.get("/", **HOST).status_code, 200)
        teacher = User.objects.create_user(
            "portal-teacher",
            "portal-teacher@example.com",
            "Teacher-code-1",
            role=User.Role.TEACHER,
        )
        staff = Client()
        staff_login = staff.post(
            "/",
            {"identifier": teacher.email, "code": "Teacher-code-1"},
            **_at("10.2.0.5"),
        )
        self.assertRedirects(staff_login, "/welcome/", fetch_redirect_response=False)
        self.assertEqual(staff.get("/parents/fees/", **HOST).status_code, 403)
        self.assertEqual(staff.get("/parents/", **HOST).status_code, 403)
        rejected = staff.post(
            "/parents/login/",
            {"identifier": teacher.email, "code": "Teacher-code-1"},
            **_at("10.2.0.6"),
        )
        self.assertContains(rejected, GENERIC_LOGIN_ERROR)
        self.assertFalse(account_is_locked(teacher))
        parent_on_staff = Client()
        failed = parent_on_staff.post(
            "/",
            {"identifier": self.guardian.email, "code": self.guardian_code},
            **_at("10.2.0.7"),
        )
        self.assertContains(failed, GENERIC_LOGIN_ERROR)
        self.assertFalse(account_is_locked(self.guardian))

    def test_same_email_keeps_separate_codes_sessions_and_locks(self):
        shared = "teacher.parent@example.com"
        teacher = User.objects.create_user(
            shared,
            shared,
            "Staff-code-1",
            role=User.Role.TEACHER,
            first_name="معلم",
            last_name="والد",
        )
        parent = User.objects.create_user(
            "g-shared-parent",
            shared,
            "Parent-code-9",
            role=User.Role.GUARDIAN,
            first_name="ولي معلم",
        )
        GuardianProfile.objects.create(
            user=parent,
            family=self.family,
            full_name="ولي معلم",
            relation=GuardianProfile.Relation.FATHER,
        )
        self.assertNotEqual(account_key(teacher), account_key(parent))
        self.assertTrue(account_key(parent).startswith("guardian:"))
        staff = Client()
        wrong_portal = staff.post(
            "/parents/login/",
            {"identifier": shared, "code": "Staff-code-1"},
            **_at("10.3.0.1"),
        )
        self.assertContains(wrong_portal, GENERIC_LOGIN_ERROR)
        self.assertFalse(account_is_locked(teacher))
        self.assertFalse(account_is_locked(parent))
        wrong_staff = staff.post(
            "/",
            {"identifier": shared, "code": "Parent-code-9"},
            **_at("10.3.0.2"),
        )
        self.assertContains(wrong_staff, GENERIC_LOGIN_ERROR)
        self.assertFalse(account_is_locked(teacher))
        self.assertFalse(account_is_locked(parent))
        staff_ok = staff.post(
            "/",
            {"identifier": shared, "code": "Staff-code-1"},
            **_at("10.3.0.3"),
        )
        self.assertRedirects(staff_ok, "/welcome/", fetch_redirect_response=False)
        self.assertIn("sessionid", staff.cookies)
        self.assertNotIn("parent_sessionid", staff.cookies)
        self.assertEqual(staff.get("/welcome/", **HOST).status_code, 200)
        self.assertEqual(staff.get("/parents/", **HOST).status_code, 403)
        portal = Client()
        parent_ok = portal.post(
            "/parents/login/",
            {"identifier": shared, "code": "Parent-code-9"},
            **_at("10.3.0.4"),
        )
        self.assertRedirects(parent_ok, "/parents/", fetch_redirect_response=False)
        self.assertIn("parent_sessionid", portal.cookies)
        self.assertNotIn("sessionid", portal.cookies)
        self.assertContains(portal.get("/parents/", **HOST), "يوسف")
        self.assertEqual(portal.get("/students/", **HOST).status_code, 403)
        portal.post("/parents/logout/", **HOST)
        self.assertEqual(portal.get("/parents/", **HOST).status_code, 302)
        both = Client()
        both.post("/", {"identifier": shared, "code": "Staff-code-1"}, **_at("10.3.0.5"))
        both.post("/parents/login/", {"identifier": shared, "code": "Parent-code-9"}, **_at("10.3.0.6"))
        self.assertEqual(both.get("/welcome/", **HOST).status_code, 200)
        self.assertEqual(both.get("/parents/", **HOST).status_code, 200)
        both.post("/parents/logout/", **HOST)
        self.assertEqual(both.get("/parents/", **HOST).status_code, 403)
        self.assertEqual(both.get("/welcome/", **HOST).status_code, 200)
        for _attempt in range(LOCK_AFTER):
            portal.post(
                "/parents/login/",
                {"identifier": shared, "code": "WRONG-CODE"},
                **_at("10.3.0.7"),
            )
        self.assertTrue(account_is_locked(parent))
        self.assertFalse(account_is_locked(teacher))
        still = Client()
        teacher_ok = still.post(
            "/",
            {"identifier": shared, "code": "Staff-code-1"},
            **_at("10.3.0.8"),
        )
        self.assertRedirects(teacher_ok, "/welcome/", fetch_redirect_response=False)
        out = StringIO()
        call_command("unlock_user", shared, "--role", "guardian", stdout=out)
        self.assertFalse(account_is_locked(parent))
        self.assertTrue(teacher.check_password("Staff-code-1"))
        with self.assertRaises(CommandError):
            call_command("reset_code", shared, stdout=StringIO())
        before = teacher.password
        call_command("reset_code", shared, "--role", "guardian", stdout=StringIO())
        teacher.refresh_from_db()
        parent.refresh_from_db()
        self.assertEqual(teacher.password, before)
        self.assertFalse(parent.check_password("Parent-code-9"))
        audit = AuditLog.objects.filter(action="reset_code", row_id=str(parent.pk)).latest("id")
        self.assertNotIn("code", str(audit.new_value).casefold())

    def test_lockout_unlock_reset_and_disabled_guardian(self):
        client = Client()
        for _attempt in range(LOCK_AFTER):
            client.post(
                "/parents/login/",
                {"identifier": self.guardian.email, "code": "WRONG-CODE"},
                **_at("10.4.0.1"),
            )
        self.assertTrue(account_is_locked(self.guardian))
        locked = client.post(
            "/parents/login/",
            {"identifier": self.guardian.email, "code": self.guardian_code},
            **_at("10.4.0.1"),
        )
        self.assertContains(locked, GENERIC_LOGIN_ERROR)
        call_command("unlock_user", self.guardian.email, stdout=StringIO())
        self.assertFalse(account_is_locked(self.guardian))
        opened, response = self._login(self.guardian.email, self.guardian_code, ip="10.4.0.2")
        self.assertRedirects(response, "/parents/", fetch_redirect_response=False)
        self.client.force_login(self.admin)
        self.client.post(f"/guardians/{self.guardian.guardian_profile.pk}/reset/", **HOST)
        revealed = self.client.get("/guardians/reveal/", **HOST)
        new_code = revealed.context["password"]
        self.assertNotEqual(new_code, self.guardian_code)
        audit = AuditLog.objects.filter(action="reset_code", row_id=str(self.guardian.pk)).latest("id")
        self.assertNotIn(new_code, str(audit.new_value))
        self.guardian.refresh_from_db()
        self.assertFalse(self.guardian.check_password(self.guardian_code))
        self.assertTrue(self.guardian.check_password(new_code))
        stale = Client()
        denied = stale.post(
            "/parents/login/",
            {"identifier": self.guardian.email, "code": self.guardian_code},
            **_at("10.4.0.3"),
        )
        self.assertContains(denied, GENERIC_LOGIN_ERROR)
        fresh, ok = self._login(self.guardian.email, new_code, ip="10.4.0.4")
        self.assertRedirects(ok, "/parents/", fetch_redirect_response=False)
        self.client.post(f"/guardians/{self.guardian.guardian_profile.pk}/toggle/", **HOST)
        self.guardian.refresh_from_db()
        self.assertFalse(self.guardian.is_active)
        blocked = fresh.post(
            "/parents/login/",
            {"identifier": self.guardian.email, "code": new_code},
            **_at("10.4.0.5"),
        )
        self.assertContains(blocked, GENERIC_LOGIN_ERROR)
        self.assertFalse(LoginLock.objects.filter(kind=LoginLock.Kind.ACCOUNT, key=account_key(self.guardian), failures__gte=LOCK_AFTER).exists())

    def test_admin_creates_guardian_and_finance_cannot(self):
        self.assertFalse(require_code_change())
        self.client.force_login(self.finance)
        denied = self.client.post(
            "/guardians/",
            {
                "family_id": self.family.pk,
                "full_name": "محاولة مالية",
                "relation": "father",
                "email": "finance.parent@example.com",
            },
            **HOST,
        )
        self.assertEqual(denied.status_code, 403)
        self.client.force_login(self.admin)
        created = self.client.post(
            "/guardians/",
            {
                "family_id": self.family.pk,
                "full_name": "أب يوسف",
                "relation": "father",
                "email": self.finance.email,
            },
            **HOST,
        )
        self.assertRedirects(created, "/guardians/reveal/", fetch_redirect_response=False)
        revealed = self.client.get("/guardians/reveal/", **HOST)
        code = revealed.context["password"]
        self.assertContains(revealed, self.finance.email)
        again = self.client.get("/guardians/reveal/", **HOST)
        self.assertNotContains(again, code)
        parent = User.objects.get(role=User.Role.GUARDIAN, email__iexact=self.finance.email)
        self.assertNotEqual(parent.username, self.finance.username)
        self.assertFalse(parent.must_change_password)
        audit = AuditLog.objects.get(action="create_guardian", row_id=str(parent.guardian_profile.pk))
        self.assertNotIn(code, str(audit.new_value))
        _role("admin")
        SchoolSetting.objects.update_or_create(key="require_code_change", defaults={"value": "1"})
        self.assertTrue(require_code_change())
        forced = self.client.post(
            "/guardians/",
            {
                "family_id": self.family.pk,
                "full_name": "أم مجبرة",
                "relation": "mother",
                "email": "must.change@example.com",
            },
            **HOST,
        )
        self.assertEqual(forced.status_code, 302)
        new_code = self.client.get("/guardians/reveal/", **HOST).context["password"]
        visitor = Client()
        entered = visitor.post(
            "/parents/login/",
            {"identifier": "must.change@example.com", "code": new_code},
            **_at("10.5.0.1"),
        )
        self.assertRedirects(entered, "/parents/password/", fetch_redirect_response=False)
        self.assertEqual(visitor.get("/password/", **HOST).status_code, 403)
        saved = visitor.post(
            "/parents/password/",
            {"password": "PARENT234", "again": "PARENT234"},
            **HOST,
        )
        self.assertRedirects(saved, "/parents/", fetch_redirect_response=False)
        self.assertEqual(visitor.get("/students/", **HOST).status_code, 403)

    def test_duplicate_guardian_email_is_rejected_and_staff_screen_stays_staff_only(self):
        self.client.force_login(self.admin)
        _role("admin")
        self.family.parent_email = "family.parent@example.com"
        self.family.save(update_fields=["parent_email"])
        page = self.client.get(f"/fees/families/{self.family.pk}/", **HOST)
        self.assertContains(page, "توليد رمز الدخول")
        self.assertContains(page, "family.parent@example.com")
        self.client.force_login(self.finance)
        hidden = self.client.get(f"/fees/families/{self.family.pk}/", **HOST)
        self.assertNotContains(hidden, "توليد رمز الدخول")
        self.client.force_login(self.admin)
        duplicate = self.client.post(
            "/guardians/",
            {
                "family_id": self.family.pk,
                "full_name": "مكرر",
                "relation": "other",
                "email": self.guardian.email,
            },
            **HOST,
        )
        self.assertRedirects(duplicate, f"/fees/families/{self.family.pk}/", fetch_redirect_response=False)
        self.assertEqual(User.objects.filter(role=User.Role.GUARDIAN, email__iexact=self.guardian.email).count(), 1)
        users = self.client.get("/users/", **HOST)
        self.assertNotContains(users, self.guardian.email)
