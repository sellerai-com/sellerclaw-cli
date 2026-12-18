from __future__ import annotations

import typer

from sellerclaw_cli._command_group import Cmd, body_field, build_group, flag

NAME = "amazon-finances"

SPECS = (
    Cmd(
        "summary",
        "GET",
        "/agent/amazon/stores/{store_id}/finances/summary",
        summary=(
            "What Amazon posted to the store's account over a trailing window: totals per Amazon "
            "transaction type (Shipment, Refund, ServiceFee, Adjustment…) and currency, plus the net and "
            "what Amazon still holds back (`on_hold`). Money after Amazon's fees, each sale once — not "
            "sales: for revenue and order counts use `analytics metrics`. Payouts to the seller's bank are "
            "stated apart (`paid_out`): the same money leaving, never to be added to the net. "
            "Amazon's own figures and names — nothing estimated. 'truncated' means a busy store had "
            "more transactions than one answer reads; narrow the window."
        ),
        read_only=True,
        flags=(
            flag("days", type=int, minimum=1, maximum=180, default=30, help="Trailing window in days (Amazon: up to 180)."),
        ),
    ),
    Cmd(
        "payouts",
        "GET",
        "/agent/amazon/stores/{store_id}/finances/payouts",
        summary=(
            "Amazon's settlement groups — what it gathered and paid out (or is about to) — newest "
            "first, with status, transfer date, total and the bank account's last digits."
        ),
        read_only=True,
        flags=(
            flag("days", type=int, minimum=1, maximum=180, default=90, help="Groups started in the last N days."),
            flag("limit", type=int, minimum=1, maximum=100, default=20, help="Max payouts to return."),
        ),
    ),
    Cmd(
        "order",
        "GET",
        "/agent/amazon/stores/{store_id}/finances/orders/{order_id}",
        summary=(
            "What one Amazon order brought in and what Amazon took: charges (Principal, Tax, "
            "ShippingCharge…), fees (Commission, FBA fees… negative = taken), tax Amazon kept as the "
            "marketplace facilitator, seller-funded promotions and refunds, summed per type, plus the "
            "net. order_id is SellerClaw's order id from `orders list`, or the Amazon order number "
            "(123-1234567-1234567)."
        ),
        read_only=True,
    ),
    Cmd(
        "estimate-fees",
        "POST",
        "/agent/amazon/stores/{store_id}/finances/fee-estimates",
        summary=(
            "What Amazon would take from a sale, by its own estimate, for up to 20 ASINs at the price given: "
            "the referral fee, Amazon's fulfilment fee (FBA) and the total. Use it for every profit or return "
            "figure instead of a percentage worked out by hand, also for products the store does not sell yet. "
            "Amazon's referral fee is taken from the whole price the buyer pays, VAT included. The fees come "
            "before the VAT Amazon adds to them, which only a VAT-registered seller gets back, and can leave out the "
            "digital services fee some countries add (in the UK about 2% of Amazon's fees). An estimate, not a "
            "promise: for some items Amazon only names its standard rate. When Amazon "
            "gives no figure or no such item is in its catalogue, 'missing' says so: never treat it as zero. In the "
            "store's own marketplace; changes nothing "
            '(body: {"items": [{"asin": "B0DQWFQ51G", "price": 49.99}]}).'
        ),
        read_only=True,
        body=(
            body_field(
                "items",
                type=dict,
                repeatable=True,
                required=True,
                help="Up to 20 of {asin, price}; price is what the buyer pays, VAT included.",
                example=[{"asin": "B0DQWFQ51G", "price": 49.99}],
            ),
            body_field(
                "fulfilled_by",
                choices=("amazon", "seller"),
                help="Who ships the sale: amazon (FBA, the default) or seller.",
            ),
        ),
    ),
)

app = build_group(NAME, "Amazon money: posted transactions summed, payouts, one order's fees, fees a sale would cost.", SPECS)


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name=NAME)
