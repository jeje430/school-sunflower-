"""حفظ الإخوة في عملية واحدة، وحساب السعر من الجداول."""

from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.models import (
    AcademicYear,
    ClassFee,
    SchoolClass,
    SchoolSetting,
    SiblingDiscountRule,
    StudentFee,
)
from apps.academics.pricing import calculateSiblingPricing

from .models import Family, Student
from .normalize import identity_key, normalize_arabic
from .phones import normalize_phone


def form_bounds():
    """حدود عدد البطاقات من الإعدادات. إذا غاب الإعداد لا نخترع رقمًا."""
    rows = {
        item.key: item.value
        for item in SchoolSetting.objects.filter(
            key__in=("min_siblings_on_form", "max_siblings_on_form")
        )
    }
    low = rows.get("min_siblings_on_form", "")
    high = rows.get("max_siblings_on_form", "")
    if not (str(low).isdigit() and str(high).isdigit()):
        return None
    return int(low), int(high)


def _rule_rows():
    return [
        {
            "id": rule.pk,
            "min_siblings": rule.min_siblings,
            "rule_type": rule.rule_type,
            "value": rule.value,
            "is_active": rule.is_active,
            "priority": rule.priority,
        }
        for rule in SiblingDiscountRule.objects.all()
    ]


def price_preview(year_id, class_ids):
    """أسعار المعاينة. المفتاح هو ترتيب البطاقة في النموذج."""
    if not str(year_id).isdigit():
        return {"ok": False, "error": "اختر السنة الدراسية."}
    year = AcademicYear.objects.filter(pk=year_id).first()
    if year is None:
        return {"ok": False, "error": "اختر السنة الدراسية."}
    siblings = []
    for index, class_id in enumerate(class_ids):
        if not str(class_id).isdigit():
            return {"ok": False, "error": "اختر صف كل طالب."}
        siblings.append({"key": str(index), "class_id": int(class_id)})
    fees = {
        item.school_class_id: item.tuition_amount
        for item in ClassFee.objects.filter(academic_year=year)
    }
    if any(child["class_id"] not in fees for child in siblings):
        return {"ok": False, "error": "أحد الصفوف ليس له سعر في هذه السنة."}
    rows = calculateSiblingPricing(siblings, fees, _rule_rows())
    return {
        "ok": True,
        "rows": [
            {
                "key": row["key"],
                "base_amount": str(row["base_amount"]),
                "discount_amount": str(row["discount_amount"]),
                "final_amount": str(row["final_amount"]),
                "rule_id": row["rule_id"],
            }
            for row in rows
        ],
    }


def _date(value):
    value = (value or "").strip()
    if value == "":
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return False


def _decimal(value):
    value = (value or "").strip().replace(",", ".")
    if value == "":
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return False


def enroll(request):
    """ينشئ العائلة والطلاب ورسومهم. يرجع أخطاء عربية أو None عند النجاح."""
    bounds = form_bounds()
    if bounds is None:
        return {"error": "حدود عدد الإخوة غير محفوظة في الإعدادات."}, None
    low, high = bounds
    siblings_on = request.POST.get("siblings") == "1"
    try:
        count = int(request.POST.get("count", "1"))
    except ValueError:
        count = 0
    if not siblings_on:
        count = 1
    elif count < low or count > high:
        return {"error": "عدد الإخوة خارج الحد المحفوظ في الإعدادات."}, None

    year = AcademicYear.objects.filter(pk=request.POST.get("academic_year", "")).first()
    if year is None:
        return {"error": "اختر السنة الدراسية."}, None

    shared = {
        "father_name": request.POST.get("father_name", "").strip(),
        "grandfather_name": request.POST.get("grandfather_name", "").strip(),
        "family_name": request.POST.get("family_name", "").strip(),
        "mother_name": request.POST.get("mother_name", "").strip(),
        "father_phone": request.POST.get("father_phone", "").strip(),
        "mother_phone": request.POST.get("mother_phone", "").strip(),
        "address": request.POST.get("address", "").strip(),
        "parent_email": request.POST.get("parent_email", "").strip(),
    }
    raw_whatsapp = request.POST.get("whatsapp_number", "").strip()
    whatsapp_number, whatsapp_valid = normalize_phone(raw_whatsapp)
    shared["whatsapp_number"] = whatsapp_number
    whatsapp_warning = None
    if raw_whatsapp and not whatsapp_valid:
        whatsapp_warning = {
            "message": "رقم واتساب لا يبدو صالحًا، وحُفظ بعد توحيد كتابته.",
            "url": "",
        }
    nationality = request.POST.get("nationality", "").strip()
    second_phone = request.POST.get("second_phone", "").strip() or shared["father_phone"]
    required = (
        shared["father_name"],
        shared["grandfather_name"],
        shared["family_name"],
        shared["father_phone"],
        shared["address"],
        nationality,
    )
    if not all(required):
        return {"error": "أكمل بيانات العائلة: الأب والجد واللقب والهاتف والعنوان والجنسية."}, None

    cards = []
    for index in range(count):
        card, error = _card(request, index)
        if error:
            return {"error": error}, None
        cards.append(card)

    duplicates = _duplicates(cards, shared)
    warnings = _phone_warnings(cards, shared)
    if whatsapp_warning:
        warnings.append(whatsapp_warning)
    if duplicates:
        return {"duplicates": duplicates, "warnings": warnings}, None

    fees = {
        item.school_class_id: item.tuition_amount
        for item in ClassFee.objects.filter(academic_year=year)
    }
    if any(card["school_class"].pk not in fees for card in cards):
        return {"error": "أحد الصفوف ليس له سعر في هذه السنة. حدّده من الإعدادات."}, None

    priced = calculateSiblingPricing(
        [{"key": str(index), "class_id": card["school_class"].pk} for index, card in enumerate(cards)],
        fees,
        _rule_rows(),
    )
    can_override = getattr(request.user, "role", "") == "admin"
    prepared = []
    for index, card in enumerate(cards):
        row = priced[index]
        choice = _override(request, index, card, row, can_override)
        if isinstance(choice, str):
            return {"error": choice}, None
        if choice.get("forbidden"):
            return {"forbidden": True}, None
        prepared.append((card, row, choice))

    from apps.finance.billing import InvoiceBlocked, chosen_plan, generate_invoices

    plan_choice = chosen_plan(request)
    if plan_choice.get("forbidden"):
        return {"forbidden": True}, None
    if plan_choice.get("error"):
        return {"error": plan_choice["error"]}, None

    try:
        with transaction.atomic():
            family = Family.objects.create(**shared)
            saved = []
            for card, row, choice in prepared:
                student = _student(card, shared, family, year, nationality, second_phone, choice["final_amount"])
                student.save()
                StudentFee.objects.create(
                    student=student,
                    academic_year=year,
                    base_amount=choice["base_amount"],
                    discount_amount=choice["discount_amount"],
                    final_amount=choice["final_amount"],
                    rule_id=choice["rule_id"],
                    is_manual_override=choice["manual"],
                    override_reason=choice["reason"],
                    overridden_by=request.user if choice["manual"] else None,
                    overridden_at=timezone.now() if choice["manual"] else None,
                )
                if choice["manual"]:
                    write_audit(
                        request.user,
                        "fee_override",
                        "student_fees",
                        student.pk,
                        {
                            "student": student.full_name,
                            "reason": choice["reason"],
                            "final_amount": str(choice["final_amount"]),
                            "suggested": str(row["final_amount"]),
                        },
                        old_value={"final_amount": str(row["final_amount"])},
                        new_value={
                            "final_amount": str(choice["final_amount"]),
                            "reason": choice["reason"],
                        },
                        request=request,
                    )
                saved.append(student.pk)
            problem = generate_invoices(
                Student.objects.filter(pk__in=saved),
                year,
                plan_choice.get("plan"),
                plan_choice.get("reason") or "",
                request,
            )
            if problem:
                raise InvoiceBlocked(problem)
            write_audit(
                request.user,
                "enroll_siblings",
                "families",
                family.pk,
                {"students": saved, "year": year.name, "count": len(saved)},
                request=request,
            )
    except InvoiceBlocked as exc:
        return {"error": exc.message}, None
    except IntegrityError as exc:
        return _constraint_duplicate(exc, cards, shared), None
    return {"warnings": warnings}, len(prepared)


def _constraint_duplicate(exc, cards, shared):
    """القيد في قاعدة البيانات هو الحاجز الأخير إذا تجاوز الطلب فحص النموذج."""
    text = str(exc)
    if "student_unique_name_key" in text or "student_unique_full_name" in text:
        key = identity_key(
            cards[0]["given_name"] if cards else "",
            shared["father_name"],
            shared["grandfather_name"],
            shared["family_name"],
            shared["mother_name"],
        ) if cards else ""
        existing = Student.objects.filter(name_key=key).first() if key else None
        return {
            "duplicates": [{
                "message": "هذا الاسم مع اسم الأم مسجّل مسبقًا، حتى لو اختلف التشكيل أو المسافات.",
                "url": reverse("students:update", args=[existing.pk]) if existing else "",
            }]
        }
    if "student_unique_seat" in text:
        seat = next((card["seat"] for card in cards if card["seat"]), "")
        existing = Student.objects.filter(seat_number=seat).first() if seat else None
        return {
            "duplicates": [{
                "message": f"رقم الجلوس {seat} مستخدم لطالب آخر." if seat else "رقم الجلوس مستخدم لطالب آخر.",
                "url": reverse("students:update", args=[existing.pk]) if existing else "",
            }]
        }
    if "student_unique_national_id" in text:
        national_id = next((card["national_id"] for card in cards if card["national_id"]), "")
        owner = Student.objects.filter(national_id=national_id).first() if national_id else None
        return {
            "duplicates": [{
                "message": "الرقم الوطني مسجّل لطالب آخر.",
                "url": reverse("students:update", args=[owner.pk]) if owner else "",
            }]
        }
    return {"duplicates": [{"message": "هذا السجل مكرر.", "url": ""}]}


def _override(request, index, card, row, can_override):
    final_amount = row["final_amount"]
    discount_amount = row["discount_amount"]
    manual = False
    reason = ""
    typed = _decimal(request.POST.get(f"child_{index}_final", ""))
    if typed is False:
        return "السعر المعدّل يجب أن يكون رقمًا."
    if typed is not None and typed != row["final_amount"] and not can_override:
        return {"forbidden": True}
    if not can_override:
        return _amounts(row, final_amount, discount_amount, manual, reason)
    if typed is not None and typed != row["final_amount"]:
        reason = request.POST.get(f"child_{index}_reason", "").strip()
        if not reason:
            return f"اكتب سبب تعديل سعر {card['given_name']}."
        if typed < 0:
            return "السعر المعدّل لا يكون أقل من صفر."
        manual = True
        final_amount = typed
        discount_amount = row["base_amount"] - typed
        if discount_amount < 0:
            discount_amount = Decimal("0.000")
    return _amounts(row, final_amount, discount_amount, manual, reason)


def _amounts(row, final_amount, discount_amount, manual, reason):
    return {
        "base_amount": row["base_amount"],
        "discount_amount": discount_amount,
        "final_amount": final_amount,
        "rule_id": row["rule_id"],
        "manual": manual,
        "reason": reason,
    }


def _card(request, index):
    prefix = f"child_{index}_"
    given = request.POST.get(prefix + "given_name", "").strip()
    gender = request.POST.get(prefix + "gender", "").strip()
    national_id = request.POST.get(prefix + "national_id", "").strip()
    status = request.POST.get(prefix + "status", "").strip()
    class_id = request.POST.get(prefix + "class", "").strip()
    birth = _date(request.POST.get(prefix + "birth_date", ""))
    seat = request.POST.get(prefix + "seat", "").strip()
    health = request.POST.get(prefix + "health") == "1"
    details = request.POST.get(prefix + "health_details", "").strip()
    if not given:
        return None, "اكتب اسم كل طالب."
    if birth is False or birth is None:
        return None, f"تاريخ ميلاد {given} غير صحيح."
    if gender not in Student.Gender.values:
        return None, f"اختر جنس {given}."
    if status not in Student.Status.values:
        return None, f"اختر حالة {given}."
    school_class = SchoolClass.objects.filter(pk=class_id, is_active=True).first() if class_id.isdigit() else None
    if school_class is None:
        return None, f"اختر صف {given}."
    if health and not details:
        return None, f"اكتب تفاصيل الملاحظة الصحية لـ {given}."
    return {
        "given_name": given,
        "gender": gender,
        "national_id": national_id,
        "status": status,
        "school_class": school_class,
        "birth_date": birth,
        "seat": seat,
        "health": health,
        "details": details,
        "settled": False,
        "remaining": Decimal("0"),
        "due": None,
    }, None


def _duplicates(cards, shared):
    found = []
    seen_names = set()
    seen_seats = set()
    seen_ids = set()
    for card in cards:
        key = identity_key(
            card["given_name"],
            shared["father_name"],
            shared["grandfather_name"],
            shared["family_name"],
            shared["mother_name"],
        )
        if key in seen_names:
            found.append({"message": f"الاسم {card['given_name']} مكرر داخل النموذج ولو اختلفت الكتابة.", "url": ""})
        seen_names.add(key)
        if card["seat"]:
            if card["seat"] in seen_seats:
                found.append({"message": f"رقم الجلوس {card['seat']} مكرر داخل النموذج.", "url": ""})
            seen_seats.add(card["seat"])
        if card["national_id"]:
            if card["national_id"] in seen_ids:
                found.append({"message": f"الرقم الوطني لـ {card['given_name']} مكرر داخل النموذج.", "url": ""})
            seen_ids.add(card["national_id"])
        existing = Student.objects.filter(name_key=key).first()
        if existing is not None:
            found.append({
                "message": f"{existing.full_name} مسجّل مسبقًا مع نفس اسم الأم، حتى لو اختلف التشكيل أو المسافات.",
                "url": reverse("students:update", args=[existing.pk]),
            })
        if card["seat"]:
            seated = Student.objects.filter(seat_number=card["seat"]).first()
            if seated is not None:
                found.append({
                    "message": f"رقم الجلوس {card['seat']} مستخدم للطالب {seated.full_name}.",
                    "url": reverse("students:update", args=[seated.pk]),
                })
        if card["national_id"] and Student.objects.filter(national_id=card["national_id"]).exists():
            owner = Student.objects.filter(national_id=card["national_id"]).first()
            found.append({
                "message": f"الرقم الوطني لـ {card['given_name']} مسجّل للطالب {owner.full_name}.",
                "url": reverse("students:update", args=[owner.pk]),
            })
    return found


def _phone_warnings(cards, shared):
    """تنبيه فقط: نفس هاتف الأب مع نفس اسم الابن لا يمنع الحفظ."""
    warnings = []
    phone = (shared["father_phone"] or "").strip()
    seen = set()
    for card in cards:
        given = normalize_arabic(card["given_name"])
        if not phone or not given:
            continue
        if given in seen:
            warnings.append({
                "message": f"تنبيه: {card['given_name']} مكرر مع نفس هاتف الأب داخل النموذج. الحفظ غير ممنوع.",
                "url": "",
            })
        seen.add(given)
        match = _same_phone_and_given(phone, given)
        if match is not None:
            warnings.append({
                "message": f"تنبيه: يوجد طالب ({match.full_name}) بنفس اسم الابن ورقم هاتف الأب. الحفظ غير ممنوع.",
                "url": reverse("students:update", args=[match.pk]),
            })
    return warnings


def _same_phone_and_given(phone, given_key):
    for student in Student.objects.filter(father_phone=phone):
        if normalize_arabic(student.given_name) == given_key:
            return student
    return None


def _student(card, shared, family, year, nationality, second_phone, final_amount):
    student = Student(
        given_name=card["given_name"],
        father_name=shared["father_name"],
        grandfather_name=shared["grandfather_name"],
        family_name=shared["family_name"],
        mother_name=shared["mother_name"],
        father_phone=shared["father_phone"],
        mother_phone=shared["mother_phone"],
        second_phone=second_phone,
        grade=card["school_class"].legacy_code or "",
        school_class=card["school_class"],
        family=family,
        registration_year=year.start_year,
        nationality=nationality,
        national_id=card["national_id"],
        address=shared["address"],
        gender=card["gender"],
        birth_date=card["birth_date"],
        seat_number=card["seat"],
        status=card["status"],
        has_health_note=card["health"],
        health_details=card["details"] if card["health"] else "",
        is_settled=False,
        fee_due_date=None,
        annual_fee=final_amount,
        amount_paid=Decimal("0"),
        remaining_is_manual=False,
        remaining_amount=Decimal("0"),
    )
    if not card["school_class"].legacy_code:
        student.grade = f"c{card['school_class'].pk}"
    return student
