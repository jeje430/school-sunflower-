from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    # الاسم الداخلي الذي يُشار إليه في AUTH_USER_MODEL
    label = "accounts"
    verbose_name = "الحسابات"
