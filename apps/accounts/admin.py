"""تسجيل المستخدم في لوحة Django المؤقتة إلى أن تُبنى شاشات المدرسة."""

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import User


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    list_display = ("username", "email", "first_name", "last_name", "role", "is_active")
    list_filter = ("role", "is_active", "is_staff")
    search_fields = ("username", "email", "first_name", "last_name")
    ordering = ("username",)

    # حقل الدور يظهر عند تعديل حساب موجود.
    fieldsets = DjangoUserAdmin.fieldsets + (
        ("دور المستخدم في المدرسة", {"fields": ("role",)}),
    )
    # وعند إضافة حساب جديد من اللوحة المؤقتة.
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("username", "email", "role", "password1", "password2"),
            },
        ),
    )
