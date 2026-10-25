from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    # الاسم الداخلي الذي يُشار إليه في AUTH_USER_MODEL
    label = "accounts"
    verbose_name = "الحسابات"

    def ready(self):
        from django.conf import settings

        if settings.DEBUG:
            return
        import sys

        skipped = {
            "migrate",
            "makemigrations",
            "test",
            "collectstatic",
            "create_admin",
            "reset_code",
            "unlock_user",
        }
        if any(arg in skipped for arg in sys.argv):
            return
        from django.core.exceptions import ImproperlyConfigured

        from .security import default_credential_exists

        if default_credential_exists():
            raise ImproperlyConfigured(
                "يوجد حساب بكلمة مرور افتراضية معروفة. غيّرها قبل تشغيل الإنتاج."
            )
