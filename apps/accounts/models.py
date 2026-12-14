"""مستخدم المدرسة وأدواره.

طرق الدخول المتفق عليها (الشاشات تُبنى في الخطوة التالية):
- المدير: اسم مستخدم وكلمة مرور، بدون رمز بريد، حتى المدير الثاني.
- الموظف المالي، موظف التسجيل، المعلم: رمز لمرة واحدة على الإيميل.
- ولي الأمر: ليس حساب OTP. يُنشأ مع الطالب، ويدخل بإيميله والرمز الذي تعطيه الإدارة.
"""

from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower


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

    def with_role(self, role):
        return self.filter(Q(role=role) | Q(role_rows__role=role)).distinct()


class User(AbstractUser):
    """حساب واحد لكل شخص. البريد فريد حتى لا يختلط الدخول."""

    class Role(models.TextChoices):
        ADMIN = "admin", "مدير"
        GENERAL_STAFF = "general_staff", "موظف عام"
        FINANCE = "finance", "موظف مالي"
        REGISTRAR = "registrar", "موظف تسجيل"
        TEACHER = "teacher", "معلم"
        EXAMS = "exams_coordinator", "منسق/ة الامتحانات"
        GUARDIAN = "guardian", "ولي أمر"

    # الأدوار التي تدخل برمز البريد. المدير وولي الأمر خارج هذه القائمة عمدًا.
    OTP_ROLES = (Role.FINANCE, Role.REGISTRAR, Role.TEACHER, Role.EXAMS)

    email = models.EmailField("البريد الإلكتروني")
    phone = models.CharField("الهاتف", max_length=30, blank=True, default="")
    must_change_password = models.BooleanField("يلزمه تغيير الرمز عند الدخول", default=False)
    last_seen = models.DateTimeField("آخر نشاط", null=True, blank=True)
    role = models.CharField(
        "الدور",
        max_length=20,
        choices=Role.choices,
        # أقل صلاحية هي الافتراض. المدير يُحدَّد صراحة حتى لا يُنشأ بالخطأ.
        default=Role.GUARDIAN,
    )

    objects = SchoolUserManager()

    REQUIRED_FIELDS = ["email"]

    class Meta:
        verbose_name = "مستخدم"
        verbose_name_plural = "المستخدمون"
        indexes = [
            models.Index(fields=["role"]),
        ]
        constraints = [
            models.UniqueConstraint(
                Lower("email"),
                condition=~Q(role="guardian"),
                name="staff_email_ci_unique",
            ),
            models.UniqueConstraint(
                Lower("email"),
                condition=Q(role="guardian"),
                name="guardian_email_ci_unique",
            ),
        ]

    def __str__(self):
        return f"{self.get_full_name() or self.username} ({self.get_role_display()})"

    @property
    def uses_password_login(self):
        """كل الموظفين يدخلون بكلمة مرور. ولي الأمر له مسار لاحق."""
        return self.role in (
            self.Role.ADMIN,
            self.Role.GENERAL_STAFF,
            self.Role.FINANCE,
            self.Role.REGISTRAR,
            self.Role.TEACHER,
            self.Role.EXAMS,
        )

    @property
    def uses_email_otp(self):
        """المعلم والموظف المالي وموظف التسجيل."""
        return self.role in self.OTP_ROLES

    @property
    def uses_guardian_code(self):
        """ولي الأمر يدخل من رابط خاص بإيميل ورمز ثابت تعطيه الإدارة."""
        return self.role == self.Role.GUARDIAN

    def role_names(self):
        """كل الأدوار الفعّالة. المدير وولي الأمر لا يُجمعان مع غيرهما."""
        cached = getattr(self, "_role_names_cache", None)
        if cached is not None:
            return cached
        if self.role in (self.Role.ADMIN, self.Role.GUARDIAN) or not self.pk:
            names = frozenset({self.role}) if self.role else frozenset()
        else:
            names = {row.role for row in self.role_rows.all()}
            if self.role:
                names.add(self.role)
            names = frozenset(names)
        self._role_names_cache = names
        return names

    def ordered_roles(self):
        order = (
            self.Role.ADMIN,
            self.Role.GENERAL_STAFF,
            self.Role.REGISTRAR,
            self.Role.FINANCE,
            self.Role.TEACHER,
            self.Role.EXAMS,
            self.Role.GUARDIAN,
        )
        names = self.role_names()
        return [role for role in order if role in names]

    def has_role(self, *roles):
        names = self.role_names()
        return any(role in names for role in roles)

    def replace_roles(self, roles):
        """يستبدل أدوار الموظف. المدير يبقى وحده إن وُجد في القائمة."""
        order = (
            self.Role.GENERAL_STAFF,
            self.Role.REGISTRAR,
            self.Role.FINANCE,
            self.Role.TEACHER,
            self.Role.EXAMS,
        )
        if self.Role.ADMIN in roles:
            chosen = [self.Role.ADMIN]
        else:
            chosen = [role for role in order if role in roles]
        if not chosen:
            raise ValueError("empty roles")
        previous = self.ordered_roles()
        self.role_rows.all().delete()
        self.role = chosen[0]
        self.is_staff = chosen[0] == self.Role.ADMIN
        self.is_superuser = self.is_staff
        self.save(update_fields=["role", "is_staff", "is_superuser"])
        if chosen[0] != self.Role.ADMIN:
            UserRole.objects.bulk_create([UserRole(user=self, role=role) for role in chosen])
        self._role_names_cache = None
        return previous, self.ordered_roles()


class GuardianProfile(models.Model):
    """ولي أمر لعائلة واحدة. الحساب منفصل عن أي حساب موظف بالبريد نفسه."""

    class Relation(models.TextChoices):
        FATHER = "father", "أب"
        MOTHER = "mother", "أم"
        OTHER = "other", "غير ذلك"

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="guardian_profile")
    family = models.ForeignKey(
        "students.Family",
        verbose_name="العائلة",
        on_delete=models.PROTECT,
        related_name="guardians",
    )
    full_name = models.CharField("الاسم", max_length=150)
    relation = models.CharField("القرابة", max_length=20, choices=Relation.choices)

    class Meta:
        db_table = "guardian_profiles"
        verbose_name = "ولي أمر"
        verbose_name_plural = "أولياء الأمور"

    def __str__(self):
        return self.full_name


class UserRole(models.Model):
    """دور إضافي لموظف. المدير وولي الأمر لا يُخزَّنان هنا."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="role_rows")
    role = models.CharField("الدور", max_length=20)

    class Meta:
        db_table = "user_roles"
        verbose_name = "دور موظف"
        verbose_name_plural = "أدوار الموظفين"
        constraints = [
            models.UniqueConstraint(fields=["user", "role"], name="user_role_unique"),
        ]


class LoginLock(models.Model):
    """عداد محاولات الدخول. ينفتح وحده بعد ربع ساعة، ويمكن للمدير أو الطرفية فكّه قبل ذلك."""

    class Kind(models.TextChoices):
        ACCOUNT = "account", "حساب"
        IP = "ip", "عنوان"

    kind = models.CharField(max_length=20, choices=Kind.choices)
    key = models.CharField(max_length=320)
    failures = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "قفل دخول"
        verbose_name_plural = "أقفال الدخول"
        constraints = [
            models.UniqueConstraint(fields=("kind", "key"), name="login_lock_kind_key"),
        ]
