"""مستخدم المدرسة وأدواره.

طرق الدخول المتفق عليها (الشاشات تُبنى في الخطوة التالية):
- المدير: اسم مستخدم وكلمة مرور، بدون رمز بريد، حتى المدير الثاني.
- الموظف المالي، موظف التسجيل، المعلم: رمز لمرة واحدة على الإيميل.
- ولي الأمر: ليس حساب OTP. يُنشأ مع الطالب، ويدخل بإيميله والرمز الذي تعطيه الإدارة.
"""

from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models


class SchoolUserManager(UserManager):
    """إنشاء المستخدمين مع بريد إجباري ودور واضح."""

    def create_user(self, username, email=None, password=None, **extra_fields):
        if not email:
            raise ValueError("البريد الإلكتروني مطلوب لكل حساب")
        email = self.normalize_email(email)
        username = self.model.normalize_username(username)
        user = self.model(username=username, email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("role", User.Role.ADMIN)
        if extra_fields.get("is_staff") is not True:
            raise ValueError("المدير يجب أن يكون is_staff=True")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("المدير يجب أن يكون is_superuser=True")
        if extra_fields.get("role") != User.Role.ADMIN:
            raise ValueError("حساب المدير الأعلى يجب أن يكون دوره مديرًا")
        return self.create_user(username, email, password, **extra_fields)


class User(AbstractUser):
    """حساب واحد لكل شخص. البريد فريد حتى لا يختلط الدخول."""

    class Role(models.TextChoices):
        ADMIN = "admin", "مدير"
        FINANCE = "finance", "موظف مالي"
        REGISTRAR = "registrar", "موظف تسجيل"
        TEACHER = "teacher", "معلم"
        GUARDIAN = "guardian", "ولي أمر"

    # الأدوار التي تدخل برمز البريد. المدير وولي الأمر خارج هذه القائمة عمدًا.
    OTP_ROLES = (Role.FINANCE, Role.REGISTRAR, Role.TEACHER)

    email = models.EmailField("البريد الإلكتروني", unique=True)
    role = models.CharField(
        "الدور",
        max_length=20,
        choices=Role.choices,
        # أقل صلاحية هي الافتراض. المدير يُحدَّد صراحة حتى لا يُنشأ بالخطأ.
        default=Role.GUARDIAN,
    )

    objects = SchoolUserManager()

    # Django يطلب البريد عند إنشاء مدير من الطرفية.
    REQUIRED_FIELDS = ["email"]

    class Meta:
        verbose_name = "مستخدم"
        verbose_name_plural = "المستخدمون"
        indexes = [
            models.Index(fields=["role"]),
        ]

    def __str__(self):
        return f"{self.get_full_name() or self.username} ({self.get_role_display()})"

    @property
    def uses_password_login(self):
        """المدير فقط يدخل باسم المستخدم وكلمة المرور."""
        return self.role == self.Role.ADMIN

    @property
    def uses_email_otp(self):
        """المعلم والموظف المالي وموظف التسجيل."""
        return self.role in self.OTP_ROLES

    @property
    def uses_guardian_code(self):
        """ولي الأمر يدخل من رابط خاص بإيميل ورمز ثابت تعطيه الإدارة."""
        return self.role == self.Role.GUARDIAN
