---
name: sellerclaw-listings
description: "Use when the user wants to list, publish, update, or withdraw a product on a marketplace or store through SellerClaw — Shopify, eBay, Amazon, Etsy, Walmart, TikTok Shop, WooCommerce, Wix or BigCommerce: create a listing, change price or stock, push a catalog product to a store, or work out why a marketplace refused one (category, item specifics, missing photo)."
---

# SellerClaw — listings

Publishing and maintaining marketplace listings via `sellerclaw_read` and `sellerclaw_write`. Run the
examples directly; reach for `sellerclaw_describe` only for a command not shown here, or when a call errors on a field.

## Find the store and product

```text
sellerclaw_read(group="channels", command="list")                       # store ids
sellerclaw_read(group="listings", command="search", flags={"q": "wireless mouse"})   # find across all stores
sellerclaw_read(group="listings", command="search", flags={"sale_state": ["out_of_stock", "not_selling"]})   # what shoppers cannot buy
sellerclaw_read(group="listings", command="search", flags={"sku": ["WM-01", "WM-02"], "limit": 200})   # a batch of SKUs (or remote_id); a SKU is missing only once `total` fits the page
sellerclaw_read(group="listings", command="search", flags={"store_id": STORE_ID, "not_in_catalog": True})   # found on the store, not in the catalog
sellerclaw_read(group="shopify-listings", command="summary", positionals={"store_id": STORE_ID})
```

## Listing ids: one per listing

Every listing command — the shared `listings` group and each store's own (`ebay-listings`,
`shopify-listings`, …) — takes the **listing's own id**: the `listing_id` on a list or search entry,
one per product however many variations it holds. A variation's id is refused with the listing id to
use instead (`use_instead` in the error); swap and re-send. Lists and write answers come back one
entry per listing, with `variations` naming each variation by its own `variation_id`. The few
per-variation commands take that id: a `delete-drafts` variation belongs in its own `variation_ids`
list, a publish brings one withdrawn size back by naming it there (WooCommerce, SellerCart), and one
Amazon offer alone is `amazon-listings update` with its `variation_id`, or `withdraw` with it in
`variation_ids`.

## Change a price or stock now

```text
# Any store, by listing id (+ variation_id when the listing has several); only what you send changes.
sellerclaw_write(group="listings", command="set-price-stock",
  body={"items": [{"listing_id": LISTING_ID, "price": 24.99},
                  {"listing_id": OTHER_ID, "variation_id": VARIATION_ID, "quantity": 0}]})
```

The marketplace takes it in this call, and each item answers for itself. A price set here stays the
owner's: on a listing that followed supplier cost × markup the answer says
`follows_catalog_price: false` — tell the owner that price no longer tracks the supplier. Drafts and
the seller's SellerCart shop go through `listings bulk-update` instead. The per-store `sync-stock`
commands below do the same push by SKU or the marketplace's own id.

## Shopify

```text
# Publish products as listings. Each item: title (required), plus optional body_html, vendor,
# product_type, tags[], status, images[] (URLs), variants[{sku, title, barcode, price, compare_at_price}].
sellerclaw_write(group="shopify-listings", command="create",
  positionals={"store_id": STORE_ID},
  body={"items": [{"title": "Wireless Mouse", "vendor": "Acme",
                   "images": ["https://cdn.example.com/mouse.jpg"],
                   "variants": [{"sku": "WM-01", "price": "19.99"}]}]})

# Change price and/or stock now, by sku or remote_id; only what you send changes. Each item: sku or
# remote_id, quantity?, price?, compare_at_price?.
sellerclaw_write(group="shopify-listings", command="sync-stock",
  positionals={"store_id": STORE_ID},
  body={"items": [{"sku": "WM-01", "quantity": 42}]})
```

Other Shopify commands (confirm fields with `sellerclaw_describe` if unsure): `update`, `publish`,
`withdraw`, `delete`, `list-drafts`, `create-drafts`, `publish-drafts`.

## eBay

```text
sellerclaw_write(group="ebay-listings", command="publish",
  positionals={"store_id": STORE_ID}, body={"listing_ids": ["1234567890"]})
sellerclaw_write(group="ebay-listings", command="withdraw",
  positionals={"store_id": STORE_ID}, body={"listing_ids": ["1234567890"]})
sellerclaw_write(group="ebay-listings", command="sync-stock",
  positionals={"store_id": STORE_ID}, body={"items": [{"sku": "WM-01", "quantity": 42}]})
```

eBay listings need business policies (payment/return/shipping) and a location — take their ids from
`ebay-store list-policies` / `ebay-store list-locations` and add whichever a field error asks for.
Those ids are SellerClaw's own, and they are what every field here expects; the marketplace's own ids
(`list-business-policies`, `list-raw-locations`) are a raw account read, not something to send back.
To stop being asked on every draft, pin the store's defaults once with `channels set-default-policies`
/ `channels set-default-warehouse` — the owner's call, so ask first. Drafts live under
`create-drafts` / `update-draft` / `publish` in the same group.

A policy the store lacks can be made with `ebay-store create-policy`, and one changed with
`ebay-store update-policy` — send only what changes; it reaches every listing using the policy, so
that is the owner's call too.

```text
sellerclaw_write(group="ebay-store", command="update-policy",
  positionals={"store_id": STORE_ID, "policy_id": POLICY_ID},
  body={"changes": {"handlingTime": {"value": 2, "unit": "DAY"}}})
```

## Amazon

A product is sold on Amazon in one of two ways. Look for its page first, by barcode or by name:

```text
sellerclaw_read(group="amazon-listings", command="find-asin", positionals={"store_id": STORE_ID},
  body={"identifiers": ["012345678905"], "identifiers_type": "UPC"})
```

**Amazon has the page**: `draft` with `asins` (catalog SKU -> ASIN), then `publish`. The page owns the title
and the photos; the offer carries price, stock and condition. A hit by name is a candidate: confirm it with
the owner.

**Amazon has the page but does not let this seller sell on it**: only Amazon's approval opens it. Give the
owner the `approval_url` from the refusal. A second page for the same product breaks Amazon's rules.

**Amazon has no page of this product**: create one.

```text
# 1. Draft it; {} is enough. The finished job says what each page lacks and what to do next.
sellerclaw_write(group="amazon-listings", command="draft", positionals={"store_id": STORE_ID},
  body={"product_ids": [PRODUCT_ID], "new_pages": {PRODUCT_ID: {}}})
# 2. Fill it in. Brand and barcode are the owner's to state, never the supplier's.
sellerclaw_write(group="amazon-listings", command="update",
  positionals={"store_id": STORE_ID, "variation_id": LISTING_ID},
  body={"new_page": {"brand": BRAND, "facts": {"color": "Green"}}})
# 3. Have Amazon check it, after every change. Nothing is created.
sellerclaw_read(group="amazon-listings", command="check-new-pages", positionals={"store_id": STORE_ID},
  body={"listing_ids": [LISTING_ID]})
# 4. Show the owner the page and ask for their yes. It is always theirs to give.
sellerclaw_write(group="amazon-listings", command="publish-new-pages", positionals={"store_id": STORE_ID},
  body={"listing_ids": [LISTING_ID]})
```

Every answer about a page carries `next_step`: follow it. Settle the brand before asking for barcodes, since
Amazon may refuse the brand, and barcodes cost money. After the owner's yes the page is sent by itself, and
Amazon takes up to 48 hours to open it. When `next_step` says to publish it again, use `publish`: the yes
already given still holds.

Prices and stock of offers already on Amazon: `listings set-price-stock`, or `amazon-listings sync-stock` by
SKU.

## Etsy

```text
sellerclaw_write(group="etsy-listings", command="draft",
  positionals={"store_id": STORE_ID}, body={"product_ids": [PRODUCT_ID]})
sellerclaw_write(group="etsy-listings", command="publish",
  positionals={"store_id": STORE_ID}, body={"listing_ids": [LISTING_ID]})
```

Etsy refuses a physical listing without a shipping profile and a processing profile (how long until
the item is ready to send). Leave them out and the shop's default — or its only one — is used; when
the shop has several, the drafts come back with a `needs_policies` question. Answer it for the whole
batch with `etsy-listings set-policies` (`shipping_profile_id`, `return_policy_id`,
`readiness_state_id`), taking the ids from `etsy-store list-policies` — SellerClaw's ids, not Etsy's.

## Other storefronts and marketplaces

WooCommerce, Wix, BigCommerce, Walmart and TikTok Shop work the same way under
`woocommerce-listings` / `wix-listings` / `bigcommerce-listings` / `walmart-listings` /
`tiktok-shop-listings`: `draft`, then `publish`. `sellerclaw_describe` the group before the first
call. TikTok Shop wants a category and its attributes up front — `tiktok-shop-store categories` and
`category-attributes` — and Walmart reports the outcome asynchronously, so read `publish-status`
rather than assuming the publish call's answer was the last word.

The owner's own shop is not here: SellerCart has its own guide (`storefront`).

## Videos on a listing

`videos` is the listing's whole list of videos, shown after the photos so the cover stays a photo.
Shopify, Wix, SellerCart and eBay take it; other marketplaces refuse it with the reason. A generated video
is its job's `result_url`; any public MP4, MOV or WEBM link up to 50 MB works. `[]` removes the
videos SellerClaw put there; a video the seller uploaded in the store's own admin is never touched.

```text
sellerclaw_write(group="listings", command="bulk-update",
  body={"items": [{"listing_id": LISTING_ID,
                   "patch": {"videos": ["https://api.sellerclaw.ai/agent/files/FILE_ID/lamp.mp4"]}}]})
# Shopify, Wix and eBay: the next publish sends it, and that takes a while — publish in the background.
sellerclaw_write(group="listings", command="bulk-publish", positionals={"store_id": STORE_ID},
  body={"kind": "publish", "listing_ids": [LISTING_ID]})
```

- Wix processes a new video for about a minute after the publish before shoppers see it. A Wix site
  on the old Stores catalog (V1) takes no videos: the publish files a `wix_videos_rejected` problem
  saying so.
- eBay: one MP4 or MOV per listing, only on a store on ebay.com or ebay.co.uk — anything else is
  refused at the edit with the reason. eBay reviews a video for up to 48 hours before buyers see it.
  A video the seller put on the listing in Seller Hub holds eBay's only slot: ours is then not sent,
  and the publish files a problem saying so.
- SellerCart: the file is copied into the shop's own storage when you set it and is on the product
  page at once, with no publish. A link that can't be fetched as an MP4, MOV or WEBM up to 50 MB is
  refused at the edit with the reason.
- A video that did not go up leaves the product live and shows as a `shopify_videos_rejected`,
  `wix_videos_rejected` or `ebay_video_rejected` problem (`listing-problems list`) naming the link and
  the reason.

## When a marketplace refuses

A refused publish is a normal step, not a dead end. The reason is nearly always the category or the
item specifics, and there are commands for both — never guess a category id or invent an attribute
value.

```text
# 1. Where does this product belong on this store?  Pick from the shortlist, then remember it.
sellerclaw_read(group="categories", command="suggest",
  body={"store_id": STORE_ID, "product_id": PRODUCT_ID})
sellerclaw_write(group="categories", command="confirm",
  body={"store_id": STORE_ID, "product_id": PRODUCT_ID, "category_id": CATEGORY_ID})

# 2. What does that category demand, and what values are allowed?
sellerclaw_read(group="attributes", command="schema",
  body={"store_id": STORE_ID, "category_external_id": CATEGORY_EXTERNAL_ID})
sellerclaw_read(group="attributes", command="values",
  body={"store_id": STORE_ID, "category_external_id": CATEGORY_EXTERNAL_ID, "attribute": "Brand", "q": "acme"})

# 3. Fill the specifics of drafts that already exist, from each product's own attributes.
sellerclaw_write(group="attributes", command="map",
  positionals={"store_id": STORE_ID}, body={"product_ids": [PRODUCT_ID]})
```

`listings readiness` says whether a product is publishable before you try. Afterwards,
`listing-problems list` is the standing list of everything any channel refused or flagged across all
stores — work it top-down (errors first), and `hide` only what is genuinely dealt with.

## Missing photos

The owner's own photos come first. A listing's `images` take links, so a photo on the owner's
computer has to reach their files: where you can run commands on that computer, `files upload-link`
(`count` = one per photo) hands out one-time addresses, and `curl -F "file=@<local path>" "<upload_url>"`
answers each file's `download_url`. JPEG, PNG, WEBP and GIF are taken — convert a HEIC photo first (on a
Mac: `sips -s format jpeg photo.heic --out photo.jpg`). Without a terminal, ask the owner to upload them
to their Library in the web app and find them with `files list`.

A listing with no image sells nothing and several marketplaces refuse it outright. `media
generate-image` returns a URL in the same turn, which can go straight into an `images` field. Product
photography invented by a model is a picture of something the owner does not sell — use it for
backgrounds, lifestyle scenes and banners, and ask before it stands in for the product itself.

## Watch for

- **A price or stock push ≠ publish.** `create` / `publish` create the listing; `listings
  set-price-stock` and `sync-stock` change price and stock on a listing already on sale, at once.
- **`withdraw` is not `delete`.** `withdraw` takes a listing off the storefront and can be undone;
  `delete` destroys it — on Etsy the listing, its address and the reviews and favourites on it go
  with it, and re-listing costs a new listing fee. An unqualified "take this off my shop" means
  `withdraw`; only delete when the owner said to delete.
- **Raw fallback:** the `shopify` / `ebay` / `amazon` / `etsy` / `woocommerce` / `wix` /
  `bigcommerce` groups pass raw API calls through when no curated command fits.
