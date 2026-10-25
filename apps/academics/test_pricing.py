"""اختبارات الحساب. الأرقام هنا بيانات تجربة، وليست أسعار المدرسة."""

from decimal import Decimal

from django.test import SimpleTestCase

from apps.academics.pricing import calculateSiblingPricing

NURSERY = 11
GRADE_1 = 12
GRADE_2 = 13
GRADE_5 = 14

SAMPLE_FEES = {
    NURSERY: Decimal("1200.000"),
    GRADE_1: Decimal("800.000"),
    GRADE_2: Decimal("900.000"),
    GRADE_5: Decimal("1100.000"),
}

LOWEST = {
    "id": 1,
    "min_siblings": 2,
    "rule_type": "lowest_class_price",
    "value": None,
    "is_active": True,
    "priority": 0,
}


def _child(key, class_id, **extra):
    row = {"key": key, "class_id": class_id}
    row.update(extra)
    return row


class SiblingPricingTests(SimpleTestCase):
    def test_four_siblings_pay_the_lowest_class_price(self):
        rows = calculateSiblingPricing(
            [
                _child("nursery", NURSERY),
                _child("grade1", GRADE_1),
                _child("grade2", GRADE_2),
                _child("grade5", GRADE_5),
            ],
            SAMPLE_FEES,
            [LOWEST],
        )
        self.assertEqual(
            [row["final_amount"] for row in rows],
            [Decimal("800.000")] * 4,
        )
        self.assertEqual(
            [row["discount_amount"] for row in rows],
            [
                Decimal("400.000"),
                Decimal("0.000"),
                Decimal("100.000"),
                Decimal("300.000"),
            ],
        )
        self.assertEqual([row["base_amount"] for row in rows], [
            Decimal("1200.000"),
            Decimal("800.000"),
            Decimal("900.000"),
            Decimal("1100.000"),
        ])
        self.assertTrue(all(row["rule_id"] == 1 for row in rows))
        self.assertEqual(sum(row["base_amount"] for row in rows), Decimal("4000.000"))
        self.assertEqual(sum(row["final_amount"] for row in rows), Decimal("3200.000"))
        self.assertEqual(sum(row["discount_amount"] for row in rows), Decimal("800.000"))

    def test_two_siblings_use_the_same_lowest_rule(self):
        rows = calculateSiblingPricing(
            [_child("a", NURSERY), _child("b", GRADE_2)],
            SAMPLE_FEES,
            [LOWEST],
        )
        self.assertEqual(rows[0]["final_amount"], Decimal("900.000"))
        self.assertEqual(rows[1]["final_amount"], Decimal("900.000"))
        self.assertEqual(rows[0]["discount_amount"], Decimal("300.000"))
        self.assertEqual(rows[0]["rule_id"], 1)

    def test_one_child_pays_the_class_price(self):
        rows = calculateSiblingPricing(
            [_child("only", GRADE_5)],
            SAMPLE_FEES,
            [LOWEST],
        )
        self.assertEqual(rows[0]["final_amount"], rows[0]["base_amount"])
        self.assertEqual(rows[0]["final_amount"], Decimal("1100.000"))
        self.assertEqual(rows[0]["discount_amount"], Decimal("0.000"))
        self.assertIsNone(rows[0]["rule_id"])

    def test_percentage_rule_discounts_each_child(self):
        rule = {
            "id": 2,
            "min_siblings": 2,
            "rule_type": "percentage",
            "value": Decimal("10"),
            "is_active": True,
            "priority": 0,
        }
        rows = calculateSiblingPricing(
            [_child("a", GRADE_1), _child("b", GRADE_2)],
            SAMPLE_FEES,
            [rule],
        )
        self.assertEqual(rows[0]["discount_amount"], Decimal("80.000"))
        self.assertEqual(rows[0]["final_amount"], Decimal("720.000"))
        self.assertEqual(rows[1]["discount_amount"], Decimal("90.000"))
        self.assertEqual(rows[1]["final_amount"], Decimal("810.000"))
        self.assertEqual(rows[0]["rule_id"], 2)

    def test_fixed_amount_never_goes_below_zero(self):
        rule = {
            "id": 3,
            "min_siblings": 2,
            "rule_type": "fixed_amount",
            "value": Decimal("50"),
            "is_active": True,
            "priority": 0,
        }
        fees = {GRADE_1: Decimal("800.000"), 99: Decimal("30.000")}
        rows = calculateSiblingPricing(
            [_child("a", GRADE_1), _child("b", 99)],
            fees,
            [rule],
        )
        self.assertEqual(rows[0]["final_amount"], Decimal("750.000"))
        self.assertEqual(rows[0]["discount_amount"], Decimal("50.000"))
        self.assertEqual(rows[1]["final_amount"], Decimal("0.000"))
        self.assertEqual(rows[1]["discount_amount"], Decimal("30.000"))

    def test_changed_prices_change_the_result(self):
        cheaper = dict(SAMPLE_FEES)
        cheaper[GRADE_1] = Decimal("700.000")
        rows = calculateSiblingPricing(
            [
                _child("nursery", NURSERY),
                _child("grade1", GRADE_1),
                _child("grade2", GRADE_2),
                _child("grade5", GRADE_5),
            ],
            cheaper,
            [LOWEST],
        )
        self.assertTrue(all(row["final_amount"] == Decimal("700.000") for row in rows))

    def test_manual_override_is_kept(self):
        rows = calculateSiblingPricing(
            [
                _child(
                    "nursery",
                    NURSERY,
                    is_manual_override=True,
                    base_amount=Decimal("1200.000"),
                    discount_amount=Decimal("250.000"),
                    final_amount=Decimal("950.000"),
                    rule_id=9,
                ),
                _child("grade1", GRADE_1),
                _child("grade2", GRADE_2),
                _child("grade5", GRADE_5),
            ],
            SAMPLE_FEES,
            [LOWEST],
        )
        self.assertTrue(rows[0]["preserved_manual"])
        self.assertEqual(rows[0]["final_amount"], Decimal("950.000"))
        self.assertEqual(rows[0]["rule_id"], 9)
        self.assertEqual(rows[0]["suggested"]["final_amount"], Decimal("800.000"))
        self.assertFalse(rows[1]["preserved_manual"])
        self.assertEqual(rows[1]["final_amount"], Decimal("800.000"))

    def test_higher_sibling_threshold_wins(self):
        broader = dict(LOWEST)
        tighter = {
            "id": 5,
            "min_siblings": 4,
            "rule_type": "fixed_amount",
            "value": Decimal("10"),
            "is_active": True,
            "priority": 1,
        }
        rows = calculateSiblingPricing(
            [
                _child("a", GRADE_1),
                _child("b", GRADE_1),
                _child("c", GRADE_1),
                _child("d", GRADE_1),
            ],
            SAMPLE_FEES,
            [broader, tighter],
        )
        self.assertTrue(all(row["rule_id"] == 5 for row in rows))
        self.assertEqual(rows[0]["final_amount"], Decimal("790.000"))
