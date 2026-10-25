"""يصدر رمز دخول جديد من طرفية الخادم ويفك قفل الحساب."""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.security import (
    AccountLookupError,
    clear_account_lock,
    generate_access_code,
    one_account,
    require_code_change,
)
from apps.academics.audit import write_audit


class Command(BaseCommand):
    help = "يصدر رمزًا جديدًا ويفك القفل. الرمز القديم يتوقف فورًا، والجديد يُطبع مرة واحدة."

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--role", default="")

    def handle(self, *args, **options):
        email = options["email"].strip()
        account = _account(email, options["role"])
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


def _account(email, role):
    try:
        return one_account(email, role)
    except AccountLookupError as exc:
        if exc.code == "ambiguous":
            raise CommandError("هذا البريد لحساب موظف وولي أمر. أضف --role staff أو --role guardian.")
        raise CommandError("لا يوجد حساب بهذا البريد.")
