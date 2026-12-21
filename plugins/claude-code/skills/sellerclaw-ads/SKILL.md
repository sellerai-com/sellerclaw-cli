---
name: sellerclaw-ads
description: "Use when the user wants to view, launch, adjust, or report on advertising — Google Ads, Meta/Facebook ads, Amazon Ads (Sponsored Products, Brands, Display), eBay Promoted Listings — or run email marketing campaigns via Klaviyo through SellerClaw."
---

# SellerClaw — ads & marketing

Running and reporting on paid campaigns via `sellerclaw_read` and `sellerclaw_write`. Reads are direct; launching a campaign
is a rare, approval-gated write — `sellerclaw_describe` its body, then run.

## Accounts & reads (run directly)

```text
sellerclaw_read(group="ad-accounts",  command="list")    # connected ad accounts and their ids
sellerclaw_read(group="integrations", command="list")    # one-call overview across everything connected
```

Channels and their command groups:

- `google-ads` — campaigns, ad groups, ads, keywords, PMax assets, metrics.
- `facebook-ads` — campaigns, ad sets, ads, audiences, metrics; and ordinary (not ad) posts on the owner's Facebook Page: `list-page-posts`, `create-page-post` (text, a link, one photo from `files`), `edit-page-post`, `delete-page-post` — each change waits for the owner's approval.
- `amazon-ads` — Amazon Sponsored Products, Brands and Display. Each country is its own ad account (pass its id from `ad-accounts list`); `entities` lists what `list` / `create` / `update` / `archive` manage, `launch-sp` builds a whole paused campaign in one call, `create-report` + `get-report` read search terms and keyword performance.
- `ebay-promoted` — Promoted Listings campaigns, which listings already advertise where (`ads`), performance reports, and campaign changes (launches and higher rates need the owner's approval).
- `klaviyo` — `segments`, `lists`, `profiles`, `campaigns`, `flows`, `metrics`.

Pull metrics/reports freely — they're read-only. Find the right command with `sellerclaw_groups`.

## Launching / sending (approval-gated — describe then run)

Campaign launches and email sends create an action request the **owner must approve** — report them as
"pending approval", not a failure. Because they're rare and high-stakes, read the exact body first:

```text
sellerclaw_describe(group="klaviyo", command="draft-campaign")   # then sellerclaw_write(... body={…})
sellerclaw_describe(group="klaviyo", command="send-campaign")
```

The same pattern applies to `google-ads` / `facebook-ads` / `amazon-ads` create/update commands: describe the
command, build the body it specifies, then `sellerclaw_write`. New campaigns are created paused on every platform;
turning one on or raising a budget or bid answers `pending_approval` until the owner approves.
