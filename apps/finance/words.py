"""المبلغ بالحروف: الدينار والدرهم. الدرهم هو ثلاثة الأرقام العشرية."""

from decimal import Decimal

_ONES = {
    0: "صفر",
    1: "واحد",
    2: "اثنان",
    3: "ثلاثة",
    4: "أربعة",
    5: "خمسة",
    6: "ستة",
    7: "سبعة",
    8: "ثمانية",
    9: "تسعة",
    10: "عشرة",
    11: "أحد عشر",
    12: "اثنا عشر",
}
_TENS = {
    2: "عشرون",
    3: "ثلاثون",
    4: "أربعون",
    5: "خمسون",
    6: "ستون",
    7: "سبعون",
    8: "ثمانون",
    9: "تسعون",
}
_HUNDREDS = {
    1: "مئة",
    2: "مئتان",
    3: "ثلاثمئة",
    4: "أربعمئة",
    5: "خمسمئة",
    6: "ستمئة",
    7: "سبعمئة",
    8: "ثمانمئة",
    9: "تسعمئة",
}


def _under_hundred(value):
    if value < 13:
        return _ONES[value]
    if value < 20:
        return f"{_ONES[value - 10]} عشر"
    tens, ones = divmod(value, 10)
    if ones == 0:
        return _TENS[tens]
    return f"{_ONES[ones]} و{_TENS[tens]}"


def _under_thousand(value):
    hundreds, rest = divmod(value, 100)
    parts = []
    if hundreds:
        parts.append(_HUNDREDS[hundreds])
    if rest:
        parts.append(_under_hundred(rest))
    return " و".join(parts)


def _integer_words(value):
    if value == 0:
        return "صفر"
    millions, rest = divmod(value, 1000000)
    thousands, ones = divmod(rest, 1000)
    parts = []
    if millions:
        parts.append(_group(millions, "مليون", "مليونان", "ملايين"))
    if thousands:
        parts.append(_group(thousands, "ألف", "ألفان", "آلاف"))
    if ones:
        parts.append(_under_thousand(ones))
    return " و".join(parts)


def _group(count, singular, dual, plural):
    if count == 1:
        return singular
    if count == 2:
        return dual
    if 3 <= count <= 10:
        return f"{_under_thousand(count)} {plural}"
    return f"{_under_thousand(count)} {singular}ًا"


def _unit(count, one, two, plural, accusative):
    if count == 1:
        return one
    if count == 2:
        return two
    if 3 <= count <= 10:
        name = _integer_words(count)
        return f"{name} {plural}"
    return f"{_integer_words(count)} {accusative}"


def amount_in_words(amount):
    """مثل 1.500: دينار واحد وخمسمئة درهم."""
    amount = Decimal(amount).quantize(Decimal("0.001"))
    if amount < 0:
        amount = -amount
    dinars = int(amount)
    dirhams = int((amount - Decimal(dinars)) * Decimal(1000))
    if dinars == 0 and dirhams == 0:
        return "صفر دينار"
    parts = []
    if dinars or not dirhams:
        parts.append(_unit(dinars, "دينار واحد", "ديناران", "دنانير", "دينارًا"))
    if dirhams:
        parts.append(_unit(dirhams, "درهم واحد", "درهمان", "دراهم", "درهمًا"))
    return " و".join(parts)
