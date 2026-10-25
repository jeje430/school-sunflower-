"""توحيد كتابة الأسماء العربية قبل مقارنة التكرار."""

import re

# التشكيل والعلامات القرآنية والتطويل.
_MARKS = re.compile("[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_ALEF = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"})


def normalize_arabic(value):
    """يشيل التشكيل والتطويل، ويوحّد الألف والياء والهاء، ويلغي المسافات.

    «عبد الله» و«عبدالله» يصيران نفس النص.
    """
    text = "" if value is None else str(value)
    text = _MARKS.sub("", text)
    text = text.translate(_ALEF)
    text = text.replace("ى", "ي").replace("ة", "ه")
    return "".join(text.split())


def identity_key(given_name, father_name, grandfather_name, family_name, mother_name):
    """مفتاح الاسم الرباعي مع اسم الأم بعد التوحيد."""
    parts = (
        given_name,
        father_name,
        grandfather_name,
        family_name,
        mother_name,
    )
    return "|".join(normalize_arabic(part) for part in parts)
