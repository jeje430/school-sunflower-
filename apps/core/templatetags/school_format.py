from django import template

from apps.academics.profile import apply_digits, format_when

register = template.Library()


@register.filter
def school_date(value):
    return format_when(value)


@register.filter
def school_digits(value):
    return apply_digits(value)
