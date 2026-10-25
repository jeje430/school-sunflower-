"""ينشئ مدير المدرسة. الرمز يُولَّد ويُطبع مرة واحدة."""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email

from apps.accounts.models import User
from apps.accounts.security import generate_access_code, require_code_change
from apps.academics.audit import write_audit


class Command(BaseCommand):
    help = "ينشئ حساب مدير بالبريد. رمز الدخول يُطبع مرة واحدة ولا يُحفظ في الملفات."

    def add_arguments(self, parser):
        parser.add_argument("--email", default="")
        parser.add_argument("--phone", default="")
        parser.add_argument("--noinput", action="store_true")

    def handle(self, *args, **options):
        if options["noinput"]:
            email = options["email"].strip()
            phone = options["phone"].strip()
            if not email:
                raise CommandError("مع --noinput ضع --email.")
        else:
            email = input("البريد الإلكتروني: ").strip()
            phone = input("الهاتف (اختياري): ").strip()
        try:
            validate_email(email)
        except ValidationError:
            raise CommandError("البريد الإلكتروني غير صالح.")
        if User.objects.filter(email__iexact=email).exclude(role=User.Role.GUARDIAN).exists() or User.objects.filter(username__iexact=email).exists():
            raise CommandError("هذا البريد مستخدم.")
        code = generate_access_code()
        account = User.objects.create_superuser(
            username=email,
            email=email,
            password=code,
            phone=phone,
            role=User.Role.ADMIN,
            first_name=email.split("@", 1)[0],
            must_change_password=require_code_change(),
        )
        write_audit(
            None,
            "create_user",
            "accounts_user",
            account.pk,
            new_value={"email": account.email, "role": account.role, "source": "create_admin"},
        )
        self.stdout.write(code)
        self.stdout.write(self.style.SUCCESS(f"تم إنشاء المدير {account.email}. الرمز أعلاه يُعرض هذه المرة فقط."))
