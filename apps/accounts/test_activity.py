"""نشاط الموظفين: آخر ظهور، السجل، إنهاء الجلسة، وبطاقة الأمان."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import Client, TestCase
from django.utils import timezone

from apps.academics.models import AuditLog
from apps.accounts.activity import LOGIN_ACTIONS

User = get_user_model()
HOST = {"HTTP_HOST": "127.0.0.1"}


def _user(username, role):
    return User.objects.create_user(
        username,
        f"{username}@example.com",
        "Correct-pass-1",
        role=role,
        phone="0912000000",
        first_name=username,
    )


class ActivityTests(TestCase):
    def setUp(self):
        self.admin = _user("act-admin", User.Role.ADMIN)
        self.finance = _user("act-finance", User.Role.FINANCE)
        self.client.force_login(self.admin)

    def test_last_seen_writes_at_most_once_a_minute(self):
        self.client.get("/welcome/", **HOST)
        first = User.objects.get(pk=self.admin.pk).last_seen
        self.assertIsNotNone(first)
        User.objects.filter(pk=self.admin.pk).update(last_seen=first - timedelta(minutes=30))
        self.client.get("/welcome/", **HOST)
        self.assertEqual(User.objects.get(pk=self.admin.pk).last_seen, first - timedelta(minutes=30))
        session = self.client.session
        session["last_seen_mark"] = (timezone.now() - timedelta(minutes=2)).isoformat()
        session.save()
        self.client.get("/welcome/", **HOST)
        self.assertGreater(User.objects.get(pk=self.admin.pk).last_seen, first)

    def test_screen_is_admin_only_and_hides_personal_payload(self):
        for role, name in (
            (User.Role.FINANCE, "act-fin2"),
            (User.Role.REGISTRAR, "act-reg"),
            (User.Role.TEACHER, "act-teacher"),
        ):
            person = _user(name, role)
            self.client.force_login(person)
            self.assertEqual(self.client.get("/activity/", **HOST).status_code, 403)
        self.client.force_login(self.admin)
        secret = "SECRET-CODE-99"
        national = "119900112233"
        AuditLog.objects.create(
            actor=self.finance,
            actor_role=User.Role.FINANCE,
            action="archive_student",
            table_name="students",
            row_id="0",
            new_value={"password": secret, "national_id": national, "phone": "0919999999"},
            payload={"password": secret},
        )
        page = self.client.get("/activity/", **HOST)
        self.assertContains(page, "الأمان")
        self.assertContains(page, "أرشف طالب")
        self.assertNotContains(page, secret)
        self.assertNotContains(page, national)
        self.assertNotContains(page, "0919999999")
        self.finance.last_seen = timezone.now()
        self.finance.save(update_fields=["last_seen"])
        online = self.client.get("/activity/", **HOST)
        self.assertContains(online, "متصل الآن")
        self.finance.last_seen = timezone.now() - timedelta(hours=3)
        self.finance.save(update_fields=["last_seen"])
        away = self.client.get("/activity/", **HOST)
        self.assertContains(away, "غير متصل")

    def test_failed_logins_and_history_device(self):
        AuditLog.objects.create(
            actor=self.finance,
            actor_role=User.Role.FINANCE,
            action="login_failure",
            table_name="accounts_user",
            row_id=str(self.finance.pk),
            ip_address="10.4.4.4",
            new_value={"device": "Chrome على Windows", "identifier": self.finance.email},
        )
        old = AuditLog.objects.create(
            actor=self.finance,
            actor_role=User.Role.FINANCE,
            action="login_failure",
            table_name="accounts_user",
            row_id=str(self.finance.pk),
        )
        AuditLog.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=2))
        page = self.client.get("/activity/", **HOST)
        row = next(account for account in page.context["staff"] if account.pk == self.finance.pk)
        self.assertEqual(row.failed_24h, 1)
        detail = self.client.get(f"/activity/{self.finance.pk}/", **HOST)
        self.assertContains(detail, "Chrome على Windows")
        self.assertContains(detail, "10.4.4.4")
        self.assertContains(detail, "فشل")

    def test_end_session_and_disable_are_logged(self):
        other = Client()
        other.force_login(self.finance)
        key = other.session.session_key
        self.client.post(f"/activity/{self.finance.pk}/end/", **HOST)
        self.assertFalse(Session.objects.filter(session_key=key).exists())
        self.assertTrue(AuditLog.objects.filter(action="end_session", row_id=str(self.finance.pk)).exists())
        refused = self.client.post(f"/activity/{self.admin.pk}/end/", **HOST, follow=True)
        self.assertContains(refused, "لا يمكن إنهاء جلستك")
        blocked = self.client.post(f"/activity/{self.admin.pk}/disable/", **HOST, follow=True)
        self.assertContains(blocked, "لا يمكن إيقاف آخر مدير نشط")
        self.assertTrue(User.objects.get(pk=self.admin.pk).is_active)

    def test_export_follows_filters_and_retention_drops_old_logins(self):
        AuditLog.objects.create(
            actor=self.admin,
            actor_role=User.Role.ADMIN,
            action="record_payment",
            table_name="payments",
            row_id="0",
        )
        AuditLog.objects.create(
            actor=self.finance,
            actor_role=User.Role.FINANCE,
            action="archive_student",
            table_name="students",
            row_id="0",
        )
        exported = self.client.get("/activity/?action=archive_student&export=csv", **HOST)
        body = exported.content.decode("utf-8-sig")
        self.assertEqual(exported.content[:3], b"\xef\xbb\xbf", exported.content[:80])
        self.assertIn("أرشف طالب", body)
        self.assertNotIn("سجّل دفعة", body)
        old_login = AuditLog.objects.create(
            actor=self.finance,
            actor_role=User.Role.FINANCE,
            action="login_success",
            table_name="accounts_user",
            row_id=str(self.finance.pk),
        )
        AuditLog.objects.filter(pk=old_login.pk).update(created_at=timezone.now() - timedelta(days=200))
        old_payment = AuditLog.objects.create(
            actor=self.admin,
            actor_role=User.Role.ADMIN,
            action="record_payment",
            table_name="payments",
            row_id="9",
        )
        AuditLog.objects.filter(pk=old_payment.pk).update(created_at=timezone.now() - timedelta(days=200))
        self.client.post(
            "/activity/",
            {"action": "security", "online_minutes": "5", "code_length": "8", "history_days": "90"},
            **HOST,
        )
        self.assertFalse(AuditLog.objects.filter(pk=old_login.pk).exists())
        self.assertTrue(AuditLog.objects.filter(pk=old_payment.pk).exists())
        self.assertIn("login_success", LOGIN_ACTIONS)
