#!/usr/bin/env python3
"""
Shopify/DTC profit calculator.

Platform cost is payment processing (Shopify Payments by default:
2.9% + $0.30). There is no percent-of-sale marketplace commission
and no FBA/referral-fee schedule.

Version: 1.0.1
"""

import csv
import json
import math
import sys
from dataclasses import dataclass
from enum import Enum
from typing import List, Optional


class ProfitStatus(Enum):
    HEALTHY = "healthy"      # >20% net margin
    WARNING = "warning"      # 5-20% net margin
    DANGER = "danger"        # <5% net margin
    LOSS = "loss"            # Negative margin


# Shopify Payments online card rate used as the default (Basic plan, US).
# Override with payment_rate and payment_fixed_fee for other plans.
SHOPIFY_PAYMENTS_RATE = 0.029
SHOPIFY_PAYMENTS_FIXED = 0.30

# Share of product cost treated as lost when a unit is returned
# (restock damage or discount). Processing fee is charged separately.
RETURN_PRODUCT_LOSS_RATIO = 0.5

PROFIT_THRESHOLDS = {
    "healthy": 0.20,
    "warning": 0.05,
}

# Fields that used to select Amazon referral or FBA fees. Reject them
# instead of ignoring them, so a Shopify run cannot apply those fees.
AMAZON_FIELDS = {
    "referral_fee_rate": "referral_fee_rate is an Amazon referral fee and is not a Shopify input.",
    "referral_fee": "referral_fee is an Amazon referral fee and is not a Shopify input.",
    "fba_fulfillment_fee": "fba_fulfillment_fee is an Amazon FBA fee. Use fulfillment_fee for 3PL.",
    "fba_storage_fee": "fba_storage_fee is an Amazon FBA fee and is not a Shopify input.",
    "fba_fee": "fba_fee is an Amazon FBA fee. Use fulfillment_fee for 3PL.",
    "storage_fee": "storage_fee is an Amazon FBA storage fee and is not a Shopify input.",
    "category": "category selects an Amazon referral rate and is not a Shopify input.",
}

AMAZON_CSV_COLUMNS = set(AMAZON_FIELDS)

# Same order as the usage example in SKILL.md.
DOCUMENTED_EXAMPLE = {
    "selling_price": 49.99,
    "ad_spend_ratio": 0.20,
    "product_cost": 12,
}


@dataclass
class ProductInput:
    """One Shopify/DTC order or unit."""
    sku: str = "SKU001"
    name: str = "Product"

    selling_price: float = 0.0
    product_cost: float = 0.0
    shipping_cost: float = 0.0          # Inbound freight to the 3PL
    fulfillment_fee: float = 0.0        # 3PL pick, pack, and ship
    customer_shipping: float = 0.0      # Shipping the store pays

    ad_spend_ratio: float = 0.0
    return_rate: float = 0.0
    return_processing_fee: float = 0.0
    other_fees: float = 0.0

    payment_rate: float = SHOPIFY_PAYMENTS_RATE
    payment_fixed_fee: float = SHOPIFY_PAYMENTS_FIXED
    customer_ltv: Optional[float] = None

    fixed_costs: float = 0.0


@dataclass
class CostBreakdown:
    """Dollar costs for one unit. Money fields are rounded to cents."""
    selling_price: float
    product_cost: float
    shipping_cost: float
    fulfillment_fee: float
    customer_shipping: float
    payment_processing: float
    ad_cost: float
    return_cost: float
    other_fees: float

    total_cost: float = 0.0
    gross_profit: float = 0.0
    net_profit: float = 0.0
    gross_margin: float = 0.0
    net_margin: float = 0.0
    max_affordable_cac: float = 0.0

    def __post_init__(self):
        self.total_cost = _cents(
            self.product_cost
            + self.shipping_cost
            + self.fulfillment_fee
            + self.customer_shipping
            + self.payment_processing
            + self.ad_cost
            + self.return_cost
            + self.other_fees
        )
        # Product and fulfillment only. Payment processing and ads sit below gross profit.
        self.gross_profit = _cents(
            self.selling_price
            - self.product_cost
            - self.shipping_cost
            - self.fulfillment_fee
            - self.customer_shipping
        )
        self.net_profit = _cents(self.selling_price - self.total_cost)
        self.gross_margin = self.gross_profit / self.selling_price if self.selling_price else 0.0
        self.net_margin = self.net_profit / self.selling_price if self.selling_price else 0.0
        # Contribution before advertising: the acquisition spend at which this order breaks even.
        self.max_affordable_cac = _cents(self.net_profit + self.ad_cost)


@dataclass
class BreakEvenAnalysis:
    min_price: Optional[float]
    break_even_units: int
    safety_margin: Optional[float]
    current_margin_above_min: Optional[float]


@dataclass
class PricingSuggestion:
    target_margin: float
    suggested_price: float
    profit_per_unit: float


@dataclass
class AnalysisResult:
    product: ProductInput
    cost_breakdown: CostBreakdown
    break_even: BreakEvenAnalysis
    pricing_suggestions: List[PricingSuggestion]
    status: ProfitStatus
    summary: str


def _cents(amount: float) -> float:
    return round(amount, 2)


def _uses_shopify_payments_default(product: ProductInput) -> bool:
    return (
        math.isclose(product.payment_rate, SHOPIFY_PAYMENTS_RATE, abs_tol=1e-9)
        and math.isclose(product.payment_fixed_fee, SHOPIFY_PAYMENTS_FIXED, abs_tol=1e-9)
    )


def format_percent(rate: float) -> str:
    text = f"{rate * 100:.2f}".rstrip("0").rstrip(".")
    return f"{text}%"


def return_cost_amount(product: ProductInput) -> float:
    return product.return_rate * (
        product.return_processing_fee + product.product_cost * RETURN_PRODUCT_LOSS_RATIO
    )


def price_independent_cost(product: ProductInput) -> float:
    """Costs that do not grow with selling price, including the fixed payment fee."""
    return (
        product.product_cost
        + product.shipping_cost
        + product.fulfillment_fee
        + product.customer_shipping
        + product.payment_fixed_fee
        + return_cost_amount(product)
        + product.other_fees
    )


def percent_of_price_rates(product: ProductInput) -> float:
    """Variable rates deducted from selling price: card rate plus ad spend."""
    return product.payment_rate + product.ad_spend_ratio


def product_from_mapping(data: dict) -> ProductInput:
    """Build a product, refusing Amazon fee fields."""
    if not isinstance(data, dict):
        raise ValueError("Each product must be a JSON object.")
    blocked = [key for key in AMAZON_FIELDS if key in data]
    if blocked:
        details = " ".join(AMAZON_FIELDS[key] for key in blocked)
        raise ValueError(
            details + " Shopify platform cost is payment processing (payment_rate and payment_fixed_fee)."
        )
    for key in ("ad_spend_ratio", "payment_rate", "return_rate"):
        if key in data and data[key] is not None and float(data[key]) < 0:
            raise ValueError(f"{key} cannot be negative.")
    return ProductInput(**data)


def calculate_costs(product: ProductInput) -> CostBreakdown:
    """Cost breakdown using Shopify payment processing, not a referral fee."""
    payment_processing = _cents(
        product.selling_price * product.payment_rate + product.payment_fixed_fee
    )
    ad_cost = _cents(product.selling_price * product.ad_spend_ratio)
    return_cost = _cents(return_cost_amount(product))
    return CostBreakdown(
        selling_price=product.selling_price,
        product_cost=product.product_cost,
        shipping_cost=product.shipping_cost,
        fulfillment_fee=product.fulfillment_fee,
        customer_shipping=product.customer_shipping,
        payment_processing=payment_processing,
        ad_cost=ad_cost,
        return_cost=return_cost,
        other_fees=product.other_fees,
    )


def calculate_break_even(product: ProductInput, costs: CostBreakdown) -> BreakEvenAnalysis:
    """Price at which net profit is zero, after payment processing and ad spend."""
    denominator = 1 - percent_of_price_rates(product)
    if denominator <= 0:
        min_price = None
        safety_margin = None
        above_min = None
    else:
        min_price = _cents(price_independent_cost(product) / denominator)
        if product.selling_price > 0 and min_price > 0:
            safety_margin = (product.selling_price - min_price) / product.selling_price
            above_min = (product.selling_price - min_price) / min_price
        else:
            safety_margin = None
            above_min = None

    if product.fixed_costs > 0 and costs.net_profit > 0:
        break_even_units = math.ceil(product.fixed_costs / costs.net_profit)
    else:
        break_even_units = 0

    return BreakEvenAnalysis(
        min_price=min_price,
        break_even_units=break_even_units,
        safety_margin=None if safety_margin is None else round(safety_margin, 4),
        current_margin_above_min=None if above_min is None else round(above_min, 4),
    )


def calculate_pricing_suggestions(
    product: ProductInput, target_margins: Optional[List[float]] = None
) -> List[PricingSuggestion]:
    """Prices that hit target net margins after payment processing and ads."""
    if target_margins is None:
        target_margins = [0.15, 0.20, 0.25, 0.30]

    independent = price_independent_cost(product)
    suggestions = []
    for target_margin in target_margins:
        denominator = 1 - target_margin - percent_of_price_rates(product)
        if denominator <= 0:
            continue
        suggested_price = _cents(independent / denominator)
        suggestions.append(PricingSuggestion(
            target_margin=target_margin,
            suggested_price=suggested_price,
            profit_per_unit=_cents(suggested_price * target_margin),
        ))
    return suggestions


def evaluate_profit_status(net_margin: float) -> ProfitStatus:
    if net_margin < 0:
        return ProfitStatus.LOSS
    if net_margin < PROFIT_THRESHOLDS["warning"]:
        return ProfitStatus.DANGER
    if net_margin < PROFIT_THRESHOLDS["healthy"]:
        return ProfitStatus.WARNING
    return ProfitStatus.HEALTHY


def analyze_product(
    product: ProductInput, target_margins: Optional[List[float]] = None
) -> AnalysisResult:
    costs = calculate_costs(product)
    status = evaluate_profit_status(costs.net_margin)
    status_text = {
        ProfitStatus.HEALTHY: "Healthy",
        ProfitStatus.WARNING: "Warning",
        ProfitStatus.DANGER: "Danger",
        ProfitStatus.LOSS: "Loss",
    }
    summary = (
        f"{status_text[status]} | Net Margin {costs.net_margin * 100:.1f}% | "
        f"Profit/Unit ${costs.net_profit:.2f}"
    )
    return AnalysisResult(
        product=product,
        cost_breakdown=costs,
        break_even=calculate_break_even(product, costs),
        pricing_suggestions=calculate_pricing_suggestions(product, target_margins),
        status=status,
        summary=summary,
    )


def analyze_batch(
    products: List[ProductInput], target_margins: Optional[List[float]] = None
) -> List[AnalysisResult]:
    return [analyze_product(product, target_margins) for product in products]


def _money_line(label: str, amount: float, selling_price: float, deduct: bool) -> str:
    pct = (amount / selling_price * 100) if selling_price else 0.0
    if deduct or amount < 0:
        amount_txt = f"-${abs(amount):.2f}"
    else:
        amount_txt = f"${amount:.2f}"
    return f"{label:<22}{amount_txt:>10}{pct:7.1f}%"


def _shown(amount: float) -> bool:
    return abs(amount) >= 0.005


def format_cost_breakdown(costs: CostBreakdown) -> str:
    """Cost lines for the report. Zero optional costs are omitted; payment processing is always shown."""
    rows = [
        ("Product Cost", costs.product_cost, True, True),
        ("Inbound Shipping", costs.shipping_cost, True, False),
        ("3PL Fulfillment", costs.fulfillment_fee, True, False),
        ("Payment Processing", costs.payment_processing, True, True),
        ("Advertising", costs.ad_cost, True, True),
        ("Returns", costs.return_cost, True, False),
        ("Customer Shipping", costs.customer_shipping, True, False),
        ("Other Fees", costs.other_fees, True, False),
    ]
    lines = [
        _money_line("Selling Price", costs.selling_price, costs.selling_price, deduct=False),
        "─" * 40,
    ]
    for label, amount, deduct, always in rows:
        if always or _shown(amount):
            lines.append(_money_line(label, amount, costs.selling_price, deduct))
    lines.extend([
        "─" * 40,
        _money_line("Total Cost", costs.total_cost, costs.selling_price, deduct=False),
        _money_line("Gross Profit", costs.gross_profit, costs.selling_price, deduct=False),
        _money_line("Net Profit", costs.net_profit, costs.selling_price, deduct=False),
        "",
        f"💡 Max Affordable CAC: ${costs.max_affordable_cac:.2f}",
    ])
    return "\n".join(lines)


def format_fee_note(product: ProductInput, costs: CostBreakdown) -> str:
    rate = format_percent(product.payment_rate)
    if _uses_shopify_payments_default(product):
        basis = f"Shopify Payments {rate} + ${product.payment_fixed_fee:.2f}"
    else:
        basis = f"payment processing {rate} + ${product.payment_fixed_fee:.2f}"
    return (
        "No percent-of-sale marketplace commission is applied. "
        f"Platform cost is payment processing only: {basis} = ${costs.payment_processing:.2f}."
    )


def format_ltv(product: ProductInput, costs: CostBreakdown) -> str:
    if product.customer_ltv is None:
        return ""
    if costs.ad_cost <= 0:
        return (
            f"LTV/CAC: n/a (customer LTV ${product.customer_ltv:.2f}, "
            "no advertising spend on this order)"
        )
    ratio = product.customer_ltv / costs.ad_cost
    return (
        f"LTV/CAC: {ratio:.2f} "
        f"(customer LTV ${product.customer_ltv:.2f} / CAC ${costs.ad_cost:.2f})"
    )


def format_break_even(be: BreakEvenAnalysis, current_price: float) -> str:
    if be.min_price is None:
        lines = [
            "Break-even Price: n/a",
            "├── Payment rate plus ad spend ratio is at least 100%",
        ]
    else:
        lines = [
            f"Break-even Price: ${be.min_price:.2f}",
            "├── Below this price = Loss",
            "",
            f"Current Price: ${current_price:.2f}",
        ]
        if be.current_margin_above_min is not None:
            lines.append(f"├── {be.current_margin_above_min * 100:.1f}% above break-even")
        lines.append("")
        if be.safety_margin is not None:
            lines.append(f"Safety Margin: {be.safety_margin * 100:.1f}%")
            lines.append("├── Room for price reduction")
    if be.break_even_units > 0:
        lines.extend([
            "",
            f"Break-even Units: {be.break_even_units}",
            "├── Units needed to cover fixed costs",
        ])
    return "\n".join(lines)


def format_pricing_suggestions(
    suggestions: List[PricingSuggestion], current_price: float, current_margin: float
) -> str:
    lines = [
        "| Target Margin | Recommended Price | Profit/Unit |",
        "|---------------|-------------------|-------------|",
    ]
    if not suggestions:
        lines.append("| n/a | n/a | n/a |")
    for suggestion in suggestions:
        lines.append(
            f"| {suggestion.target_margin * 100:.0f}% | "
            f"${suggestion.suggested_price:.2f} | ${suggestion.profit_per_unit:.2f} |"
        )
    lines.append(f"\nCurrent Price ${current_price:.2f} → Net Margin {current_margin * 100:.1f}%")
    return "\n".join(lines)


def format_full_report(result: AnalysisResult) -> str:
    status_icons = {
        ProfitStatus.HEALTHY: "✅",
        ProfitStatus.WARNING: "⚠️",
        ProfitStatus.DANGER: "🔴",
        ProfitStatus.LOSS: "💀",
    }
    costs = result.cost_breakdown
    ltv = format_ltv(result.product, costs)
    ltv_block = f"\n{ltv}\n" if ltv else ""
    return f"""
💰 **Shopify/DTC Profit Analysis Report**

**Product**: {result.product.name} ({result.product.sku})
**Status**: {status_icons[result.status]} {result.summary}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

📊 **Cost Breakdown**

```
{format_cost_breakdown(costs)}
```

{format_fee_note(result.product, costs)}
{ltv_block}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

📈 **Break-Even Analysis**

{format_break_even(result.break_even, result.product.selling_price)}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

💡 **Pricing Recommendations**

{format_pricing_suggestions(result.pricing_suggestions, result.product.selling_price, costs.net_margin)}
"""


def format_batch_summary(results: List[AnalysisResult]) -> str:
    status_icons = {
        ProfitStatus.HEALTHY: "✅",
        ProfitStatus.WARNING: "⚠️",
        ProfitStatus.DANGER: "🔴",
        ProfitStatus.LOSS: "💀",
    }
    lines = [
        "📊 **Shopify/DTC Batch Analysis Summary**",
        "",
        "| SKU | Price | Total Cost | Net Profit | Margin | Status |",
        "|-----|-------|------------|------------|--------|--------|",
    ]
    total_profit = 0.0
    for result in results:
        costs = result.cost_breakdown
        icon = status_icons[result.status]
        lines.append(
            f"| {result.product.sku} | ${costs.selling_price:.2f} | "
            f"${costs.total_cost:.2f} | ${costs.net_profit:.2f} | "
            f"{costs.net_margin * 100:.1f}% | {icon} |"
        )
        total_profit += costs.net_profit
    average = total_profit / len(results) if results else 0.0
    lines.extend([
        "",
        f"**Total**: {len(results)} SKUs | Avg Profit/Unit ${average:.2f}",
    ])
    counts = {status: sum(1 for result in results if result.status == status) for status in ProfitStatus}
    lines.append(
        "**Status Distribution**: "
        f"✅ {counts[ProfitStatus.HEALTHY]} | "
        f"⚠️ {counts[ProfitStatus.WARNING]} | "
        f"🔴 {counts[ProfitStatus.DANGER]} | "
        f"💀 {counts[ProfitStatus.LOSS]}"
    )
    return "\n".join(lines)


def parse_csv(csv_content: str) -> List[ProductInput]:
    """Parse Shopify cost columns. Amazon referral and FBA columns are rejected."""
    reader = csv.DictReader(csv_content.strip().split("\n"))
    blocked = AMAZON_CSV_COLUMNS.intersection(reader.fieldnames or [])
    if blocked:
        names = ", ".join(sorted(blocked))
        raise ValueError(
            f"CSV column(s) {names} belong to the Amazon fee model and are not Shopify inputs. "
            "Use fulfillment_fee for 3PL and payment_rate / payment_fixed_fee for payment processing."
        )

    def num(row: dict, key: str, default: float) -> float:
        raw = row.get(key)
        if raw is None or str(raw).strip() == "":
            return default
        return float(raw)

    products = []
    for row in reader:
        ltv_raw = row.get("customer_ltv")
        customer_ltv = float(ltv_raw) if ltv_raw not in (None, "") else None
        products.append(ProductInput(
            sku=row.get("sku") or "SKU",
            name=row.get("name") or "Product",
            selling_price=num(row, "selling_price", 0.0),
            product_cost=num(row, "product_cost", 0.0),
            shipping_cost=num(row, "shipping_cost", 0.0),
            fulfillment_fee=num(row, "fulfillment_fee", 0.0),
            customer_shipping=num(row, "customer_shipping", 0.0),
            ad_spend_ratio=num(row, "ad_spend_ratio", num(row, "ad_ratio", 0.0)),
            return_rate=num(row, "return_rate", 0.0),
            return_processing_fee=num(row, "return_processing_fee", num(row, "return_fee", 0.0)),
            other_fees=num(row, "other_fees", 0.0),
            payment_rate=num(row, "payment_rate", SHOPIFY_PAYMENTS_RATE),
            payment_fixed_fee=num(row, "payment_fixed_fee", SHOPIFY_PAYMENTS_FIXED),
            customer_ltv=customer_ltv,
            fixed_costs=num(row, "fixed_costs", 0.0),
        ))
    return products


def main():
    """CLI entry. With no arguments, runs the example documented in SKILL.md."""
    if len(sys.argv) > 1:
        try:
            payload = json.loads(sys.argv[1])
        except json.JSONDecodeError as exc:
            print(f"Error: invalid JSON ({exc})")
            sys.exit(1)
    else:
        payload = DOCUMENTED_EXAMPLE

    try:
        if isinstance(payload, list):
            results = analyze_batch([product_from_mapping(item) for item in payload])
            print(format_batch_summary(results))
            return
        result = analyze_product(product_from_mapping(payload))
    except (TypeError, ValueError) as exc:
        print(f"Error: {exc}")
        sys.exit(1)

    print(format_full_report(result))


if __name__ == "__main__":
    main()
