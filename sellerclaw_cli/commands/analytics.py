from __future__ import annotations

import typer

from sellerclaw_cli._command_group import LONG_TIMEOUT_SECONDS, Cmd, build_group, flag

NAME = "analytics"

# Every read in this group takes the same window and the same store selection, so a caller learns
# the contract once instead of a dialect per command. Declared here and spread into each Cmd, which
# also means `describe` shows them identically everywhere.

PERIOD_CHOICES = (
    "last_7d",
    "last_30d",
    "last_90d",
    "this_month",
    "last_month",
    "this_year",
)

WINDOW_FLAGS = (
    flag(
        "period",
        help="Window ending now.",
        choices=PERIOD_CHOICES,
        default="last_30d",
    ),
    flag(
        "week",
        type=int,
        minimum=0,
        maximum=52,
        help=(
            "A COMPLETED ISO week instead of --period: 0 = last week (the most recent finished "
            "one, never the week in progress), 1 = the week before it. Use for 'how was last week'."
        ),
    ),
    flag(
        "month",
        type=int,
        minimum=0,
        maximum=24,
        help=(
            "A COMPLETED calendar month instead of --period: 0 = last month, 1 = the month before. "
            "Use for 'compare March with February' (two calls, --month 4 and --month 5)."
        ),
    ),
    flag(
        "date_from",
        param="from",
        aliases=("--from",),
        help="Start of an explicit range, YYYY-MM-DD (inclusive). Needs --to.",
    ),
    flag(
        "date_to",
        param="to",
        aliases=("--to",),
        help="End of an explicit range, YYYY-MM-DD (inclusive whole day). Needs --from.",
    ),
)

STORE_FLAGS = (
    flag(
        "store",
        repeatable=True,
        help=(
            "Another store to fold into the same answer; repeat to add more. The server recomputes "
            "over the combined data, so never add up two single-store answers yourself."
        ),
    ),
)

# Declared by the reads that carry money. Stock health is one of them: a stockout row states the
# revenue forfeited per day, which is as much a sum of money as revenue is.
MONEY_FLAGS = (
    flag(
        "currency",
        help=(
            "Express every money figure in this currency (e.g. USD). Omit to use the currency the "
            "selected stores share, or USD when they report in different ones."
        ),
    ),
)

# The profit report has a rule of its own: the rate of each sale's day, not today's.
PROFIT_CURRENCY = flag(
    "currency",
    help=(
        "State everything in this currency (e.g. USD). Omit for the one with the biggest sales. Each "
        "sale and cost is converted at the rate of its own day."
    ),
)

# Reused in several summaries: the two things that make an answer honest.
_SELECTION = (
    "Pass `all` instead of a store id to cover every active store, or repeat --store to pick "
    "several. Averages, shares and rankings are recomputed over the combined data. `store_id` in "
    "the answer is null for such an aggregate — read `coverage.store_ids` for what it covers."
)
_ONE_CURRENCY = (
    "Money is stated in one currency: the one the selected stores share, or USD when they differ "
    "(never summed at face value). `coverage.currency` says which and `coverage.source_currencies` "
    "what it was built from — when those differ, say the figures were converted at today's rate. "
    "Override with --currency. If a rate cannot be read the answer is refused "
    "(`currency_conversion_unavailable`) rather than mixed."
)
_COVERAGE = (
    "Every answer carries `coverage`: which `store_ids` it covers, `history_status` "
    "(ready / syncing / unavailable), `history_covered_from` and `window_complete`. "
    "`window_complete: false` means the imported sales history does not reach back to the start "
    "of the span asked about — say the figures are partial, and read no missing sale as real."
)

SPECS = (
    Cmd(
        "metrics",
        "GET",
        "/agent/analytics/stores/{store_id}/metrics",
        summary=(
            "Sales for a window, computed inline: revenue, orders, AOV, trend vs the "
            "previous equal window, gross profit and margin, ABC tiers by revenue and by profit, "
            "sales mix by category, top SKUs by revenue and by profit, sleeping (listed but unsold) "
            "SKUs. The default sales command — use it for 'how are sales', 'top sellers'. Period: --period, or --week/--month for a completed week/month, or "
            "--from/--to for an explicit range. "
            f"{_SELECTION} {_ONE_CURRENCY} `gross_profit` is before the marketplace's fees; for "
            "net profit, fees or losing products use `profit`. `cost_coverage_pct` is the share of "
            "revenue with a known cost: below 1 the profit is of a part of the sales — say so. "
            f"{_COVERAGE}"
        ),
        flags=(
            *WINDOW_FLAGS,
            *STORE_FLAGS,
            *MONEY_FLAGS,
            flag(
                "top",
                type=int,
                param="top",
                minimum=1,
                maximum=50,
                default=10,
                help="How many top SKUs to return, by revenue and by profit.",
            ),
            flag(
                "with_fees",
                type=bool,
                help=(
                    "Add a `net` block: what the marketplaces charged and what was left. For when "
                    "`profit` answers `available: false`. Ask for a finished week, month or range: a "
                    "window running up to today usually comes back without it. VAT (`vat`) and Google "
                    "and Meta ads (`outside_ads`) are already out of what is left. `fees_complete: "
                    "false` means only a part of the fees is known, and then there is no net_profit."
                ),
            ),
            flag(
                "fresh",
                type=bool,
                help="Bypass the local mirror and fetch live from the store (slower). Amazon always reads the mirror.",
            ),
        ),
        # A fee read goes out to each platform's finance API and pages through transactions.
        timeout=LONG_TIMEOUT_SECONDS,
    ),
    Cmd(
        "profit",
        "GET",
        "/agent/analytics/stores/{store_id}/profit",
        summary=(
            "What is left of the sales after everything: marketplace fees, ads, shipping, returns, VAT "
            "and the cost of goods — in total, by line, by store and by product. Use it for every "
            "question about net profit, margin, 'where does my money go', 'which products lose money' "
            "and 'what price stops the loss'. Call the result by its `title`: only `net_profit` is a "
            "profit, and `before` says what it is still without. Say every sentence of `missing`. Spent "
            "money is negative; `share_pct` is of what buyers paid; `change` is against `compared_with`. "
            "`losing`, `earning`, `thin_margin` and `without_cost` hold up to --top products each, with "
            "the full count beside them; in a losing store `price.break_even` is the price at which the "
            "loss stops. `period` is the days it covers: it ends with the last day read in full, usually "
            "yesterday. Google and Meta ads are in it already: subtract no ad spend again. `available: "
            "false` means some active store (`not_covered`) is on a marketplace whose fees are not read "
            "in full: say so and use `metrics --with-fees` then. Pass `all` instead of a store id to "
            "cover every active store, or repeat --store to pick several."
        ),
        flags=(
            *WINDOW_FLAGS,
            *STORE_FLAGS,
            PROFIT_CURRENCY,
            flag(
                "top",
                type=int,
                param="top",
                minimum=1,
                maximum=50,
                default=10,
                help="How many products to return in each list.",
            ),
        ),
        # `this_year` of a big store reads a year of orders.
        timeout=LONG_TIMEOUT_SECONDS,
    ),
    Cmd(
        "profit-months",
        "GET",
        "/agent/analytics/stores/{store_id}/profit/months",
        summary=(
            "Net profit month by month, the oldest first; the running month comes last and says through "
            "which day it goes. Only months whose net profit is known for every store are listed: "
            "`unknown_months` names the others — say they are not known, never zero. `before` says what "
            "the profit is still without; say every sentence of `missing`. For one month in detail use "
            "`profit`. Pass `all` instead of a store id to cover every active store, or repeat --store "
            "to pick several."
        ),
        flags=(
            *STORE_FLAGS,
            PROFIT_CURRENCY,
            flag(
                "months",
                type=int,
                param="months",
                minimum=1,
                maximum=12,
                default=12,
                help="How many months, the current one included.",
            ),
        ),
        timeout=LONG_TIMEOUT_SECONDS,
    ),
    Cmd(
        "timeseries",
        "GET",
        "/agent/analytics/stores/{store_id}/timeseries",
        summary=(
            "Revenue, orders and units bucketed over time — the data behind a trend chart. The "
            "window says WHICH span to chart and --granularity how finely to cut it: `--month 0 "
            "--granularity day` charts last month day by day. --buckets overrides the count when "
            "you want a fixed number of periods instead ('the last 12 months' = --granularity "
            "month --buckets 12). Buckets are calendar-aligned, oldest first; each has "
            f"period_start/period_end, revenue, order_count, units. {_SELECTION} {_COVERAGE}"
        ),
        flags=(
            *WINDOW_FLAGS,
            *STORE_FLAGS,
            *MONEY_FLAGS,
            flag(
                "granularity",
                help="Bucket size.",
                choices=("day", "week", "month"),
                default="week",
            ),
            flag(
                "buckets",
                type=int,
                param="buckets",
                minimum=1,
                maximum=366,
                help="Fixed number of buckets ending at the window's end. Omit to cover the window.",
            ),
            flag(
                "fresh",
                type=bool,
                help="Bypass the local mirror and fetch live from the store (slower). Amazon always reads the mirror.",
            ),
        ),
    ),
    Cmd(
        "inventory",
        "GET",
        "/agent/analytics/stores/{store_id}/inventory",
        summary=(
            "Stock health: what is (about to be) out of stock while still listed, and what to "
            "reorder. Joins current stock with sales velocity over the window. Returns `stockouts` "
            "(costliest first — each with current_stock, daily_velocity, days_of_cover, "
            "lost_revenue_per_day, is_out_of_stock) plus out_of_stock_count and "
            "total_lost_revenue_per_day; and `reorders` (most urgent first — days_of_cover, "
            "reorder_point, suggested_order_qty, needs_reorder) plus reorder_count. "
            "`lead_time_is_default` = true means the owner has not set a restock lead time (set it "
            "with `channels set-lead-time`) — or several stores were combined, which have no single "
            "one. `incoming_stock` — units already on their way to Amazon's warehouse — is counted in: "
            "`suggested_order_qty` is on top of them, never subtract them again; null means the store "
            "does not report it and the math is on-hand only. Use for 'what's out of stock', 'what do "
            "I need to reorder', 'am I about to sell out'. "
            f"{_SELECTION} Across stores the same SKU merges into one row: 60 units in each of two "
            "stores reads as 120, though neither can ship the other's orders — for a restock "
            f"decision ask per store. {_COVERAGE}"
        ),
        flags=(
            *WINDOW_FLAGS,
            *STORE_FLAGS,
            *MONEY_FLAGS,
            flag(
                "top",
                type=int,
                param="top",
                minimum=1,
                maximum=100,
                default=20,
                help="How many rows to return per facet (stockouts / reorders).",
            ),
        ),
    ),
    Cmd(
        "geography",
        "GET",
        "/agent/analytics/stores/{store_id}/geography",
        summary=(
            "Where the orders went over the window: `countries` (each with order_count, "
            "order_share 0..1 and share_delta_pp — the shift vs the previous equal window), the "
            "`primary_country`, and its `primary_country_regions` (e.g. US states). Over several "
            "stores each country also lists `stores` (store_id, store_name, order_count) — which "
            "store its orders came from. Use for 'where are my buyers', and to advise on shipping "
            f"policies, fulfillment placement and where to advertise. {_SELECTION} {_COVERAGE}"
        ),
        flags=(*WINDOW_FLAGS, *STORE_FLAGS),
    ),
    Cmd(
        "capital",
        "GET",
        "/agent/analytics/stores/{store_id}/capital",
        summary=(
            "Money sitting in stock on hand: `tied_up_value`, and `dead_stock_value` — the slice "
            "that has not sold in --dead-after days. Use for 'how much cash is tied up in "
            "inventory', 'what should I discount or write off'. Takes NO period: stock is always as "
            "of now (no stock history is kept). Stock is valued at supplier cost, which exists only "
            "for sourced products, so `coverage_pct` (0..1) is the share of on-hand units the money "
            "figures actually cover — a low value means the real number is bigger than the one "
            "shown, and must be said out loud. Counts ONLY stock the owner paid for: units in a "
            "dropshipper's warehouse (CJ and the like) are bought one order at a time and come back "
            "apart, as `supplier_stock_units` / `supplier_stock_providers`. So a dropshipping "
            "catalog reads `tied_up_value: 0` WITH a large supplier figure — that means 'none of "
            "your money is sitting on a shelf', not 'we could not work it out'; say it that way. "
            f"{_SELECTION} {_ONE_CURRENCY} {_COVERAGE}"
        ),
        flags=(
            *STORE_FLAGS,
            *MONEY_FLAGS,
            flag(
                "dead_after",
                type=int,
                param="dead_after",
                minimum=1,
                maximum=365,
                default=90,
                help="Days without a sale after which in-stock items count as dead stock.",
            ),
        ),
    ),
    Cmd(
        "operations-digest",
        "GET",
        "/agent/stores/{store_id}/operations-digest",
        summary=(
            "One morning operations briefing for a store — what needs attention today, across "
            "every platform. Universal blocks (all stores): `orders` (orders awaiting shipment — "
            "`awaiting_count` + the oldest `top_oldest` at risk of a late ship) and `inventory` "
            "(sold-out-but-listed `top_stockouts` with `total_lost_revenue_per_day`, plus "
            "`top_reorders` with `reorder_count`). Enrichment blocks — filled only where the "
            "marketplace exposes them (eBay today): `shipping` (in-transit/overdue parcels + "
            "tracking links), `disputes` (open returns/disputes with deadlines and "
            "`amount_at_risk`), `account_health` (seller level + the metric nearest its "
            "threshold). Each block has `available` (false = the platform has no such concept, "
            "not an error) and `error` (set when a supported block failed to load). Lead with "
            "`headline` — `orders_to_ship`, `shipments_overdue`, `disputes_open`, `out_of_stock`, "
            "`reorders_due`, `account_at_risk`, `attention_count`, `has_errors`. Use for 'what "
            "needs my attention today', 'morning check', 'anything urgent on this store'. This one "
            "is always about NOW and one store at a time, so it takes no window and no --store."
        ),
        flags=(
            flag(
                "velocity_period",
                help="Velocity window for the inventory block (how far back sales are measured).",
                choices=PERIOD_CHOICES,
                default="last_30d",
            ),
        ),
    ),
    Cmd(
        "report",
        "POST",
        "/agent/analytics/stores/{store_id}/report",
        summary=(
            "DELIVERY, not data: queues a narrated sales report for one store and returns "
            "immediately — the report goes straight to the owner's notifications and messengers, "
            "and nothing comes back to you. Use when the owner asked for that report. When YOU "
            "need numbers to finish a task, use `metrics` instead, which returns them in the response."
        ),
        flags=(
            flag(
                "period",
                help="Reporting window.",
                choices=PERIOD_CHOICES,
                default="last_30d",
            ),
        ),
    ),
)

app = build_group(
    NAME,
    "Store analytics (read-only): sales, net profit, trends, stock, geography, tied-up capital.",
    SPECS,
)


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name=NAME)
