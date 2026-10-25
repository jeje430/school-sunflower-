"""أوامر التجربة ترفض قاعدة المدرسة ووضع الإنتاج."""

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from apps.core.demo_db import require_demo_database


class DemoGuardTests(SimpleTestCase):
    def test_commands_refuse_when_debug_is_off(self):
        with override_settings(DEBUG=False):
            with self.assertRaises(CommandError):
                call_command("seed_demo")
            with self.assertRaises(CommandError):
                call_command("reset_demo")

    def test_writing_requires_the_demo_database_name(self):
        with self.assertRaises(CommandError):
            require_demo_database()
