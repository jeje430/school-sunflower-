"""توحيد رقم واتساب. الرقم يُحفظ حتى لو بدا غير صالح، والتنبيه يظهر للموظف."""

import re

from apps.academics.models import SchoolSetting

COUNTRY_SETTING = "whatsapp_country_code"
DEFAULT_COUNTRY = "218"


def country_code():
    row = SchoolSetting.objects.filter(key=COUNTRY_SETTING).first()
    digits = re.sub(r"\D", "", "" if row is None else row.value)
    return digits or DEFAULT_COUNTRY


def normalize_phone(value, code=None):
    """يرجع الرقم الدولي وصلاحيته. الفراغ صالح لأنه يعني الرجوع لهاتف الأب أو الأم."""
    code = code or country_code()
    digits = re.sub(r"\D", "", "" if value is None else str(value))
    if not digits:
        return "", True
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("0"):
        digits = code + digits[1:]
    valid = digits.isdigit() and digits.startswith(code) and 11 <= len(digits) <= 15
    return digits, valid


def contact_choice(family):
    """واتساب العائلة، ثم هاتف الأب، ثم هاتف الأم."""
    options = []
    if (getattr(family, "whatsapp_number", "") or "").strip():
        options.append(("whatsapp", "واتساب العائلة", family.whatsapp_number))
    if (getattr(family, "father_phone", "") or "").strip():
        options.append(("father", "هاتف الأب", family.father_phone))
    if (getattr(family, "mother_phone", "") or "").strip():
        options.append(("mother", "هاتف الأم", family.mother_phone))
    if not options:
        return {"source": "", "label": "لا رقم", "number": "", "valid": False}
    source, label, raw = options[0]
    number, valid = normalize_phone(raw)
    return {"source": source, "label": label, "number": number, "valid": valid}
