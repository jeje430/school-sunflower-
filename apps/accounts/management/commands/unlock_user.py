"""يفك قفل الدخول من طرفية الخادم إذا انحبست المدرسة من المتصفح."""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import LoginLock, User
from apps.accounts.security import clear_account_lock, clear_lock
from apps.academics.audit import write_audit


class Command(BaseCommand):
    help = "يفك قفل حساب أو عنوان. القفل ينفتح وحده بعد 15 دقيقة أيضًا."

    def add_arguments(self, parser):
        parser.add_argument("email", nargs="?", default="")
        parser.add_argument("--ip", default="")

    def handle(self, *args, **options):
        email = options["email"].strip()
        ip = options["ip"].strip()
        if not email and not ip:
            raise CommandError("اذكر البريد أو --ip.")
        if email:
            account = User.objects.filter(email__iexact=email).first()
            if account is None:
                raise CommandError("لا يوجد حساب بهذا البريد.")
            clear_account_lock(account)
            write_audit(
                None,
                "unlock_user",
                "accounts_user",
                account.pk,
                new_value={"email": account.email, "source": "console"},
            )
            self.stdout.write(self.style.SUCCESS(f"فُك قفل الحساب {account.email}."))
        if ip:
            clear_lock(LoginLock.Kind.IP, ip)
            write_audit(
                None,
                "unlock_user",
                "login_lock",
                ip,
                new_value={"ip": ip, "source": "console"},
            )
            self.stdout.write(self.style.SUCCESS(f"فُك قفل العنوان {ip}."))
