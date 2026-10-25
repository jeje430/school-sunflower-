"""حساب خصم الإخوة.

الدالة تقرأ الأسعار والقواعد من المعطيات فقط. لا يوجد سعر أو نسبة أو اسم صف مكتوب هنا.
الأرقام من نوع Decimal حتى ما تضيع القروش.
"""

from decimal import Decimal, ROUND_HALF_UP

MONEY = Decimal("0.001")


def _money(value):
    """يحوّل المبلغ إلى ثلاثة أرقام عشرية. العدد العشري العائم مرفوض لأنه يخطئ."""
    if isinstance(value, float):
        raise TypeError("المبلغ لازم يكون Decimal وليس عددًا عائمًا.")
    return Decimal(value).quantize(MONEY, rounding=ROUND_HALF_UP)


def _pick_rule(rules, sibling_count):
    """أعلى حد أدنى يناسب العدد. الأولوية تفصل التعادل، والرقم الأكبر يفوز."""
    if sibling_count <= 1:
        return None
    matching = []
    for rule in rules:
        if not rule.get("is_active"):
            continue
        if int(rule["min_siblings"]) <= sibling_count:
            matching.append(rule)
    if not matching:
        return None
    matching.sort(
        key=lambda rule: (
            int(rule["min_siblings"]),
            int(rule.get("priority") or 0),
            int(rule.get("id") or 0),
        )
    )
    return matching[-1]


def _discount(rule, base, bases):
    kind = rule["rule_type"]
    if kind == "lowest_class_price":
        return base - min(bases)
    if kind == "percentage":
        if rule.get("value") is None:
            raise ValueError("قاعدة النسبة تحتاج قيمة.")
        rate = Decimal(rule["value"])
        return _money(base * rate / Decimal("100"))
    if kind == "fixed_amount":
        if rule.get("value") is None:
            raise ValueError("قاعدة المبلغ الثابت تحتاج قيمة.")
        return _money(rule["value"])
    raise ValueError("نوع القاعدة غير معروف.")


def calculateSiblingPricing(siblings, classFees, rules):
    """يرجع لكل ابن: السعر الأصلي، الخصم، السعر النهائي، والقاعدة.

    إذا كان الابن معدّلًا يدويًا نُبقي أرقامه كما هي ونعلّم preserved_manual.
    إعادة الحساب لا تستبدل تعديل المدير.
    """
    fees = {str(key): _money(amount) for key, amount in classFees.items()}
    bases = []
    for child in siblings:
        class_id = str(child["class_id"])
        if class_id not in fees:
            raise ValueError("لا يوجد سعر لهذا الصف في المعطيات.")
        bases.append(fees[class_id])

    rule = _pick_rule(rules, len(siblings))
    rows = []
    for child, base in zip(siblings, bases):
        if rule is None:
            discount = Decimal("0.000")
            rule_id = None
        else:
            discount = _discount(rule, base, bases)
            rule_id = rule.get("id")
        if discount < 0:
            discount = Decimal("0.000")
        if discount > base:
            discount = base
        discount = _money(discount)
        final = _money(base - discount)
        rows.append(
            {
                "key": child.get("key"),
                "base_amount": base,
                "discount_amount": discount,
                "final_amount": final,
                "rule_id": rule_id,
                "preserved_manual": False,
            }
        )

    kept = []
    for child, row in zip(siblings, rows):
        if not child.get("is_manual_override"):
            kept.append(row)
            continue
        kept.append(
            {
                "key": child.get("key"),
                "base_amount": _money(child["base_amount"]),
                "discount_amount": _money(child["discount_amount"]),
                "final_amount": _money(child["final_amount"]),
                "rule_id": child.get("rule_id"),
                "preserved_manual": True,
                "suggested": row,
            }
        )
    return kept
