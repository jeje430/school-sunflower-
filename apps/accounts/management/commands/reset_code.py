"""يصدر رمز دخول جديد من طرفية الخادم ويفك قفل الحساب."""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.accounts.security import clear_account_lock, generate_access_code, require_code_change
from apps.academics.audit import write_audit


class Command(BaseCommand):
    help = "يصدر رمزًا جديدًا ويفك القفل. الرمز القديم يتوقف فورًا، والجديد يُطبع مرة واحدة."

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, *args, **options):
        email = options["email"].strip()
        account = User.objects.filter(email__iexact=email).first()
        if account is None:
            raise CommandError("لا يوجد حساب بهذا البريد.")
        code = generate_access_code()
        account.set_password(code)
        account.must_change_password = require_code_change()
        account.save(update_fields=["password", "must_change_password"])
        clear_account_lock(account)
        write_audit(
            None,
            "reset_code",
            "accounts_user",
            account.pk,
            new_value={"email": account.email, "source": "console"},
        )
        self.stdout.write(code)
