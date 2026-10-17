from django.contrib import admin

from .models import Student


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ("number", "given_name", "family_name", "grade", "gender", "registration_year")
    search_fields = ("number", "given_name", "family_name", "national_id")
    list_filter = ("grade", "gender")
