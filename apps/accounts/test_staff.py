"""حسابات الموظفين: القفل لا يُغلق المدرسة، والصلاحيات مرفوضة ما لم تُذكر."""

import ast
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import global_settings
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.urls import get_resolver, reverse
from django.utils import timezone

from apps.academics.models import AcademicYear, AuditLog, SchoolSetting
from apps.accounts.access import MATRIX, PUBLIC, matrix_document
from apps.accounts.models import LoginLock
from apps.accounts.security import (
    CODE_ALPHABET,
    GENERIC_LOGIN_ERROR,
    LOCK_AFTER,
    account_is_locked,
    account_key,
    code_problems,
    default_credential_exists,
    generate_access_code,
    register_failure,
    session_timeout_minutes,
)
from apps.finance.billing import CURRENT_YEAR_KEY

User = get_user_model()
HOST = {"HTTP_HOST": "127.0.0.1"}
GOOD = "Correct-pass-1"


def _email(username):
    return f"{username}@example.com"


def _user(username, role, password=GOOD, **extra):
    return User.objects.create_user(
        username,
        f"{username}@example.com",
        password,
        role=role,
        phone="0912345678",
        **extra,
    )


def _set_current_year():
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", ["admin"])
    year = AcademicYear.objects.create(name="صلاحيات-2088", start_year=2088)
    SchoolSetting.objects.update_or_create(
        key=CURRENT_YEAR_KEY,
        defaults={"value": str(year.pk)},
    )


def _routes():
    found = []

    def walk(patterns, namespace):
        for entry in patterns:
            if hasattr(entry, "url_patterns"):
                new_ns = entry.namespace or namespace
                if new_ns == "admin":
                    found.append(("admin", None, "/admin/"))
                    continue
                walk(entry.url_patterns, new_ns)
            elif entry.name:
                found.append((namespace, entry.name, str(entry.pattern)))

    walk(get_resolver().url_patterns, "")
    return found


def _path(namespace, name, pattern):
    if namespace == "admin":
        return "/admin/"
    kwargs = {}
    for token in pattern.split("<int:")[1:]:
        kwargs[token.split(">")[0]] = 1
    if "<slug:key>" in pattern:
        kwargs["key"] = "teachers" if name == "section" else "students"
    viewname = f"{namespace}:{name}" if namespace else name
    return reverse(viewname, kwargs=kwargs)


class StaffSecurityTests(TestCase):
    def test_five_failures_lock_even_the_right_password_then_open_after_fifteen_minutes(self):
        admin = _user("director", User.Role.ADMIN)
        start = timezone.now()
        address = {"REMOTE_ADDR": "10.8.1.1", **HOST}
        with patch("apps.accounts.security.clock", return_value=start):
            for _ in range(LOCK_AFTER):
                response = self.client.post(
                    "/",
                    {"identifier": _email("director"), "code": "wrong-pass-1"},
                    **address,
                )
                self.assertContains(response, GENERIC_LOGIN_ERROR)
            locked = LoginLock.objects.get(kind=LoginLock.Kind.ACCOUNT, key=_email("director"))
            self.assertIsNotNone(locked.locked_until)
            again = self.client.post(
                "/",
                {"identifier": _email("director"), "code": "wrong-pass-1"},
                **address,
            )
            self.assertContains(again, GENERIC_LOGIN_ERROR)
            self.assertNotContains(again, "مقفل")
            locked.refresh_from_db()
            self.assertEqual(locked.failures, LOCK_AFTER)
        with patch("apps.accounts.security.clock", return_value=start + timedelta(minutes=14)):
            blocked = self.client.post(
                "/",
                {"identifier": _email("director"), "code": GOOD},
                **address,
            )
            self.assertContains(blocked, GENERIC_LOGIN_ERROR)
            self.assertFalse(admin.__class__.objects.get(pk=admin.pk).last_login)
        with patch("apps.accounts.security.clock", return_value=start + timedelta(minutes=16)):
            opened = self.client.post(
                "/",
                {"identifier": _email("director"), "code": GOOD},
                **address,
            )
        self.assertEqual(opened.status_code, 302)
        self.assertFalse(account_is_locked(admin))
        failure = AuditLog.objects.filter(action="login_failure").first()
        self.assertIsNotNone(failure)
        self.assertNotIn("wrong-pass", str(failure.new_value))
        self.assertNotIn("wrong-pass", str(failure.payload))

    def test_unlock_user_and_reset_code_clear_the_lock(self):
        admin = _user("locked-admin", User.Role.ADMIN)
        start = timezone.now()
        with patch("apps.accounts.security.clock", return_value=start):
            for _ in range(LOCK_AFTER):
                register_failure(LoginLock.Kind.ACCOUNT, account_key(admin))
        address = {"REMOTE_ADDR": "10.8.1.2", **HOST}
        blocked = self.client.post(
            "/",
            {"identifier": admin.email, "code": GOOD},
            **address,
        )
        self.assertContains(blocked, GENERIC_LOGIN_ERROR)
        call_command("unlock_user", admin.email)
        self.assertFalse(account_is_locked(admin))
        opened = self.client.post(
            "/",
            {"identifier": admin.email, "code": GOOD},
            **address,
        )
        self.assertEqual(opened.status_code, 302)

        self.client.logout()
        with patch("apps.accounts.security.clock", return_value=start):
            for _ in range(LOCK_AFTER):
                register_failure(LoginLock.Kind.ACCOUNT, account_key(admin))
        out = StringIO()
        call_command("reset_code", admin.email, stdout=out)
        code = out.getvalue().splitlines()[0].strip()
        admin.refresh_from_db()
        self.assertFalse(admin.must_change_password)
        self.assertTrue(admin.check_password(code))
        self.assertFalse(admin.check_password(GOOD))
        self.assertFalse(account_is_locked(admin))
        audit = AuditLog.objects.filter(action="reset_code").latest("id")
        self.assertNotIn(code, str(audit.new_value))
        self.assertNotIn(code, str(audit.payload))

    def test_other_admin_unlocks_from_the_screen(self):
        locked = _user("one-admin", User.Role.ADMIN, is_staff=True, is_superuser=True)
        other = _user("other-admin", User.Role.ADMIN, is_staff=True, is_superuser=True)
        start = timezone.now()
        with patch("apps.accounts.security.clock", return_value=start):
            for _ in range(LOCK_AFTER):
                register_failure(LoginLock.Kind.ACCOUNT, account_key(locked))
        self.client.force_login(other)
        page = self.client.get("/users/", **HOST)
        self.assertContains(page, "فك القفل")
        self.assertNotContains(page, "حذف")
        posted = self.client.post(f"/users/{locked.pk}/unlock/", **HOST)
        self.assertEqual(posted.status_code, 302)
        self.assertFalse(account_is_locked(locked))
        self.assertTrue(AuditLog.objects.filter(action="unlock_user", actor=other, row_id=str(locked.pk)).exists())

    def test_last_active_admin_cannot_be_disabled(self):
        only = _user("only-admin", User.Role.ADMIN)
        self.client.force_login(only)
        response = self.client.post(f"/users/{only.pk}/toggle/", **HOST, follow=True)
        only.refresh_from_db()
        self.assertTrue(only.is_active)
        self.assertContains(response, "لا يمكن إيقاف آخر مدير نشط")
        other = _user("second-admin", User.Role.ADMIN)
        self.client.post(f"/users/{other.pk}/toggle/", **HOST)
        other.refresh_from_db()
        self.assertFalse(other.is_active)
        still = self.client.post(f"/users/{only.pk}/toggle/", **HOST, follow=True)
        only.refresh_from_db()
        self.assertTrue(only.is_active)
        self.assertContains(still, "لا يمكن إيقاف آخر مدير نشط")
        self.assertNotContains(self.client.get("/users/", **HOST), "حذف")

    def test_access_code_rules_and_known_defaults(self):
        self.assertTrue(code_problems("short"))
        self.assertTrue(code_problems("admin123"))
        self.assertTrue(code_problems("demo1234"))
        self.assertTrue(code_problems("director@example.com", email="director@example.com"))
        self.assertFalse(code_problems("ABCD2345", email="director@example.com"))
        code = generate_access_code()
        self.assertEqual(len(code), 8)
        self.assertTrue(set(code) <= set(CODE_ALPHABET))
        with self.assertRaises(CommandError):
            call_command("create_admin", "--noinput")
        with self.assertRaises(CommandError):
            call_command("create_admin", "--noinput", "--email", "not-an-email")
        out = StringIO()
        call_command("create_admin", "--noinput", "--email", "bootstrap@example.com", stdout=out)
        created = User.objects.get(email="bootstrap@example.com")
        issued = out.getvalue().splitlines()[0].strip()
        self.assertEqual(created.role, User.Role.ADMIN)
        self.assertFalse(created.must_change_password)
        self.assertTrue(created.check_password(issued))
        weak = _user("weak-admin", User.Role.ADMIN)
        weak.set_password("admin123")
        weak.save(update_fields=["password"])
        self.assertTrue(default_credential_exists())

    def test_code_stays_until_admin_replaces_it(self):
        self.client.force_login(_user("keeper", User.Role.ADMIN, is_staff=True, is_superuser=True))
        created = self.client.post(
            "/users/",
            {
                "action": "create",
                "full_name": "سارة المال",
                "role": User.Role.FINANCE,
                "email": "sara.finance@example.com",
                "phone": "0921111111",
            },
            **HOST,
        )
        self.assertEqual(created.status_code, 302)
        reveal = self.client.get("/users/reveal/", **HOST)
        code = reveal.context["password"]
        self.assertEqual(len(code), 8)
        self.assertNotContains(self.client.get("/users/reveal/", **HOST), code)
        audit = AuditLog.objects.get(action="create_user", new_value__email="sara.finance@example.com")
        self.assertNotIn(code, str(audit.new_value))
        self.client.logout()
        by_name = self.client.post("/", {"identifier": "sara.finance", "code": code}, **HOST)
        self.assertContains(by_name, GENERIC_LOGIN_ERROR)
        entered = self.client.post(
            "/",
            {"identifier": "sara.finance@example.com", "code": code},
            **HOST,
        )
        self.assertRedirects(entered, "/welcome/", fetch_redirect_response=False)
        home = self.client.get("/welcome/", **HOST)
        self.assertContains(home, "لوحة الحسابات")
        self.assertNotContains(home, "/students/")

    def test_require_code_change_is_off_unless_the_setting_is_on(self):
        admin = _user("keeper2", User.Role.ADMIN, is_staff=True, is_superuser=True)
        self.client.force_login(admin)
        self.client.post(
            "/settings/",
            {"action": "require_change", "require_change": "1"},
            **HOST,
        )
        self.client.post(
            "/users/",
            {
                "action": "create",
                "full_name": "ليلى التسجيل",
                "role": User.Role.REGISTRAR,
                "email": "layla.reg@example.com",
                "phone": "0921111112",
            },
            **HOST,
        )
        code = self.client.get("/users/reveal/", **HOST).context["password"]
        self.client.logout()
        entered = self.client.post(
            "/",
            {"identifier": "layla.reg@example.com", "code": code},
            **HOST,
        )
        self.assertRedirects(entered, "/password/", fetch_redirect_response=False)
        weak = self.client.post("/password/", {"password": "short", "again": "short"}, **HOST)
        self.assertContains(weak, "8 أحرف")
        saved = self.client.post(
            "/password/",
            {"password": "LAYLA234", "again": "LAYLA234"},
            **HOST,
        )
        self.assertRedirects(saved, "/welcome/", fetch_redirect_response=False)

    def test_teacher_sees_no_student_data_and_registrar_sees_attendance(self):
        teacher = _user("teacher-1", User.Role.TEACHER)
        self.client.force_login(teacher)
        page = self.client.get("/welcome/", **HOST)
        self.assertContains(page, "لوحة المعلم")
        self.assertNotContains(page, "/students/")
        self.assertEqual(self.client.get("/students/", **HOST).status_code, 403)
        registrar = _user("reg-1", User.Role.REGISTRAR)
        self.client.force_login(registrar)
        home = self.client.get("/welcome/", **HOST)
        self.assertContains(home, "الحضور")
        self.assertEqual(self.client.get("/attendance/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/fees/payments/", **HOST).status_code, 403)

    def test_permission_matrix_matches_every_route(self):
        _set_current_year()
        document = Path(settings.BASE_DIR, "docs", "permissions.md").read_text(encoding="utf-8")
        self.assertEqual(document.strip(), matrix_document().strip())
        users = {
            User.Role.ADMIN: _user("matrix-admin", User.Role.ADMIN, is_staff=True, is_superuser=True),
            User.Role.GENERAL_STAFF: _user("matrix-general", User.Role.GENERAL_STAFF),
            User.Role.FINANCE: _user("matrix-finance", User.Role.FINANCE),
            User.Role.REGISTRAR: _user("matrix-registrar", User.Role.REGISTRAR),
            User.Role.TEACHER: _user("matrix-teacher", User.Role.TEACHER),
            User.Role.EXAMS: _user("matrix-exams", User.Role.EXAMS),
            User.Role.GUARDIAN: _user("matrix-guardian", User.Role.GUARDIAN),
        }
        seen = set()
        for namespace, name, pattern in _routes():
            path = _path(namespace, name, pattern)
            if path in seen:
                continue
            seen.add(path)
            key = (namespace, name)
            if namespace != "admin":
                self.assertTrue(key in MATRIX or key in PUBLIC, key)
                self.assertIn(f"`{namespace}:{name}`", document)
            self.client.logout()
            anonymous = self.client.get(path, **HOST)
            if key in PUBLIC:
                self.assertEqual(anonymous.status_code, 200, path)
            else:
                self.assertEqual(anonymous.status_code, 302, path)
                self.assertIn("next=", anonymous.url)
            for role, account in users.items():
                self.client.force_login(account)
                response = self.client.get(path, **HOST)
                allowed = key in PUBLIC or (namespace == "admin" and role == User.Role.ADMIN) or role in MATRIX.get(key, ())
                if allowed:
                    self.assertNotEqual(response.status_code, 403, f"{role} {path}")
                else:
                    self.assertEqual(response.status_code, 403, f"{role} {path}")

    def test_general_staff_has_only_the_requested_server_access(self):
        admin = _user("general-admin", User.Role.ADMIN, is_staff=True, is_superuser=True)
        teacher = _user("listed-teacher", User.Role.TEACHER, first_name="معلم", last_name="اختبار")
        self.client.force_login(admin)
        staff_form = self.client.get("/users/", **HOST)
        self.assertContains(staff_form, 'name="roles" value="general_staff"')
        self.assertContains(staff_form, 'name="roles" value="teacher"')
        role_choices = staff_form.content.decode().split('<fieldset class="role-block">', 1)[1].split("</fieldset>", 1)[0]
        self.assertNotIn('name="roles" value="registrar"', role_choices)
        self.assertNotIn('name="roles" value="finance"', role_choices)
        self.assertNotIn('name="roles" value="exams_coordinator"', role_choices)
        self.assertContains(staff_form, '<details class="role-modal-legacy">')
        self.assertContains(staff_form, reverse("students:list"))
        self.assertContains(staff_form, "المدير العام (Admin)")
        self.assertContains(staff_form, "ولي أمر")
        created = self.client.post(
            "/users/",
            {
                "action": "create",
                "full_name": "موظف عام",
                "roles": [User.Role.GENERAL_STAFF],
                "email": "general.staff@example.com",
                "phone": "0912000003",
            },
            **HOST,
        )
        self.assertEqual(created.status_code, 302)
        account = User.objects.get(email="general.staff@example.com")
        self.assertEqual(account.role, User.Role.GENERAL_STAFF)
        self.assertTrue(account.uses_password_login)
        account.set_password(GOOD)
        account.save(update_fields=["password"])

        self.client.logout()
        login = self.client.post(
            "/",
            {"identifier": account.email, "code": GOOD},
            **HOST,
        )
        self.assertRedirects(login, "/welcome/", fetch_redirect_response=False)
        home = self.client.get("/welcome/", **HOST)
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "لوحة الموظف العام")
        self.assertContains(home, "/fees/reminders/")
        student_page = self.client.get("/students/", **HOST)
        self.assertEqual(student_page.status_code, 200)
        for route in (
            reverse("accounts:section", args=["teachers"]),
            reverse("grading:grading_my_classes"),
            reverse("finance:reminders"),
        ):
            self.assertNotContains(student_page, f'href="{route}"')
        self.assertEqual(self.client.get(reverse("students:create"), **HOST).status_code, 200)
        self.assertEqual(self.client.get("/attendance/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/attendance/?tab=staff", **HOST).status_code, 200)
        self.assertContains(home, reverse("academics:reports_center"))
        reports = self.client.get(reverse("academics:reports_center"), **HOST)
        self.assertEqual(reports.status_code, 200)
        self.assertContains(reports, "تقارير معلومات الطلبة")
        self.assertNotContains(reports, "المدفوعات")
        self.assertNotContains(reports, "كشف الكادر والمعلمين")
        self.assertEqual(self.client.get(reverse("academics:report_students"), **HOST).status_code, 200)
        teacher_list = self.client.get(reverse("accounts:section", args=["teachers"]), **HOST)
        self.assertEqual(teacher_list.status_code, 200)
        self.assertContains(teacher_list, "معلم اختبار")
        self.assertNotContains(teacher_list, teacher.email)

        for route in (
            "finance:fees",
            "finance:invoices",
            "finance:payments",
            "finance:payment_create",
            "finance:reminders",
            "finance:reminder_queue",
        ):
            response = self.client.get(reverse(route), **HOST)
            self.assertNotEqual(response.status_code, 403, route)

        for route in (
            "finance:management",
            "finance:expenses",
            "finance:treasury",
            "finance:fee_settings",
            "finance:reminder_template",
            "accounts:users",
            "grading:grading_my_classes",
            "academics:report_collections",
            "academics:report_staff",
        ):
            response = self.client.get(reverse(route), **HOST)
            self.assertEqual(response.status_code, 403, route)
        self.assertEqual(
            self.client.post(
                reverse("finance:expenses"),
                {"action": "save"},
                **HOST,
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("finance:reminder_template"),
                {"action": "save", "body": "لا"},
                **HOST,
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("accounts:section", args=["staff"]), **HOST).status_code,
            403,
        )

    def test_password_hasher_is_strong_outside_the_test_run(self):
        self.assertEqual(settings.PASSWORD_HASHERS[0], "django.contrib.auth.hashers.MD5PasswordHasher")
        strong = ("PBKDF2", "Argon2", "BCrypt")
        self.assertTrue(any(part in global_settings.PASSWORD_HASHERS[0] for part in strong))
        root = Path(settings.BASE_DIR)
        for name in ("base.py", "production.py", "development.py"):
            tree = ast.parse((root / "config" / "settings" / name).read_text(encoding="utf-8"))
            for node, stack in _hasher_assignments(tree):
                first = _first_hasher(node)
                if _under_test_guard(stack):
                    continue
                self.assertTrue(any(part in first for part in strong), f"{name} uses {first}")


class MultiRoleTests(TestCase):
    def test_one_person_can_hold_teacher_and_finance_until_finance_is_removed(self):
        self.client.force_login(_user("roles-admin", User.Role.ADMIN, is_staff=True, is_superuser=True))
        created = self.client.post(
            "/users/",
            {
                "action": "create",
                "full_name": "سلمى الجامعة",
                "roles": [User.Role.TEACHER, User.Role.FINANCE],
                "email": "salma.both@example.com",
                "phone": "0921000001",
            },
            **HOST,
        )
        self.assertEqual(created.status_code, 302)
        account = User.objects.get(email="salma.both@example.com")
        self.assertEqual(set(account.role_names()), {User.Role.TEACHER, User.Role.FINANCE})
        opened = AuditLog.objects.get(action="create_user", new_value__email="salma.both@example.com")
        self.assertIn(User.Role.TEACHER, opened.new_value["roles"])
        self.assertIn(User.Role.FINANCE, opened.new_value["roles"])
        self.client.force_login(account)
        self.assertEqual(self.client.get("/grading/mine/", **HOST).status_code, 200)
        self.assertEqual(self.client.get(reverse("finance:invoices"), **HOST).status_code, 200)
        self.assertEqual(self.client.get("/students/", **HOST).status_code, 403)
        home = self.client.get("/welcome/", **HOST)
        self.assertContains(home, "/grading/mine/")
        self.assertContains(home, "/fees/")
        self.client.force_login(User.objects.get(email="roles-admin@example.com"))
        saved = self.client.post(
            "/users/",
            {"action": "roles", "account": account.pk, "roles": [User.Role.TEACHER]},
            **HOST,
        )
        self.assertEqual(saved.status_code, 302)
        account.refresh_from_db()
        account._role_names_cache = None
        self.assertEqual(set(account.role_names()), {User.Role.TEACHER})
        changed = AuditLog.objects.filter(action="staff_roles", row_id=str(account.pk)).latest("id")
        self.assertEqual(changed.new_value["roles"], [User.Role.TEACHER])
        self.client.force_login(account)
        self.assertEqual(self.client.get(reverse("finance:invoices"), **HOST).status_code, 403)
        self.assertEqual(self.client.get("/grading/mine/", **HOST).status_code, 200)

    def test_general_staff_combines_with_other_assigned_roles(self):
        self.client.force_login(_user("roles-general-admin", User.Role.ADMIN, is_staff=True, is_superuser=True))
        created = self.client.post(
            "/users/",
            {
                "action": "create",
                "full_name": "موظف ومعلم",
                "roles": [User.Role.GENERAL_STAFF, User.Role.TEACHER],
                "email": "general.teacher@example.com",
                "phone": "0912000004",
            },
            **HOST,
        )
        self.assertEqual(created.status_code, 302)
        account = User.objects.get(email="general.teacher@example.com")
        self.assertEqual(
            set(account.role_names()),
            {User.Role.GENERAL_STAFF, User.Role.TEACHER},
        )
        self.client.force_login(account)
        self.assertEqual(self.client.get("/students/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/fees/", **HOST).status_code, 200)
        self.assertEqual(self.client.get("/grading/mine/", **HOST).status_code, 200)


class IdleLogoutTests(TestCase):
    def test_thirty_minutes_is_fixed_and_the_staff_screen_has_no_timeout_box(self):
        _set_current_year()
        self.assertEqual(settings.SESSION_COOKIE_AGE, 1800)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)
        self.assertEqual(session_timeout_minutes(), 30)
        notice = "تم تسجيل الخروج تلقائياً لعدم وجود أي نشاط حفاظاً على أمان وسرية البيانات."
        staff = self.client.get("/?reason=timeout", **HOST)
        self.assertContains(staff, notice)
        parent = self.client.get("/parents/login/?reason=timeout", **HOST)
        self.assertContains(parent, notice)
        self.assertNotContains(self.client.get("/", **HOST), notice)
        admin = _user("idle-admin", User.Role.ADMIN, is_staff=True, is_superuser=True)
        self.client.force_login(admin)
        users = self.client.get("/users/", **HOST)
        self.assertNotContains(users, "مهلة الجلسة")
        home = self.client.get("/welcome/", **HOST)
        self.assertContains(home, "mousemove")
        self.assertContains(home, "mousedown")
        self.assertContains(home, "keydown")
        self.assertContains(home, "scroll")
        self.assertContains(home, "touchstart")
        self.assertContains(home, "/logout/")
        self.assertContains(home, "reason=timeout")


def _hasher_assignments(node, stack=()):
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "PASSWORD_HASHERS":
                yield node, stack
    for child in ast.iter_child_nodes(node):
        yield from _hasher_assignments(child, stack + (node,))


def _first_hasher(node):
    if not isinstance(node.value, ast.List) or not node.value.elts:
        return ""
    item = node.value.elts[0]
    if isinstance(item, ast.Constant) and isinstance(item.value, str):
        return item.value
    return ""


def _under_test_guard(stack):
    for parent in stack:
        test = getattr(parent, "test", None)
        if not isinstance(parent, ast.If) or not isinstance(test, ast.Compare):
            continue
        if len(test.ops) != 1 or not isinstance(test.ops[0], ast.In):
            continue
        left = test.left
        right = test.comparators[0] if test.comparators else None
        if not isinstance(left, ast.Constant) or left.value != "test":
            continue
        if isinstance(right, ast.Attribute) and right.attr == "argv" and isinstance(right.value, ast.Name) and right.value.id == "sys":
            return True
    return False
