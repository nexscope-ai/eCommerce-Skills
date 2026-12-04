#!/usr/bin/env python3
"""Verify the documented Shopify profit example.

At commit c5ba892, `python3 scripts/calculator.py` with the sample in
SKILL.md printed an Amazon profit report and deducted a 15% referral
fee ($7.50 on $49.99). These tests run that documented command and
lock a Shopify Payments result instead.
"""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_DIR / "scripts"
SKILL_MD = SKILL_DIR / "SKILL.md"

sys.path.insert(0, str(SCRIPTS))
import calculator  # noqa: E402


def documented_command_payload(skill_text: str) -> str:
    match = re.search(r"python3 scripts/calculator\.py '(\{[^']+\})'", skill_text)
    if not match:
        raise AssertionError("SKILL.md is missing the documented calculator command")
    return match.group(1)


def output_example_lines(skill_text: str) -> list:
    section = skill_text.split("## Output Example", 1)[1]
    section = re.split(r"\n## ", section, maxsplit=1)[0]
    fence = re.search(r"```\n(.*?)```", section, re.DOTALL)
    if not fence:
        raise AssertionError("SKILL.md output example is missing a code block")
    return [line for line in fence.group(1).splitlines() if line.strip()]


class DocumentedShopifyExampleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.skill = SKILL_MD.read_text(encoding="utf-8")
        cls.payload = documented_command_payload(cls.skill)
        cls.proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "calculator.py"), cls.payload],
            cwd=SKILL_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        cls.report = cls.proc.stdout

    def test_documented_command_succeeds(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)
        self.assertEqual(self.proc.stderr, "")

    def test_documented_example_matches_skill_text(self):
        self.assertEqual(json.loads(self.payload), calculator.DOCUMENTED_EXAMPLE)
        for line in output_example_lines(self.skill):
            self.assertIn(line, self.report)
        fee_note = (
            "No percent-of-sale marketplace commission is applied. "
            "Platform cost is payment processing only: Shopify Payments 2.9% + $0.30 = $1.75."
        )
        self.assertIn(fee_note, self.skill)
        self.assertIn(fee_note, self.report)

    def test_report_is_shopify_not_amazon(self):
        lowered = self.report.lower()
        self.assertIn("shopify/dtc profit analysis report", lowered)
        self.assertNotIn("amazon", lowered)
        self.assertNotIn("referral", lowered)
        self.assertNotIn("fba", lowered)
        # The old report labeled a 15.0% referral line. Target-margin rows use "15%".
        self.assertNotIn("15.0%", self.report)
        self.assertNotIn("$18.59", self.report)
        self.assertNotIn("$7.50", self.report)

    def test_payment_fee_replaces_fifteen_percent_referral(self):
        data = json.loads(self.payload)
        product = calculator.product_from_mapping(data)
        costs = calculator.calculate_costs(product)
        price = data["selling_price"]
        payment = round(price * calculator.SHOPIFY_PAYMENTS_RATE + calculator.SHOPIFY_PAYMENTS_FIXED, 2)
        ad = round(price * data["ad_spend_ratio"], 2)
        referral = round(price * 0.15, 2)
        amazon_net = round(price - data["product_cost"] - referral - ad, 2)

        self.assertEqual(payment, 1.75)
        self.assertEqual(referral, 7.50)
        self.assertEqual(amazon_net, 20.49)
        self.assertEqual(costs.payment_processing, payment)
        self.assertEqual(costs.ad_cost, ad)
        self.assertEqual(costs.fulfillment_fee, 0.0)
        self.assertEqual(costs.net_profit, round(price - data["product_cost"] - payment - ad, 2))
        self.assertEqual(costs.net_profit, 26.24)
        self.assertNotEqual(costs.net_profit, amazon_net)
        self.assertIn("Payment Processing", self.report)
        self.assertIn(f"-${payment:.2f}", self.report)
        self.assertNotIn(f"-${referral:.2f}", self.report)

    def test_no_args_matches_documented_command(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "calculator.py")],
            cwd=SKILL_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, self.report)

    def test_amazon_fee_fields_do_not_produce_a_report(self):
        for extra in (
            {"referral_fee_rate": 0.15},
            {"category": "kitchen"},
            {"fba_fulfillment_fee": 5.50},
            {"fba_fee": 5.50},
        ):
            payload = json.dumps({**json.loads(self.payload), **extra})
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "calculator.py"), payload],
                cwd=SKILL_DIR,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0, extra)
            self.assertNotIn("Profit Analysis Report", proc.stdout)
            self.assertNotIn("$7.50", proc.stdout)

    def test_three_pl_and_ltv_stay_on_shopify_fees(self):
        product = calculator.ProductInput(
            selling_price=49.99,
            ad_spend_ratio=0.20,
            product_cost=12,
            fulfillment_fee=4.50,
            customer_ltv=90,
        )
        result = calculator.analyze_product(product)
        report = calculator.format_full_report(result)
        self.assertEqual(result.cost_breakdown.payment_processing, 1.75)
        self.assertEqual(result.cost_breakdown.net_profit, 21.74)
        self.assertIn("3PL Fulfillment", report)
        self.assertIn("-$4.50", report)
        self.assertIn("LTV/CAC: 9.00 (customer LTV $90.00 / CAC $10.00)", report)
        self.assertNotIn("amazon", report.lower())
        self.assertNotIn("referral", report.lower())
        self.assertNotIn("fba", report.lower())

    def test_pricing_and_break_even_do_not_use_referral_rate(self):
        product = calculator.product_from_mapping(json.loads(self.payload))
        costs = calculator.calculate_costs(product)
        suggestions = {
            item.target_margin: item.suggested_price
            for item in calculator.calculate_pricing_suggestions(product)
        }
        # Amazon formula for this input recommended $24.00 at 15% and $26.67 at 20%.
        self.assertEqual(suggestions[0.15], 19.81)
        self.assertEqual(suggestions[0.20], 21.54)
        self.assertNotEqual(suggestions[0.15], 24.00)
        self.assertNotEqual(suggestions[0.20], 26.67)
        self.assertEqual(calculator.calculate_break_even(product, costs).min_price, 15.95)

    def test_custom_payment_rate_is_not_replaced_by_fifteen_percent(self):
        product = calculator.ProductInput(
            selling_price=49.99,
            product_cost=12,
            ad_spend_ratio=0.20,
            payment_rate=0.027,
            payment_fixed_fee=0.30,
        )
        costs = calculator.calculate_costs(product)
        report = calculator.format_full_report(calculator.analyze_product(product))
        self.assertEqual(costs.payment_processing, round(49.99 * 0.027 + 0.30, 2))
        self.assertEqual(costs.payment_processing, 1.65)
        self.assertIn("payment processing 2.7% + $0.30 = $1.65.", report)
        self.assertNotIn("2.9%", report)
        self.assertNotIn("15.0%", report)

    def test_csv_uses_shopify_payments_and_rejects_amazon_columns(self):
        products = calculator.parse_csv(
            "sku,name,selling_price,product_cost,ad_spend_ratio\n"
            "DTC1,Mug,49.99,12,0.20\n"
        )
        costs = calculator.calculate_costs(products[0])
        self.assertEqual(costs.payment_processing, 1.75)
        self.assertEqual(costs.net_profit, 26.24)
        with self.assertRaises(ValueError):
            calculator.parse_csv(
                "sku,selling_price,product_cost,category\nA,49.99,12,kitchen\n"
            )


if __name__ == "__main__":
    unittest.main()
