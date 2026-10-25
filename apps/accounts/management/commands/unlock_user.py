"""يفك قفل الدخول من طرفية الخادم إذا انحبست المدرسة من المتصفح."""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import LoginLock
from apps.accounts.security import AccountLookupError, clear_account_lock, clear_lock, one_account
from apps.academics.audit import write_audit


class Command(BaseCommand):
    help = "يفك قفل حساب أو عنوان. القفل ينفتح وحده بعد 15 دقيقة أيضًا."

    def add_arguments(self, parser):
        parser.add_argument("email", nargs="?", default="")
        parser.add_argument("--ip", default="")
        parser.add_argument("--role", default="")

    def handle(self, *args, **options):
        email = options["email"].strip()
        ip = options["ip"].strip()
        if not email and not ip:
            raise CommandError("اذكر البريد أو --ip.")
        if email:
            account = _account(email, options["role"])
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


def _account(email, role):
    try:
        return one_account(email, role)
    except AccountLookupError as exc:
        if exc.code == "ambiguous":
            raise CommandError("هذا البريد لحساب موظف وولي أمر. أضف --role staff أو --role guardian.")
        raise CommandError("لا يوجد حساب بهذا البريد.")
