"""مصدر الرصيد الوحيد للعائلة والطالب، لكل السنوات.

المتبقي والمتأخر يشملان المتأخرات السابقة. التخليص وحده للسنة الحالية.
"""

from decimal import Decimal

from apps.academics.models import SchoolSetting
from apps.academics.profile import school_today

from . import fees
from .models import Installment, Payment

MONEY = Decimal("0.001")
ZERO = Decimal("0.000")
CHEQUE_SETTING = "count_cheques_only_when_cleared"
BACKDATE_SETTING = "payment_backdate_days"
RECEIPT_FORMAT_SETTING = "receipt_number_format"
SETTING_DEFAULTS = {
    CHEQUE_SETTING: "0",
    BACKDATE_SETTING: "7",
    RECEIPT_FORMAT_SETTING: "SS-{year}-{seq:06d}",
}


def _money(value):
    return Decimal(value).quantize(MONEY)


def setting_value(key):
    row = SchoolSetting.objects.filter(key=key).first()
    if row is None or row.value == "":
        return SETTING_DEFAULTS[key]
    return row.value


def cheques_count_only_when_cleared():
    return setting_value(CHEQUE_SETTING) != "0"


def backdate_limit_days():
    raw = setting_value(BACKDATE_SETTING)
    if str(raw).isdigit():
        return int(raw)
    return int(SETTING_DEFAULTS[BACKDATE_SETTING])


def receipt_number_format():
    return setting_value(RECEIPT_FORMAT_SETTING)


def payment_counts(payment):
    """هل تدخل الدفعة في الرصيد الآن."""
    if payment.status != Payment.Status.VALID:
        return False
    if payment.method != Payment.Method.CHEQUE:
        return True
    if payment.cheque_status == Payment.ChequeStatus.BOUNCED:
        return False
    if payment.cheque_status == Payment.ChequeStatus.CLEARED:
        return True
    if payment.cheque_status == Payment.ChequeStatus.RECEIVED:
        return True
    return False


class YearSlice:
    def __init__(self, year, charged, paid, remaining, overdue_amount):
        self.year = year
        self.year_id = None if year is None else year.pk
        self.charged = charged
        self.paid = paid
        self.remaining = remaining
        self.overdue_amount = overdue_amount


class Balance:
    def __init__(
        self,
        charged,
        paid,
        remaining,
        overdue_amount,
        next_installment,
        credit,
        pending_cheques,
        by_year,
        current_remaining,
        oldest_open=None,
        prior_remaining=ZERO,
    ):
        self.charged = charged
        self.paid = paid
        self.remaining = remaining
        self.overdue_amount = overdue_amount
        self.next_installment = next_installment
        self.credit = credit
        self.pending_cheques = pending_cheques
        self.by_year = by_year
        self.current_remaining = current_remaining
        self.oldest_open = oldest_open
        self.prior_remaining = prior_remaining

    def for_year(self, year_id):
        for row in self.by_year:
            if row.year_id == year_id:
                return row
        return YearSlice(None, ZERO, ZERO, ZERO, ZERO)


def _empty(today):
    return Balance(ZERO, ZERO, ZERO, ZERO, None, ZERO, ZERO, [], ZERO)


def _ordered(installments):
    """ترتيب السداد: بند القيد أولًا ثم الزي والكتب ثم الأقساط الدراسية، وداخل البند الأقدم أولًا."""
    return sorted(
        installments,
        key=lambda item: (
            fees.priority_of(fees.installment_kind(item)),
            item.due_date,
            item.sequence,
            item.id,
        ),
    )


def _coverage(installments, payments, today):
    countable = [item for item in payments if payment_counts(item)]
    pending_rows = [
        item
        for item in payments
        if item.status == Payment.Status.VALID
        and item.method == Payment.Method.CHEQUE
        and item.cheque_status == Payment.ChequeStatus.RECEIVED
    ]
    pending_total = _money(sum((item.amount for item in pending_rows), ZERO))
    explicit = {}
    allocated = ZERO
    for payment in countable:
        for row in payment.allocations.all():
            explicit[row.installment_id] = explicit.get(row.installment_id, ZERO) + row.amount
            allocated += row.amount
    allocated = _money(allocated)
    counted_amount = _money(sum((item.amount for item in countable), ZERO))
    ordered = _ordered(installments)
    years = {}
    charged_year = {}
    paid_year = {}
    remain_year = {}
    overdue_year = {}
    boost = ZERO
    for item in ordered:
        year = item.invoice.academic_year
        years[year.pk] = year
        charged_year[year.pk] = charged_year.get(year.pk, ZERO) + item.amount
        if item.amount < 0:
            boost += -item.amount
    open_amount = {}
    for item in ordered:
        if item.amount > 0:
            open_amount[item.id] = _money(item.amount)
    boost = _money(boost)
    for item in ordered:
        if item.amount <= 0 or boost <= 0:
            continue
        take = open_amount[item.id] if open_amount[item.id] < boost else boost
        open_amount[item.id] = _money(open_amount[item.id] - take)
        boost = _money(boost - take)
    money_on = {item.id: ZERO for item in ordered if item.amount > 0}
    explicit_used = ZERO
    for item in ordered:
        if item.amount <= 0:
            continue
        wanted = explicit.get(item.id, ZERO)
        if wanted < 0:
            wanted = ZERO
        room = open_amount[item.id]
        take = room if wanted > room else wanted
        take = _money(take)
        open_amount[item.id] = _money(room - take)
        money_on[item.id] = take
        explicit_used = _money(explicit_used + take)
    pool = _money(counted_amount - allocated)
    if pool < 0:
        pool = ZERO
    unused_explicit = _money(allocated - explicit_used)
    if unused_explicit > 0:
        pool = _money(pool + unused_explicit)
    for item in ordered:
        if item.amount <= 0 or pool <= 0:
            continue
        room = open_amount[item.id]
        if room <= 0:
            continue
        take = room if pool > room else pool
        open_amount[item.id] = _money(room - take)
        money_on[item.id] = _money(money_on[item.id] + take)
        pool = _money(pool - take)
    credit = _money(pool + boost)
    remaining = ZERO
    overdue = ZERO
    paid = ZERO
    charged = ZERO
    nxt = None
    oldest = None
    for item in ordered:
        year_id = item.invoice.academic_year_id
        if item.amount <= 0:
            continue
        still = open_amount[item.id]
        remaining = _money(remaining + still)
        paid = _money(paid + money_on[item.id])
        remain_year[year_id] = _money(remain_year.get(year_id, ZERO) + still)
        paid_year[year_id] = _money(paid_year.get(year_id, ZERO) + money_on[item.id])
        if item.due_date < today and still > 0:
            overdue = _money(overdue + still)
            overdue_year[year_id] = _money(overdue_year.get(year_id, ZERO) + still)
        if oldest is None and still > 0:
            oldest = {
                "installment_id": item.id,
                "student_id": item.invoice.student_id,
                "student_name": item.invoice.student.full_name,
                "due_date": item.due_date,
                "amount": still,
                "year_id": year_id,
            }
        if nxt is None and still > 0 and item.due_date >= today:
            nxt = {
                "installment_id": item.id,
                "student_id": item.invoice.student_id,
                "student_name": item.invoice.student.full_name,
                "due_date": item.due_date,
                "amount": still,
                "year_id": year_id,
            }
    for year_id, year in years.items():
        charged = _money(charged + charged_year.get(year_id, ZERO))
    by_year = []
    for year_id, year in sorted(years.items(), key=lambda pair: (pair[1].start_year, pair[0])):
        by_year.append(
            YearSlice(
                year,
                _money(charged_year.get(year_id, ZERO)),
                _money(paid_year.get(year_id, ZERO)),
                _money(remain_year.get(year_id, ZERO)),
                _money(overdue_year.get(year_id, ZERO)),
            )
        )
    return {
        "charged": charged,
        "paid": paid,
        "remaining": remaining,
        "overdue": overdue,
        "next": nxt,
        "oldest": oldest,
        "credit": credit,
        "pending": pending_total,
        "pending_rows": pending_rows,
        "by_year": by_year,
        "open_amount": open_amount,
        "money_on": money_on,
        "ordered": ordered,
    }


def _balance_from(state, today, student_id=None):
    if student_id is None:
        current = _current_remaining(state["by_year"])
        return Balance(
            state["charged"],
            state["paid"],
            state["remaining"],
            state["overdue"],
            state["next"],
            state["credit"],
            state["pending"],
            state["by_year"],
            current,
            state["oldest"],
            _prior_remaining(state["by_year"]),
        )
    charged = paid = remaining = overdue = ZERO
    years = {}
    charged_year = {}
    paid_year = {}
    remain_year = {}
    overdue_year = {}
    nxt = None
    oldest = None
    for item in state["ordered"]:
        if item.invoice.student_id != student_id or item.amount <= 0:
            continue
        year = item.invoice.academic_year
        years[year.pk] = year
        still = state["open_amount"].get(item.id, ZERO)
        applied = state["money_on"].get(item.id, ZERO)
        charged_year[year.pk] = _money(charged_year.get(year.pk, ZERO) + item.amount)
        paid_year[year.pk] = _money(paid_year.get(year.pk, ZERO) + applied)
        remain_year[year.pk] = _money(remain_year.get(year.pk, ZERO) + still)
        charged = _money(charged + item.amount)
        paid = _money(paid + applied)
        remaining = _money(remaining + still)
        if item.due_date < today and still > 0:
            overdue = _money(overdue + still)
            overdue_year[year.pk] = _money(overdue_year.get(year.pk, ZERO) + still)
        if oldest is None and still > 0:
            oldest = {
                "installment_id": item.id,
                "student_id": item.invoice.student_id,
                "student_name": item.invoice.student.full_name,
                "due_date": item.due_date,
                "amount": still,
                "year_id": year.pk,
            }
        if nxt is None and still > 0 and item.due_date >= today:
            nxt = {
                "installment_id": item.id,
                "student_id": item.invoice.student_id,
                "student_name": item.invoice.student.full_name,
                "due_date": item.due_date,
                "amount": still,
                "year_id": year.pk,
            }
    # الأقساط السالبة تخص الطالب وتُنقص المطلوب الظاهر.
    for item in state["ordered"]:
        if item.invoice.student_id != student_id or item.amount >= 0:
            continue
        year = item.invoice.academic_year
        years.setdefault(year.pk, year)
        charged_year[year.pk] = _money(charged_year.get(year.pk, ZERO) + item.amount)
        charged = _money(charged + item.amount)
    by_year = [
        YearSlice(
            year,
            _money(charged_year.get(year_id, ZERO)),
            _money(paid_year.get(year_id, ZERO)),
            _money(remain_year.get(year_id, ZERO)),
            _money(overdue_year.get(year_id, ZERO)),
        )
        for year_id, year in sorted(years.items(), key=lambda pair: (pair[1].start_year, pair[0]))
    ]
    return Balance(
        charged,
        paid,
        remaining,
        overdue,
        nxt,
        state["credit"],
        state["pending"],
        by_year,
        _current_remaining(by_year),
        oldest,
        _prior_remaining(by_year),
    )


def _current_remaining(by_year):
    from .billing import current_academic_year

    year = current_academic_year()
    if year is None:
        return ZERO
    for row in by_year:
        if row.year_id == year.pk:
            return row.remaining
    return ZERO


def _prior_remaining(by_year):
    """متبقي السنوات التي بدأت قبل السنة الحالية. السنة الحالية والمستقبل تبقى خارج هذا المجموع."""
    from .billing import current_academic_year

    year = current_academic_year()
    total = ZERO
    for row in by_year:
        if row.year is None:
            continue
        if year is None or row.year.start_year < year.start_year:
            total += row.remaining
    return _money(total)


def _family_state(family, today):
    installments = list(
        Installment.objects.filter(invoice__family=family).select_related(
            "invoice__student", "invoice__academic_year", "line__fee_item__fee_type"
        )
    )
    payments = list(
        Payment.objects.filter(family=family).prefetch_related("allocations")
    )
    return _coverage(installments, payments, today)


def _posted_refunds(family):
    from .models import Refund

    total = ZERO
    if family is None:
        return total
    for amount in Refund.objects.filter(family=family, status=Refund.Status.POSTED).values_list("amount", flat=True):
        total += _money(amount)
    return _money(total)


def _apply_refunds(balance, family):
    taken = _posted_refunds(family)
    if taken != ZERO:
        balance.credit = _money(max(ZERO, balance.credit - taken))
    return balance


def family_balance(family, today=None):
    today = today or school_today()
    if family is None:
        return _empty(today)
    return _apply_refunds(_balance_from(_family_state(family, today), today), family)


def student_balance(student, today=None):
    today = today or school_today()
    if student is None:
        return _empty(today)
    if student.family_id:
        state = _family_state(student.family, today)
        return _apply_refunds(_balance_from(state, today, student_id=student.pk), student.family)
    installments = list(
        Installment.objects.filter(invoice__student=student).select_related(
            "invoice__student", "invoice__academic_year", "line__fee_item__fee_type"
        )
    )
    state = _coverage(installments, [], today)
    return _balance_from(state, today, student_id=student.pk)


def owing_ids(students, year):
    """التخليص للسنة المعطاة فقط. المتأخرات السابقة تبقى في الرصيد ولا تغيّر هذه العلامة."""
    if year is None:
        return set()
    owing = set()
    cache = {}
    today = school_today()
    for student in students:
        if student.family_id:
            state = cache.get(student.family_id)
            if state is None:
                state = _family_state(student.family, today)
                cache[student.family_id] = state
            balance = _balance_from(state, today, student_id=student.pk)
        else:
            balance = student_balance(student, today)
        if balance.for_year(year.pk).remaining > 0:
            owing.add(student.pk)
    return owing


def open_installments(family, today=None):
    """الأقساط التي ما زال عليها مبلغ، من الأقدم، ليستخدمها توزيع الدفعة."""
    today = today or school_today()
    state = _family_state(family, today)
    rows = []
    for item in state["ordered"]:
        if item.amount <= 0:
            continue
        room = state["open_amount"].get(item.id, ZERO)
        if room > 0:
            rows.append((item, room))
    return rows


def family_open_items(family, today=None):
    """رصيد الأسرة وبنودها غير المسددة بحساب حالة واحد، بترتيب السداد."""
    today = today or school_today()
    if family is None:
        return _empty(today), []
    state = _family_state(family, today)
    balance = _apply_refunds(_balance_from(state, today), family)
    rows = []
    for item in state["ordered"]:
        if item.amount <= 0:
            continue
        room = state["open_amount"].get(item.id, ZERO)
        if room <= 0:
            continue
        kind = fees.installment_kind(item)
        rows.append(
            {
                "installment_id": item.pk,
                "student_id": item.invoice.student_id,
                "student_name": item.invoice.student.full_name,
                "kind": kind,
                "label": fees.kind_label(kind),
                "amount": room,
                "due_date": item.due_date,
            }
        )
    return balance, rows


def invoice_figures(invoice, today=None):
    balance = student_balance(invoice.student, today=today)
    row = balance.for_year(invoice.academic_year_id)
    return row.charged, row.paid, row.remaining, row.overdue_amount
