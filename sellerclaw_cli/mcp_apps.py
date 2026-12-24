"""The interactive SellerClaw screens a client can render instead of printing our JSON.

MCP Apps (``io.modelcontextprotocol/ui``) lets a tool say "draw my answer with *this* document".
The host loads the document into a sandboxed iframe, hands it the tool's result, and lets it call
back for more. SellerClaw ships eleven: what needs the owner, the store summary, the order board
(which also opens one order), listings, a catalog product with its supplier and every store it is
listed in, ads, connections, the plan and credits, the approval card, generated media (with the file
library), and the media studio.

The cards read; they do not write. Four tools a card may call change anything, each callable by its
card alone: the approval card's answer, the studio's "Make default" — an owner's setting, set by
the owner's own press — the studio's "Upload", which puts a photo from the owner's device into
their files, and the studio's "Generate", which starts a generation on the owner's press and spends
their credits. Every other button on a card either opens a page of ours
or hands Claude a request in the owner's words —
the same rule the web app follows, where listings, ads and orders are changed through the
assistant and never by a button on the page.

Where the documents come from
-----------------------------
Not from this package. They are built in the SellerClaw web app and served from its own origin, and
this server fetches one when a client reads the resource. That is deliberate:

* the documents reference hashed chunk files, and a UI deploy replaces the whole bundle — a copy
  vendored into a wheel would keep naming chunks that no longer exist and render a blank frame;
* the screens are iterated in the web app's repository, and a CSS fix must not cost a release here.

The cost is a dependency on that origin being reachable, and a fetch on a cold cache. Both are
answered below: the document is cached for :data:`_DOCUMENT_TTL_SECONDS`, and a failure is a plain
refusal rather than a stand-in document — a card that renders "sorry" occupies the conversation and
explains nothing, while an error leaves the tool's own text answer in place.

The one invariant
-----------------
:data:`APPS_BASE_ENV` names the origin this server fetches from *and* the first entry of the
resource's CSP. It must be the same origin the documents were built against (``VITE_MCP_APPS_BASE``
in that deployment's web build). Serving a staging document while declaring the production origin
renders an empty card and reports nothing anywhere.
"""

from __future__ import annotations

import base64
import binascii
import functools
import mimetypes
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote
from uuid import UUID

from sellerclaw_cli._client import DEFAULT_TIMEOUT_SECONDS, Client
from sellerclaw_cli._errors import CliError

#: Where the built screens are served from. The default is production, so a plain
#: ``pip install 'sellerclaw-cli[mcp]'`` gets working screens with nothing to configure.
APPS_BASE_ENV = "SELLERCLAW_MCP_APPS_BASE"
DEFAULT_APPS_BASE = "https://app.sellerclaw.ai"

#: ``<screen>`` is both the document's name on that origin and the ``ui://`` resource's.
SCREENS = (
    "attention",
    "store-summary",
    "orders",
    "listings",
    "products",
    "ads",
    "connections",
    "billing",
    "approval",
    "media",
    "media-studio",
)

#: Where generated images and videos are served from: the API's own origin, which hands out the
#: file links. A card draws them with ``<img>`` and ``<video>``, so this origin has to be in the
#: CSP — otherwise the result card is a frame of broken pictures.
MEDIA_BASE_ENV = "SELLERCLAW_MCP_MEDIA_BASE"
DEFAULT_MEDIA_BASE = "https://api.sellerclaw.ai"

#: How long a fetched document is reused. Not forever: the hosted app keeps a machine warm, so a
#: process outlives several UI deploys, and a permanently cached document would go on naming chunk
#: files that the newest deploy deleted. Fifteen minutes is longer than a conversation and short
#: enough that a deploy heals itself without anyone restarting anything.
_DOCUMENT_TTL_SECONDS = 900.0
DOCUMENT_CACHE_TTL_MS = int(_DOCUMENT_TTL_SECONDS * 1000)

_DOCUMENT_FETCH_TIMEOUT_SECONDS = 10.0

#: How many pending requests the approval card asks for when counting what else is waiting.
#: The Agent API's own maximum; see ``_read_approval`` for what happens at the ceiling.
_PENDING_CAP = 200

#: Everything the screens may load, in one list because the host builds ``script-src``,
#: ``style-src``, ``img-src``, ``font-src`` and ``media-src`` from it — which is why it cannot be
#: widened to ``https://*`` for the sake of a few product photos.
#:
#: Our own origin carries the screens' JavaScript, stylesheet and platform logos. The rest are the
#: hosts product photos come from, which is the only outside content a screen loads: a marketplace's
#: CDN for a live listing, and the supplier's for a draft that has not been published yet (a draft
#: built from a CJ product still points at CJ's photos). A seller whose photos live on their own
#: domain — a self-hosted WooCommerce shop, a custom-domain storefront — is not covered and cannot
#: be without opening script loading to the whole web; the screen draws those rows without a
#: thumbnail, which is what it already does for an image that fails for any other reason.
_IMAGE_CDN_DOMAINS = (
    "https://i.ebayimg.com",
    "https://*.ebayimg.com",
    "https://cdn.shopify.com",
    "https://*.myshopify.com",
    "https://m.media-amazon.com",
    "https://*.media-amazon.com",
    "https://i.etsystatic.com",
    "https://i5.walmartimages.com",
    "https://*.walmartimages.com",
    "https://static.wixstatic.com",
    "https://cdn11.bigcommerce.com",
    "https://*.bigcommerce.com",
    "https://*.tiktokcdn.com",
    "https://media.sellercart.shop",
    "https://media.stg.sellercart.shop",
    "https://*.cjdropshipping.com",
)

#: How many line items of one order get a picture. Each is a read of its listing, and an order of
#: forty items is a wholesale one nobody identifies by thumbnails.
_ORDER_PICTURES_CAP = 6

#: Enough of the same product's listings to cover every store an owner plausibly has.
_ELSEWHERE_LIMIT = 50

#: A catalog list opens on this many products. Unasked, the catalog route answers with the whole
#: catalog, which is thousands of rows for some sellers and never what a card can show.
_PRODUCTS_LIMIT = 25

#: What the studio makes, in the Agent API's words.
_MEDIA_TASKS = ("image", "image_edit", "video", "video_from_image", "speech", "music")
#: What `task` may also name to open the studio on the owner's own files instead of a generation.
_FILES_SECTION = "files"
#: The library's kinds, read apart so each has its total: pictures, clips, sounds.
_LIBRARY_KINDS = ("image", "video", "audio")
#: Files Claude can pick in advance for "From my files": as many as the card takes.
_STUDIO_FILES = 10
#: The library opens on this many files, newest first: two rows of tiles, the rest behind "Show more". Each tile
#: loads its file — a 2 MB picture, a video the browser starts to download whole — so 24 at once weighed some 30 MB
#: and kept two dozen connections open (19.11.2026).
_LIBRARY_LIMIT = 12
#: The studio's picker of a picture to edit or animate: the latest images, not the whole library.
_STUDIO_PICTURES = 12
#: Photos Claude can carry into the studio: as many as one generation takes (an image from six).
_STUDIO_REFERENCES = 6
#: How many results one studio press makes of its request, to choose from: four images, three videos
#: (the Agent API's own cap on a video's ``count``).
_MAX_VERSIONS = {"image": 4, "video": 3, "speech": 1, "music": 1}
#: The largest photo the studio's "Upload" takes. The card shrinks a photo to about 2000 pixels
#: before sending, which lands far below this; the cap bounds what a tool call has to carry.
_UPLOAD_MAX_BYTES = 15 * 1024 * 1024
#: A voice is made while the studio's Generate waits — as long as `media generate-speech` gives it.
_SPEECH_TIMEOUT_SECONDS = 120.0
#: Upload scans the file for viruses before it answers.
_UPLOAD_TIMEOUT_SECONDS = 60.0
#: The Agent API reads at most this many jobs in one call.
_JOBS_PER_READ = 10
#: How many finished files the model is handed a link to; the rest are on the card.
_LINKS_TOLD = 5


def apps_base() -> str:
    """The origin the screens are served from, without a trailing slash."""
    return (os.environ.get(APPS_BASE_ENV, "").strip() or DEFAULT_APPS_BASE).rstrip("/")


def media_base() -> str:
    """The origin generated files are served from, without a trailing slash."""
    return (os.environ.get(MEDIA_BASE_ENV, "").strip() or DEFAULT_MEDIA_BASE).rstrip("/")


def resource_uri(screen: str) -> str:
    return f"ui://sellerclaw/{screen}.html"


def document_url(screen: str) -> str:
    return f"{apps_base()}/mcp-apps/{screen}.html"


# ---------------------------------------------------------------------------------------------
# The documents
# ---------------------------------------------------------------------------------------------

#: ``{url: (fetched_at, html)}``, guarded because the SDK reads resources on a worker thread and a
#: plain dict would be mutated from several at once. The lock covers the lookup and the store, not
#: the fetch in between: two clients opening the same card on a cold cache do both fetch, which
#: costs one extra request against holding every reader behind one ten-second timeout.
_documents: dict[str, tuple[float, str]] = {}
_documents_lock = threading.Lock()


def _screen_fault(html: str, screen: str, base: str) -> str | None:
    """Why this document cannot be served as the screen, or ``None`` if it can.

    Two different failures, and neither announces itself:

    * **Not the screen at all.** A missing path is a 404, but a proxy, a captive portal or a
      misconfigured origin can answer 200 with anything — and a document without the entry script
      is a blank card with nothing in the logs. This also catches a web build that stopped emitting
      the entry under the name the resource promises.
    * **Built for somewhere else.** The host inlines this document into a sandbox whose origin is
      opaque, so a root-relative ``src`` resolves against nothing. A build that did not bake in an
      absolute origin — or baked in a different one than this server names in the CSP — renders an
      empty frame and reports nothing anywhere. It is the single most likely way to get this wrong,
      because both halves look healthy on their own.
    """
    entry = f"/mcp-apps/{screen}.js"
    if '<script type="module"' not in html or entry not in html:
        return f"did not answer with the built {screen} screen"
    if f"{base}{entry}" not in html:
        return (
            f"was built for a different origin than {base} — its scripts are addressed relatively "
            f"or elsewhere, and inside the sandbox they would resolve to nothing"
        )
    return None


def fetch_document(screen: str) -> str:
    """The built document for one screen, freshly fetched or from the short-lived cache.

    Raises:
        ResourceError: the origin refused, was unreachable, or answered with something that is not
            the screen. Never a stand-in document: the client reports that the app did not load and
            the tool's own text answer stays in the conversation, which is more than a card saying
            "sorry" would leave.
    """
    import httpx
    from mcp.server.mcpserver.exceptions import ResourceError

    base = apps_base()
    url = f"{base}/mcp-apps/{screen}.html"
    now = time.monotonic()
    with _documents_lock:
        cached = _documents.get(url)
        if cached is not None and now - cached[0] < _DOCUMENT_TTL_SECONDS:
            return cached[1]

    try:
        response = httpx.get(
            url,
            timeout=_DOCUMENT_FETCH_TIMEOUT_SECONDS,
            trust_env=False,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        raise ResourceError(f"Could not reach the SellerClaw screen at {url}: {exc}") from exc
    if response.status_code != 200:
        raise ResourceError(
            f"The SellerClaw screen at {url} answered {response.status_code}."
        )
    html = response.text
    fault = _screen_fault(html, screen, base)
    if fault is not None:
        raise ResourceError(
            f"{url} {fault}. Check that {APPS_BASE_ENV} names the deployment that serves these "
            f"screens, and that its web build set VITE_MCP_APPS_BASE to the same origin."
        )

    # Only a good answer is remembered: a thirty-second outage must not blind the server for the
    # whole cache window.
    with _documents_lock:
        _documents[url] = (time.monotonic(), html)
    return html


def _forget_documents() -> None:
    """Drop the cache. For tests; nothing in the server calls it."""
    with _documents_lock:
        _documents.clear()


# ---------------------------------------------------------------------------------------------
# Reading the Agent API
# ---------------------------------------------------------------------------------------------

#: A screen re-reads its whole payload after acting, so the tools are chattier than one call each.
#: These budgets are the Agent API's own: analytics can genuinely take a while on a cold mirror.
_READ_TIMEOUT_SECONDS = 60.0

ClientFactory = Callable[[float], Client]

#: How every summary ends. Deliberately conditional: a client that did not negotiate MCP Apps gets
#: these same answers with no card at all, and telling its model "the owner is looking at it" would
#: be a plain untruth. The full payload is in the structured result either way.
_SHOWN_TO_THE_OWNER = (
    "If this client shows SellerClaw cards, the owner is looking at this one and can act on it "
    "there; the full figures are in the structured result."
)


@dataclass(frozen=True)
class CardWording:
    """What a card says about the tools around it, in the vocabulary of the server it is served from.

    The cards are the same everywhere, but the tools beside them are not: the read/write runners run
    a command by its group and name, while ChatGPT has one tool per action. A card that told ChatGPT
    to run `action-requests confirm` would name something it has no way to call.
    """

    #: How an approval the owner answers in words gets closed.
    close_in_words: str = "`action-requests confirm` quoting what they said"
    #: How a client without cards reads a media job that is still generating.
    read_media_job: str = "`media job-status` passing wait_seconds 25"
    #: What to do with the studio's "Ask in chat" message. The Claude app's safety check refuses an
    #: assistant that starts a new image, video or piece of music itself, but never the owner's own
    #: Generate press — so there the improved request goes back onto the card (checked live on
    #: claude.ai, 25.11.2026). ChatGPT runs the request itself.
    run_studio_request: str = (
        "improve the request and run it — in the Claude app, by opening the studio again with your "
        "prompt and their settings for their Generate press, since that app refuses an assistant that "
        "starts a new image, video or piece of music itself"
    )
    #: Card tool name -> its description, where it differs from the default one.
    descriptions: Mapping[str, str] = field(default_factory=dict)
    #: The sentence every summary ends with: what the owner already sees and what is left to say.
    shown_to_the_owner: str = _SHOWN_TO_THE_OWNER
    #: Card tool name and its full payload -> the payload this server hands over, where it hands over
    #: less than everything. The summary is still worked out from the full payload.
    shape_payload: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None


#: The cards as the read/write runners' server words them.
RUNNER_WORDING = CardWording()


def _sale_states(value: list[str] | str | None) -> list[str] | None:
    """The sale states a list was asked for, as a list — a model sends one as a bare string."""
    if value is None:
        return None
    parts = value.split(",") if isinstance(value, str) else value
    states = [part.strip() for part in parts if part and part.strip()]
    return states or None


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _segment(value: str) -> str:
    """One path segment, whatever the owner typed: ``#1001`` in a raw path starts its fragment."""
    return quote(value, safe="")


def _words(value: str | None) -> str | None:
    """The owner's words, trimmed — ``None`` for nothing at all, so a blank is never a search."""
    text = (value or "").strip()
    return text or None


def _only_match(found: Any) -> dict[str, Any] | None:
    """The one row a search found, when it found exactly one — the thing the owner named."""
    if not isinstance(found, dict):
        return None
    items = found.get("items") or []
    if len(items) == 1 and found.get("total") in (None, 1) and isinstance(items[0], dict):
        return items[0]
    return None


def _query(**params: Any) -> dict[str, Any]:
    """Query parameters with the unset ones dropped.

    The screens send their filters as ``null`` when they mean "no filter", and a literal
    ``status=None`` on the wire is a 422 rather than the whole board.
    """
    return {key: value for key, value in params.items() if value is not None}


def _board_filters(*, sort: str, **params: Any) -> dict[str, Any]:
    """The board's filters as echoed to the card — the queue order left unsaid, being the board's own.

    The card sends them back for "Show more", another store and "Back", so a board opened on the
    newest orders stays one.
    """
    return _query(**params, sort=None if sort == "waiting_first" else sort)


def _one_or_many(store: str | list[str] | None) -> tuple[str, list[str]]:
    """The store selection as the Agent API takes it: one in the path, the rest repeated in query.

    ``all`` when nothing was named — the screens open on everything the account has, and narrow
    from there.
    """
    if store is None:
        return "all", []
    if isinstance(store, str):
        return store, []
    if not store:
        return "all", []
    return store[0], list(store[1:])


def _store_display_name(client: Client, store: str) -> str | None:
    """The owner's own name for a store, when the answer is about exactly one.

    Turns the card's title from "Store summary" into the shop's name. Best-effort on purpose: the
    summary is the point, and a store whose row cannot be read should not cost the whole card.
    """
    try:
        channel = client.request("GET", f"/agent/sales-channels/{store}", read_only=True)
    except CliError:
        # Only the API saying no, or not answering. A failure of ours belongs in the open, where
        # the refusal guard turns it into something the card can show.
        return None
    name = (channel or {}).get("display_name") if isinstance(channel, dict) else None
    return name or None


def _store_identities(client: Client) -> list[dict[str, Any]]:
    """Every store as a card names it: its id, its platform, the owner's name for it and its domain.

    A store row also carries its categories, settings and description — kilobytes a card never
    draws — so only these travel; the domain is how an owner may name a web store. Best-effort like
    the name above: a listing still reads without its store's name, it just shows the platform.
    """
    try:
        channels = client.request("GET", "/agent/sales-channels", read_only=True)
    except CliError:
        return []
    rows = channels if isinstance(channels, list) else (channels or {}).get("items") or []
    return [
        {
            "id": row["id"],
            "platform": row.get("platform"),
            "display_name": row.get("display_name"),
            # A store with no web address (an eBay account) has no domain to name it by.
            **({"domain": row["domain"]} if row.get("domain") else {}),
        }
        for row in rows
        if isinstance(row, dict) and row.get("id")
    ]


def _fold(text: Any) -> str:
    """A store's name as the owner says it: case, spaces, hyphens and underscores ignored."""
    return "".join(char for char in str(text or "").casefold() if char.isalnum())


def _stores_named(reference: str, stores: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The stores the owner's word for one could mean: its id, the name they gave it, its domain,
    its platform.

    Tried in that order, and the first that answers wins — an owner with one eBay store says "my
    eBay store", one with two says which by name. More than one store back means the word was not
    enough to choose.
    """
    word = _fold(reference)
    if not word:
        return []
    for key in ("id", "display_name", "domain", "platform"):
        found = [store for store in stores if _fold(store.get(key)) == word]
        if found:
            return found
    return []


# ---------------------------------------------------------------------------------------------
# What the model is told
# ---------------------------------------------------------------------------------------------
#
# The card carries the whole payload; the model gets a couple of sentences. Two reasons, and the
# second is the one that matters: an order board with fifty orders and their line items is tens of
# kilobytes of context spent on something the person is looking at, and the model only needs enough
# to talk about it. The same rule the screens follow applies here — a figure that is not there is
# left out, never rendered as zero.


#: How many orders a board reads at a time; the card's "Show more" asks for the next ones.
_ORDERS_PAGE = 25

#: The orders a board can lead with, in the Agent API's words: the queue — orders waiting on
#: someone, longest wait first, then the rest — or the newest orders first. The queue is the default.
_ORDER_SORTS = ("waiting_first", "newest")
#: How a board's summary says which orders come first, so a board of one row is never taken for
#: the newest order when it is the one waiting longest.
_ORDER_SORT_WORDS = {"waiting_first": "longest wait first", "newest": "newest first"}

#: What the order board treats as "still owed to the buyer" — the same set the screen leads with.
_AWAITING_SHIPMENT_STATUSES = frozenset(
    {"new", "pending_approval", "approved", "purchasing", "purchased", "awaiting_payment"}
)



def _money(value: Any, currency: str | None) -> str | None:
    if value is None:
        return None
    # The API sends money as a decimal string, except the ad mirror, which sends floats — and
    # "310.0 USD" reads as a typo.
    amount = f"{value:.2f}" if isinstance(value, int | float) and not isinstance(value, bool) else str(value)
    return f"{amount} {currency}" if currency else amount


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _summarize_store_summary(payload: dict[str, Any]) -> str:
    metrics = payload.get("metrics") or {}
    currency = metrics.get("currency")
    # No name means the answer covers more than one shop, or a store row we could not read.
    # "The store" would put several shops' figures under a singular that names none of them.
    name = payload.get("store_name")
    period = metrics.get("period") or "the period"
    lines = [f"{name}, {period}." if name else f"Store summary, {period}."]

    revenue = _money(metrics.get("revenue"), currency)
    if revenue is not None:
        orders = metrics.get("order_count")
        lines.append(
            f"Revenue {revenue} across {orders} orders." if orders is not None
            else f"Revenue {revenue}."
        )
    net = (metrics.get("net") or {}).get("net_profit")
    profit = _money(net, currency) or _money(metrics.get("gross_profit"), currency)
    if profit is not None:
        lines.append(f"Profit {profit}.")
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


def _summarize_orders(payload: dict[str, Any]) -> str:
    overview = payload.get("overview") or {}
    found = payload.get("orders") or {}
    shown = len(found.get("items") or [])
    filters = payload.get("filters") or {}
    query = filters.get("query")
    # A board narrowed to one store says whose orders these are; a store whose row could not be
    # read is still one store, just without a name to give it.
    store_id = filters.get("store")
    store = (_store_name(payload.get("stores"), store_id) or "that store") if store_id else None
    within = f" in {store}" if store else ""
    if query:
        if not shown:
            # Said with the reason, because "no such order" is usually "not one we ever saw".
            return (
                f'No order matches "{query}"{within}. The board holds the orders SellerClaw has '
                f"seen: an order joins while the marketplace still lists it unfulfilled, so one "
                f"shipped before the store was connected was never imported. {_SHOWN_TO_THE_OWNER}"
            )
        total = found.get("total")
        head = (
            f"Showing {shown} of {total} orders"
            if isinstance(total, int) and total > shown
            else _plural(shown, "order")
        )
        return (
            f'{head}{within} matching "{query}"; the owner can open the one they meant. '
            f"{_SHOWN_TO_THE_OWNER}"
        )
    total = overview.get("total")
    source = f" from {store}" if store else ""
    first = _ORDER_SORT_WORDS.get(filters.get("sort") or "", _ORDER_SORT_WORDS["waiting_first"])
    offset = found.get("offset") or 0
    if offset and shown:
        # A "Show more" page: the rows it added under the ones the card already had.
        lines = [f"Showing orders {offset + 1}-{offset + shown} of {found.get('total')}{source}, {first}."]
    else:
        lines = [
            f"Showing {shown} orders{source}, {first}." if total is None
            else f"Showing {shown} of {total} orders{source}, {first}."
        ]
    by_status = overview.get("by_status") or {}
    waiting = sum(
        count for status, count in by_status.items() if status in _AWAITING_SHIPMENT_STATUSES
    )
    if waiting:
        # Said as "across the account" because that is what it is: the overview counts every order
        # (or every order of the one store the board is narrowed to), while the rows above may be
        # one filtered page of them.
        lines.append(f"{waiting}{within or ' across the account'} are waiting to ship.")
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


def _summarize_approval(payload: dict[str, Any], wording: CardWording = RUNNER_WORDING) -> str:
    request = payload.get("request") or {}
    title = request.get("title") or "a request"
    status = request.get("status")
    if status and status != "pending":
        return f'"{title}" is already {status}.'
    lines = [f'Waiting on the owner: "{title}".']
    waiting = payload.get("pending_count")
    if waiting:
        lines.append(f"{waiting} more also waiting.")
    lines.append(
        "Only they can answer it: you have no tool that closes it. If this client shows the "
        "card, they press the button on it; if they answer you in words instead, close it with "
        f"{wording.close_in_words}. Never decide for them."
    )
    return " ".join(lines)


#: The verdict in the words the web home page uses, as a sentence the model can repeat.
_VERDICT = {
    "all_clear": "Nothing needs the owner right now.",
    "needs_you": "Some things are waiting on the owner's decision.",
    "at_risk": "Something urgent needs the owner.",
    "setup": "The account is not set up yet.",
    "unknown": "Nothing turned up, but not every check ran.",
}


def _summarize_attention(payload: dict[str, Any]) -> str:
    summary = payload.get("summary") or {}
    items = summary.get("attention") or []
    lines = [_VERDICT.get(summary.get("status") or "", _VERDICT["unknown"])]
    if items:
        urgent = sum(1 for item in items if item.get("severity") == "critical")
        queue = _plural(len(items), "item") + (f", {urgent} urgent" if urgent else "")
        first = "; ".join(f'"{item.get("title")}"' for item in items[:3] if item.get("title"))
        lines.append(f"{queue}. First: {first}." if first else f"{queue}.")
    blocks = summary.get("degraded_blocks") or []
    lines.extend(_approvals_line(items, blocks))
    if blocks:
        lines.append(f"Could not check: {', '.join(str(block) for block in blocks)}.")
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


def _approvals_line(items: list[dict[str, Any]], degraded_blocks: list[Any]) -> list[str]:
    """Whether a request waits on the owner's decision — said outright, either way.

    "Is anything waiting for my approval?" is answered from this card, and a queue of fourteen rows
    summed up by count left the model guessing: it told the owner the card could approve them. It
    cannot — a request is decided on its own card — and here there was none to decide.
    """
    if "approvals" in {str(block) for block in degraded_blocks}:
        return []  # Unchecked is not "none"; the degraded line below says so.
    requests = [item for item in items if item.get("kind") == "approval"]
    if not requests:
        return ["No request is waiting on the owner's approval."]
    ids = [str(item["target_id"]) for item in requests if item.get("target_id")]
    line = f"{_plural(len(requests), 'request')} waiting on the owner's approval"
    if ids:
        line += f" (ids {', '.join(ids)}); each is approved or declined on its own card, sellerclaw_approval"
    return [line + "."]


def _store_name(stores: Any, sales_channel_id: Any) -> str | None:
    for store in stores or []:
        if store.get("id") == sales_channel_id:
            return store.get("display_name") or None
    return None


def _summarize_listings(payload: dict[str, Any]) -> str:
    listing = payload.get("listing") or payload.get("group")
    if listing:
        title = listing.get("title") or "The listing"
        store = _store_name(payload.get("stores"), listing.get("sales_channel_id"))
        state = (listing.get("sale_state") or "").replace("_", " ")
        lines = [f'"{title}"' + (f" on {store}" if store else "") + (f": {state}." if state else ".")]
        price = _money(listing.get("price"), listing.get("currency"))
        if price is not None:
            lines.append(f"Price {price}, {listing.get('quantity')} in stock.")
        problems = (payload.get("problems") or {}).get("items") or listing.get("problems") or []
        if problems:
            lines.append(f"{_plural(len(problems), 'marketplace problem')} on it.")
        # A server older than this client names the listing ``group_id`` only; read either.
        listing_key = listing.get("listing_id") or listing.get("group_id")
        others = [
            row
            for row in (payload.get("elsewhere") or {}).get("items") or []
            if (row.get("listing_id") or row.get("group_id")) != listing_key
        ]
        if others:
            lines.append(f"Also listed in {_plural(len(others), 'other store')}.")
        if listing_key or listing.get("id"):
            lines.append(f"SellerClaw listing id {listing_key or listing.get('id')}.")
    else:
        search = payload.get("listings") or {}
        items = search.get("items") or []
        total = search.get("total")
        filters = payload.get("filters") or {}
        query = filters.get("query")
        states = filters.get("sale_state") or []
        # Said with the filter it answers, so "which aren't selling?" gets "none are" when that is
        # the truth, not "0 listings" read as an empty store.
        narrowed = " or ".join(str(state).replace("_", " ") for state in states)
        if narrowed and not items:
            return f"No listings are {narrowed}. {_SHOWN_TO_THE_OWNER}"
        if query and not items:
            return (
                f'No listing matches "{query}". A product in the catalog that was never listed is '
                f"found with sellerclaw_products. {_SHOWN_TO_THE_OWNER}"
            )
        head = (
            f"Showing {len(items)} of {total} listings"
            if isinstance(total, int) and total > len(items)
            else _plural(len(items), "listing")
        )
        if query:
            head += f' matching "{query}"'
        lines = [head + (f" that are {narrowed}." if narrowed else ".")]
        not_selling = sum(1 for row in items if row.get("sale_state") == "not_selling")
        out_of_stock = sum(1 for row in items if row.get("sale_state") == "out_of_stock")
        parts = [
            part
            for part in (
                f"{not_selling} not selling" if not_selling else None,
                f"{out_of_stock} out of stock" if out_of_stock else None,
            )
            if part
        ]
        if parts:
            lines.append(f"Among them, {' and '.join(parts)}.")
        products = {row.get("product_id") for row in items}
        if len(items) > 1 and len(products) == 1 and None not in products:
            # One product in several stores: the product card shows all of them at once, with
            # the supplier — offered, not opened, since the owner asked about a listing.
            lines.append(
                f"All of them are one catalog product; sellerclaw_products(product="
                f'"{products.pop()}") shows it with its supplier and every store on one card.'
            )
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


def _summarize_order(payload: dict[str, Any]) -> str:
    order = payload.get("order") or {}
    name = order.get("remote_order_name") or order.get("remote_order_id") or "The order"
    store = order.get("store_name")
    status = (order.get("status") or "").replace("_", " ")
    lines = [f"Order {name}" + (f" from {store}" if store else "") + (f": {status}." if status else ".")]
    total = _money(order.get("total_revenue"), order.get("currency"))
    items = order.get("line_items") or []
    if total is not None:
        lines.append(f"Total {total} for {_plural(len(items), 'item')}.")
    tracking = order.get("tracking_number")
    if tracking:
        carrier = order.get("tracking_carrier")
        lines.append(f"Tracking {tracking}" + (f" ({carrier})." if carrier else "."))
    label = order.get("shipping_label") or {}
    if label:
        title = f"{label.get('carrier_name') or ''} {label.get('service_name') or ''}".strip()
        state = {"purchasing": "being issued", "failed": "not bought"}.get(label.get("status") or "")
        price = _money(label.get("amount"), label.get("currency"))
        lines.append(
            f"Shipping label {title}"
            + (f" ({price})" if price and not state else "")
            + (f", {state}" if state else "")
            + (", a Shippo test label" if label.get("test") else "")
            + "."
        )
    elif (order.get("shipping_label_offer") or {}).get("available"):
        lines.append("The seller ships it themselves; a label can be bought (shipping-labels quote).")
    if order.get("has_unresolved_items"):
        lines.append("Some items are not matched to a supplier yet.")
    if order.get("id"):
        # So a follow-up ("add the tracking to it") acts on this order without searching again.
        lines.append(f"SellerClaw order id {order['id']}.")
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


_SALE_STATE_WORDS = (
    ("selling", "selling"),
    ("out_of_stock", "out of stock"),
    ("not_selling", "not selling"),
    ("not_published", "not published"),
)


def _variation_value(product: dict[str, Any], variation: dict[str, Any], key: str) -> Any:
    """A variation's figure, from the variation or — when every variation agrees on it — from the
    product's ``variation_common``, where the API states it once."""
    if key in variation:
        return variation[key]
    return (product.get("variation_common") or {}).get(key)


def _cost_range(product: dict[str, Any]) -> str | None:
    """What one unit costs from the supplier — the card's own figure, so the two never disagree.

    In the supplier's currency, and nothing when the variations are quoted in more than one.
    Delivered cost only when every priced variation has it (a range mixing delivered and bare
    prices compares nothing), and said "with shipping" only when there is shipping in it.
    """
    priced = [
        variation
        for variation in product.get("variations") or []
        if _variation_value(product, variation, "purchase_price") is not None
    ]
    currencies = {
        currency
        for variation in priced
        if (currency := _variation_value(product, variation, "purchase_currency"))
    }
    if not priced or len(currencies) > 1:
        return None
    delivered = all(
        _variation_value(product, variation, "landed_cost") is not None for variation in priced
    )
    key = "landed_cost" if delivered else "purchase_price"
    costs = [Decimal(str(_variation_value(product, variation, key))) for variation in priced]
    freight = any(
        Decimal(str(_variation_value(product, variation, "shipping_cost") or 0)) > 0
        for variation in priced
    )
    currency = next(iter(currencies), None)
    low, high = _money(str(min(costs)), currency), _money(str(max(costs)), currency)
    said = low if low == high else f"{min(costs)}–{high}"
    return f"{said} with shipping" if delivered and freight else said


def _summarize_products(payload: dict[str, Any]) -> str:
    product = payload.get("product")
    if product:
        lines = [f'"{product.get("name") or "The product"}" (SellerClaw product id {product.get("id")}).']
        listings = payload.get("listings")
        if isinstance(listings, dict):
            items = listings.get("items") or []
            if not items:
                lines.append("It is not listed in any store.")
            else:
                stores = {row.get("sales_channel_id") for row in items}
                states = [row.get("sale_state") for row in items]
                parts = [
                    f"{states.count(state)} {words}"
                    for state, words in _SALE_STATE_WORDS
                    if states.count(state)
                ]
                lines.append(
                    f"{_plural(len(items), 'listing')} in {_plural(len(stores), 'store')}"
                    + (f": {', '.join(parts)}." if parts else ".")
                )
        supplier = product.get("supplier_name")
        cost = _cost_range(product)
        variations = product.get("variations") or []
        stock = sum(int(variation.get("available_quantity") or 0) for variation in variations)
        facts = [
            fact
            for fact in (
                f"supplier {supplier}" if supplier else None,
                f"cost {cost}" if cost else None,
                f"{stock} in stock" if variations else None,
            )
            if fact
        ]
        if facts:
            said = ", ".join(facts)
            lines.append(f"{said[0].upper()}{said[1:]}.")
        problems = (payload.get("problems") or {}).get("items") or []
        if problems:
            lines.append(f"{_plural(len(problems), 'marketplace problem')} on its listings.")
    else:
        found = payload.get("products") or {}
        items = found.get("items") or []
        total = found.get("total")
        query = (payload.get("filters") or {}).get("query")
        if not items:
            if query:
                return (
                    f'Nothing in the catalog matches "{query}". A listing imported from a store is '
                    f'not always in the catalog; sellerclaw_listings(query="{query}") searches the '
                    f"listings. {_SHOWN_TO_THE_OWNER}"
                )
            return f"The catalog is empty. {_SHOWN_TO_THE_OWNER}"
        head = (
            f"Showing {len(items)} of {total} catalog products"
            if isinstance(total, int) and total > len(items)
            else _plural(len(items), "catalog product")
        )
        lines = [head + (f' matching "{query}"' if query else "") + "; the owner can open one."]
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


def _days_missing_from_ads(accounts: list[dict[str, Any]]) -> list[str]:
    """A total that starts in the middle of the period, said so: it reads like the whole and is smaller."""
    said: list[str] = []
    for row in accounts:
        account = row.get("account") or {}
        name = account.get("display_name")
        if not name or not row.get("metrics") or row.get("metrics_window_days"):
            continue  # not in the totals, so nothing is missing from them
        for gap in row.get("figures_gaps") or []:
            since = gap.get("date_from")
            if not since:
                continue
            whose = f"{name}, {gap['product']}" if gap.get("product") else name
            said.append(
                f"Too small: some figures from before {since} are missing ({whose})."
                if gap.get("reason") == "missing"
                else f"Not the whole period: figures start on {since} ({whose})."
            )
    return said


def _summarize_ads(payload: dict[str, Any]) -> str:
    overview = payload.get("overview") or {}
    accounts = overview.get("accounts") or []
    if not accounts:
        return f"No ad accounts are connected. {_SHOWN_TO_THE_OWNER}"
    days = overview.get("window_days")
    lines = [f"Ads, last {days} days." if days else "Ads."]
    # Said outright, because the card lists only running and paused campaigns: a model reading
    # "spent $43" beside "2 running" credits the two with a spend that ended campaigns made.
    if overview.get("totals"):
        lines.append("Totals cover every campaign that ran in the window, ended ones included.")
    # One sentence per currency: the totals are kept apart on purpose, and adding them here would
    # put a number in the model's mouth that the card itself refuses to show.
    for total in overview.get("totals") or []:
        metrics = total.get("metrics") or {}
        currency = total.get("currency")
        spend = _money(metrics.get("spend"), currency)
        if spend is None:
            continue
        sales = metrics.get("conversion_value")
        lines.append(
            f"Spent {spend}, {_money(sales, currency)} in sales from ads."
            if sales
            else f"Spent {spend}."
        )
    lines.extend(_days_missing_from_ads(accounts))
    running = sum(
        1 for campaign in (payload.get("campaigns") or {}).get("items") or []
        if campaign.get("status") == "enabled"
    )
    if running:
        lines.append(f"{_plural(running, 'campaign')} running now.")
    expired = [
        (row.get("account") or {}).get("display_name")
        for row in accounts
        if (row.get("account") or {}).get("status") == "token_expired"
    ]
    if expired:
        lines.append(f"Needs reconnecting: {', '.join(name for name in expired if name)}.")
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


#: A connection the owner has to act on, and what it needs, in the words the card uses.
_CONNECTION_TROUBLE = {
    "credentials_invalid": "needs reconnecting",
    "provider_suspended": "switched off by the platform",
}

#: The sections the connections card lists connections under, as ``view`` names them — the same split
#: the screen draws (``screens/Connections/connections.ts`` in the web app).
_CONNECTION_SECTIONS = ("stores", "ads", "suppliers", "email", "research")
#: The screens the connections card opens on: every connection, only what needs fixing, or a section.
_CONNECTION_VIEWS = ("all", "needs_fixing", *_CONNECTION_SECTIONS)


def _connection_section(kind: str) -> str:
    if kind.endswith("_store"):
        return "stores"
    if kind in {"google_ads", "facebook_ads", "ebay_promoted"}:
        return "ads"
    if kind.startswith("supplier_"):
        return "suppliers"
    if kind in {"klaviyo_email", "email_mailbox", "social_dm"}:
        return "email"
    if kind.startswith("research_"):
        return "research"
    return "other"


def _summarize_connections(payload: dict[str, Any]) -> str:
    # A section's screen is about that section: the model should not talk about an ad account
    # while the owner looks at their stores.
    view = (payload.get("filters") or {}).get("view") or "all"
    section = view if view in _CONNECTION_SECTIONS else None
    trouble: list[str] = []
    working = 0
    for group in payload.get("integrations") or []:
        if section is not None and _connection_section(str(group.get("kind") or "")) != section:
            continue
        service = group.get("display_name") or group.get("kind")
        for connection in group.get("connections") or []:
            name = connection.get("custom_name") or connection.get("name")
            status = connection.get("status")
            if status in _CONNECTION_TROUBLE:
                trouble.append(f"{name} ({service}) {_CONNECTION_TROUBLE[status]}")
            elif connection.get("setup_warning"):
                trouble.append(f"{name} ({service}) has setup unfinished")
            elif status == "active":
                working += 1
    if trouble:
        lines = [f"{_plural(len(trouble), 'connection')} need the owner: {'; '.join(trouble)}."]
        if working:
            lines.append(f"{working} working.")
        # The one thing the model must not try: a marketplace sign-in cannot be done on their behalf.
        lines.append("Fixing one happens on the SellerClaw website; the card links to the exact page.")
    elif working:
        lines = ["The one connection is working." if working == 1 else f"All {working} connections are working."]
    else:
        lines = ["Nothing is connected yet."]
    if section is not None:
        lines.insert(0, f"The {section} section of the connections.")
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def _credits(value: Any) -> str | None:
    """A credit figure as the card shows it: whole and grouped, "12,360"."""
    amount = _decimal(value)
    return None if amount is None else f"{round(amount):,}"


def _day(value: Any) -> str | None:
    """The date part of an ISO timestamp — the model needs the day, not the second."""
    return value[:10] if isinstance(value, str) and len(value) >= 10 else None


def _plan_name(tier_name: Any, tier_id: Any) -> str:
    """"Pro" from the catalogue's "Pro — 20,000 credits / month", as the billing page shortens it."""
    name = str(tier_name or "").split(" — ", 1)[0].strip()
    return name or str(tier_id or "").capitalize()


def _is_free_tier(tier_id: Any) -> bool:
    return str(tier_id or "").lower() in ("free", "trial")


#: What happens at zero credits, by the owner's billing preference.
_WHEN_OUT = {
    "soft_block": "When credits run out, work that spends them waits for more.",
    "auto_upgrade": "When credits run out, the plan moves up to the next one.",
}


def _spent(billing: dict[str, Any]) -> list[str]:
    """This period's biggest credit spends, as "Images 1,200"."""
    return [
        f"{item.get('label')} {_credits(item.get('credits'))}"
        for item in (billing.get("usage") or {}).get("categories") or []
        if _credits(item.get("credits")) not in (None, "0")
    ][:3]


def _summarize_credits(billing: dict[str, Any]) -> str:
    """The billing summary where our plans may not be sold (ChatGPT): the credits and nothing else.

    OpenAI's rules forbid a plugin to show plans, prices or upgrades — so no plan name, no price, no
    automatic top-up and no "subscribe": what the account has, never what it could buy.
    """
    balance = billing.get("balance") or {}
    period = balance.get("active_period")
    trial = balance.get("assistant_trial") or {}
    lines: list[str] = []
    if trial.get("status") == "active":
        ends = _day(trial.get("ends_at"))
        lines.append("SellerClaw is on its free trial for AI assistants" + (f" until {ends}" if ends else "") + ".")
    elif trial.get("status") == "ended":
        lines.append("The free trial for AI assistants is over, so SellerClaw is paused here.")
    if balance.get("subscription_state") == "frozen":
        lines.append("SellerClaw is paused for this account because the last payment failed.")

    left, limit, used = (
        _credits(period.get(key)) if isinstance(period, dict) else None
        for key in ("balance", "credit_limit", "credits_used")
    )
    if isinstance(period, dict) and left is not None and (_decimal(period.get("credit_limit")) or 0) > 0:
        credit_line = f"{left} credits left of {limit}" + (f" ({used} used)" if used is not None else "")
        if _day(period.get("period_end")):
            credit_line += f"; they reset {_day(period.get('period_end'))}"
        lines.append(credit_line + ".")
        if period.get("is_exhausted"):
            lines.append("Credits are used up.")
    else:
        lines.append("No credits on this account.")

    spent = _spent(billing)
    if spent:
        lines.append(f"Spent this period: {', '.join(spent)}.")
    lines.append(_NOT_SOLD_HERE)
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


#: The last word of a billing summary inside ChatGPT.
_NOT_SOLD_HERE = (
    "The plan and credits are managed in SellerClaw, not in this app. Don't quote prices or suggest a plan."
)


def _summarize_billing(payload: dict[str, Any]) -> str:
    billing = payload.get("billing") or {}
    # Inside ChatGPT the server says ``in_app_offers: false``: OpenAI's rules forbid naming plans,
    # prices or a way to buy there.
    if billing.get("in_app_offers") is False:
        return _summarize_credits(billing)
    balance = billing.get("balance") or {}
    stage = balance.get("subscription_state")
    period = balance.get("active_period")
    offer = balance.get("intro_offer") or {}
    lines: list[str] = []

    # A free period with no allowance is an account without a plan, not an empty plan: the web
    # billing page draws it that way, and "0 of 0 credits used" would tell the model a plan exists.
    # So is an old free trial that ran dry once the server sends the assistant trial: that block
    # only comes where no plan grants access.
    if (
        period is None
        or balance.get("assistant_trial")
        or (_is_free_tier(period.get("tier_id")) and (_decimal(period.get("credit_limit")) or 0) <= 0)
    ):
        trial = balance.get("assistant_trial") or {}
        plan_offer = trial.get("plan") or {}
        if plan_offer.get("name") and plan_offer.get("price_usd") is not None:
            plan_line = f"the {plan_offer.get('name')} plan (${plan_offer.get('price_usd')}/month)"
        else:
            plan_line = "a plan"
        if trial.get("status") == "active":
            ends = _day(trial.get("ends_at"))
            lines.append(
                "SellerClaw is on its free trial for AI assistants"
                + (f" until {ends}" if ends else "")
                + f", with no credits; after it, {plan_line} keeps it working here."
            )
        elif trial.get("status") == "ended":
            lines.append(
                f"The free trial for AI assistants is over, so SellerClaw is paused here until the "
                f"owner subscribes to {plan_line}."
            )
        elif trial.get("status") == "available":
            # The billing card reads without starting anything; the next request does.
            days = trial.get("duration_days")
            lines.append(
                "No plan yet, so no credits. The free trial for AI assistants"
                + (f" ({days} days, no card)" if days else "")
                + f" starts with the next SellerClaw request; after it, {plan_line} keeps it "
                "working here."
            )
        elif trial:
            lines.append(
                "The subscription has ended: no plan and no credits. "
                if stage == "cancelled"
                else "No plan yet, so no credits. "
            )
            lines[-1] += f"Using SellerClaw from an assistant takes {plan_line}."
        else:
            lines.append(
                "The subscription has ended: no plan and no credits."
                if stage == "cancelled"
                else "No plan yet, so no credits."
            )
            if offer.get("price_usd") is not None:
                lines.append(f"The first month costs ${offer['price_usd']}.")
    else:
        if _is_free_tier(period.get("tier_id")):
            plan = "a free trial"
        else:
            plan = f"the {_plan_name(period.get('tier_name'), period.get('tier_id'))} plan"
            if period.get("tier_price_usd") is not None:
                plan += f" (${period['tier_price_usd']}/month)"
        state = {
            "frozen": "paused because the last payment failed; paying brings it back",
            "pending_cancellation": "set to end"
            + (f" on {_day(balance.get('subscription_ends_at'))}" if _day(balance.get("subscription_ends_at")) else "")
            + " without renewing",
            "trial_expired": "over",
            "cancelled": "cancelled",
        }.get(str(stage))
        lines.append(f"On {plan}, {state}." if state else f"On {plan}.")

        left, limit, used = (_credits(period.get(key)) for key in ("balance", "credit_limit", "credits_used"))
        if left is not None and limit is not None:
            credit_line = f"{left} credits left of {limit}" + (f" ({used} used)" if used is not None else "")
            trial_end = _day(period.get("trial_ends_at"))
            if trial_end:
                credit_line += f"; the trial ends {trial_end}"
            elif stage not in ("frozen", "pending_cancellation") and _day(period.get("period_end")):
                credit_line += f"; they reset {_day(period.get('period_end'))}"
            lines.append(credit_line + ".")
        if period.get("is_exhausted"):
            lines.append("Credits are used up.")

        change = balance.get("scheduled_change")
        if change:
            when = _day(change.get("effective_at")) or _day(period.get("period_end"))
            lines.append(
                f"Renews on the {_plan_name(change.get('tier_name'), change.get('tier_id'))} plan"
                + (f" from {when}." if when else " next period.")
            )

        spent = _spent(billing)
        if spent:
            lines.append(f"Spent this period: {', '.join(spent)}.")

        if stage == "active" and not _is_free_tier(period.get("tier_id")):
            preferences = billing.get("preferences") or {}
            strategy = preferences.get("exhaustion_strategy")
            pack = billing.get("auto_top_up_pack")
            if strategy == "auto_top_up" and pack:
                lines.append(
                    f"When credits run out, {_credits(pack.get('credits'))} more are bought for "
                    f"${pack.get('price_usd')}, "
                    f"up to {preferences.get('auto_top_up_max_per_period')} times a period."
                )
            elif strategy in _WHEN_OUT:
                lines.append(_WHEN_OUT[strategy])

    # Payment is the one thing this surface cannot do, and the model must not promise it.
    lines.append(
        "Buying credits, changing the plan or settling a payment happens on the SellerClaw website; "
        "the card links there."
    )
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


_TASK_WORDS = {
    "image": "an image",
    "image_edit": "an image from photos",
    "video": "a video",
    "video_from_image": "a video from a photo",
    "speech": "a voice",
    "music": "music",
}

#: How long each kind of job usually takes, said when the card is still waiting on it.
_JOB_WAITS = {
    "image": "an image under a minute",
    "video": "a video one to three minutes",
    "speech": "a voice a few seconds",
    "music": "music about a minute",
    "voice_over": "a voice-over a minute or two",
    "dub_prepare": "a dub draft one to three minutes",
    "dub": "a dub a few minutes",
    "video_edit": "an edit a minute or two",
    "html_video": "a video from a page a minute or two",
    "html_image": "a picture from a page under a minute",
}


def _summarize_media_jobs(payload: dict[str, Any], wording: CardWording = RUNNER_WORDING) -> str:
    jobs = [job for job in payload.get("jobs") or [] if isinstance(job, dict)]
    lines: list[str] = []
    ready = [job for job in jobs if job.get("status") == "succeeded" and job.get("result_url")]
    failed = [job for job in jobs if job.get("status") == "failed"]
    working = [job for job in jobs if job.get("status") in ("queued", "running")]
    if ready:
        links = "; ".join(_ready_words(job) for job in ready)
        lines.append(f"Ready: {links}.")
    for job in failed:
        reason = job.get("error") or "no reason given"
        lines.append(f"The {job.get('kind')} failed: {reason}.")
    if working:
        # The card polls on its own. Checking again from here only spends the owner's turn.
        kinds = list(dict.fromkeys(str(job.get("kind")) for job in working))
        waits = ", ".join(_JOB_WAITS.get(kind, f"a {kind} a few minutes") for kind in kinds)
        lines.append(
            f"{_plural(len(working), 'job')} still working ({waits}). On a SellerClaw card each one "
            "fills in as it finishes, so end your turn instead of checking again; a client without cards "
            f"reads it with {wording.read_media_job}."
        )
    missing = len(payload.get("asked") or []) - len(jobs)
    if missing > 0:
        lines.append(f"{_plural(missing, 'job')} asked for {'is' if missing == 1 else 'are'} not this account's.")
    if not jobs:
        lines = ["None of these media jobs belongs to this account."]
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


def _ready_words(job: dict[str, Any]) -> str:
    """A finished job for you: its kind and link, with what came with it — a dub's subtitles, an edit's frames
    and what it adjusted, a draft's phrases and voices and what does not fit."""
    words = f"{job.get('kind')} {job['result_url']}"
    if job.get("subtitles_url"):
        words += f" (subtitles {job['subtitles_url']})"
    if job.get("storyboard_url"):
        words += f" (frames {job['storyboard_url']})"
    checks = [str(item) for item in job.get("checks") or []]
    if checks:
        words += f" — adjusted while editing: {' '.join(checks)}"
    draft = job.get("draft")
    if isinstance(draft, dict):
        phrases = [item for item in draft.get("phrases") or [] if isinstance(item, dict)]
        speakers = ", ".join(
            f"{item.get('id')}: {item.get('voice_name') or item.get('voice')}"
            for item in draft.get("speakers") or []
            if isinstance(item, dict)
        )
        long = [str(item.get("index")) for item in phrases if float(item.get("overflow_seconds") or 0) > 0.05]
        into = f"into {draft.get('target_language')}: {_plural(len(phrases), 'phrase')}"
        words += (
            f" — dub draft {draft.get('draft_id')} {into}"
            + (f", voices {speakers}" if speakers else "")
            + (f"; phrases {', '.join(long)} run past their place" if long else "")
            + ". The card shows it to the owner to read and listen to; changes and the dub go through you, at the "
            "price the card shows."
        )
    return words


def _summarize_media_library(payload: dict[str, Any]) -> str:
    library = payload.get("library") or {}
    files = [item for item in library.get("files") or [] if isinstance(item, dict)]
    totals = library.get("totals") or {}
    offset = int(library.get("offset") or 0)
    query = (payload.get("filters") or {}).get("query")
    matching = f" matching “{query}”" if query else ""
    counts = [
        _plural(int(totals[kind]), "sound" if kind == "audio" else kind)
        for kind in _LIBRARY_KINDS
        if totals.get(kind)
    ]
    links = "; ".join(
        f"{item.get('filename')} {item.get('download_url')}" for item in files[:_LINKS_TOLD]
    )
    if not files:
        what = "No older" if offset else "No"
        lines = [f"{what} images, videos or sounds in the library{matching}."]
    elif offset:
        lines = [f"Older files in the library{matching}, from number {offset + 1}, newest first: {links}."]
    else:
        lines = [f"The library{matching}: {' and '.join(counts)}, newest first.", f"Newest: {links}."]
    if isinstance(library.get("next"), int):
        lines.append(f"Older ones follow from offset {library['next']}.")
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


def _media_kind(item: dict[str, Any]) -> str:
    """A file read from the combined list, by its type: the card draws a video or a sound as a player."""
    content_type = str(item.get("content_type") or "")
    if content_type.startswith("video/"):
        return "video"
    return "audio" if content_type.startswith("audio/") else "image"


def _summarize_media(payload: dict[str, Any], wording: CardWording = RUNNER_WORDING) -> str:
    if "jobs" in payload:
        return _summarize_media_jobs(payload, wording)
    return _summarize_media_library(payload)


def _summarize_media_studio(payload: dict[str, Any], wording: CardWording = RUNNER_WORDING) -> str:
    draft = payload.get("draft") or {}
    defaults: list[str] = []
    for group in (payload.get("models") or {}).get("tasks") or []:
        first = next((m for m in group.get("models") or [] if m.get("is_default")), None)
        if first is not None and group.get("task") != "lipsync":
            defaults.append(f"{group.get('task')}: {first.get('name')}")
    if draft.get("section") == _FILES_SECTION:
        picked = len(draft.get("files") or [])
        lines = [
            "The media studio is open on the owner's own files"
            + (f", {_plural(picked, 'file')} picked" if picked else "")
            + ". They tick the photos, videos and sounds to work from, in order, and press Ask in chat: that "
            "reaches you as their message naming the files, with each file's link beside it. Then make the "
            "finished picture or video from them yourself."
        ]
    else:
        task = draft.get("task") or "image"
        lines = [f"The media studio is open on {_TASK_WORDS.get(task, task)}."]
        if defaults:
            lines.append(f"Default models — {'; '.join(defaults)}.")
        lines.append(
            "The owner makes an image, a video, a voice or music there. Generate starts it from the card with "
            "their words as written — you are told what started, and its link once it is ready. Ask in chat "
            f"reaches you as a message from them: {wording.run_studio_request}. Their own files are on the "
            "card's From my files tab, to pick for you to put together. Generate nothing until they ask."
        )
    lines.append(_SHOWN_TO_THE_OWNER)
    return " ".join(lines)


def _result(payload: dict[str, Any], summary: str) -> Any:
    from mcp.types import CallToolResult, TextContent

    return CallToolResult(
        content=[TextContent(type="text", text=summary)],
        structured_content=payload,
    )


#: The Agent API's refusals of an account that may not use SellerClaw from an assistant right now —
#: its free trial ended, its subscription did, or its payment failed. They arrive as 402s with the
#: owner-facing message, the button label and the page that fixes it.
_PLAN_REFUSAL_CODES = frozenset(
    {"assistant_trial_ended", "subscription_ended", "subscription_frozen", "plan_required"}
)


class _PausedForPlan(Exception):
    """SellerClaw is paused for this account; carries what the card draws instead of its data.

    Two texts: ``paywall`` is the card's, in the owner's words; ``relay`` is the server's message
    for you to pass on, which speaks about the owner and says what not to try.
    """

    def __init__(self, paywall: dict[str, str]) -> None:
        card = dict(paywall)
        self.relay = card.pop("relay", "") or card["message"]
        super().__init__(self.relay)
        self.paywall = card


def _paywall_from(exc: CliError) -> dict[str, str] | None:
    """The paywall a refusal describes, or None when it is any other refusal."""
    if exc.status != 402 or not isinstance(exc.details, dict):
        return None
    detail = exc.details.get("detail")
    if not isinstance(detail, dict) or detail.get("code") not in _PLAN_REFUSAL_CODES:
        return None
    message = detail.get("message")
    relay = message if isinstance(message, str) and message else exc.message
    # The card is read by the owner: ``message`` speaks about them, to you.
    owner_message = detail.get("owner_message")
    return {
        "code": str(detail["code"]),
        "message": owner_message if isinstance(owner_message, str) and owner_message else relay,
        "relay": relay,
        "label": str(detail.get("action") or "Open billing"),
        "url": str(detail.get("url") or ""),
    }


def _answer_paused(tool: Callable[..., Any]) -> Callable[..., Any]:
    """Turn "SellerClaw is paused for this account" into an answer, not a failure.

    The card then draws the pause with a button to the page that lifts it, and you get the server's
    words to pass on — as an error it would read to the card as "could not be drawn".
    """

    @functools.wraps(tool)
    def _tool(*args: Any, **kwargs: Any) -> Any:
        try:
            return tool(*args, **kwargs)
        except _PausedForPlan as paused:
            return _result({"paywall": paused.paywall}, paused.relay)

    return _tool


def _shaped(
    tool: Callable[..., Any], name: str, shape: Callable[[str, dict[str, Any]], dict[str, Any]] | None
) -> Callable[..., Any]:
    """Hand over the payload as ``shape`` cuts it, where this server cuts it at all."""
    if shape is None:
        return tool
    from mcp.types import CallToolResult

    @functools.wraps(tool)
    def _tool(*args: Any, **kwargs: Any) -> Any:
        result = tool(*args, **kwargs)
        if not isinstance(result, CallToolResult) or not isinstance(result.structured_content, dict):
            return result
        return result.model_copy(update={"structured_content": shape(name, result.structured_content)})

    return _tool


def _ending_in(tool: Callable[..., Any], ending: str) -> Callable[..., Any]:
    """End the tool's summary with this server's sentence about the card instead of the default one."""
    if ending == _SHOWN_TO_THE_OWNER:
        return tool
    from mcp.types import CallToolResult, TextContent

    @functools.wraps(tool)
    def _tool(*args: Any, **kwargs: Any) -> Any:
        result = tool(*args, **kwargs)
        if not isinstance(result, CallToolResult):
            return result
        content = [
            TextContent(type="text", text=block.text.replace(_SHOWN_TO_THE_OWNER, ending))
            if isinstance(block, TextContent)
            else block
            for block in result.content
        ]
        return result.model_copy(update={"content": content})

    return _tool


@contextmanager
def _refusals_in_their_own_words() -> Iterator[None]:
    """Let the Agent API's refusal reach the card instead of a generic failure.

    The SDK repeats the message of a ``ToolError`` to the client and replaces anything else with
    "Error executing tool <name>". That difference is the whole value of some of these answers: a
    channel refusing an order tells the seller which command would create the shipment first, and
    an approval refused for a caller the owner has not trusted tells them where to grant it.
    Swallowing those into a generic failure leaves a screen with a red box and no way forward.
    """
    from mcp.server.mcpserver.exceptions import ToolError

    try:
        yield
    except CliError as exc:
        paywall = _paywall_from(exc)
        if paywall is not None:
            raise _PausedForPlan(paywall) from exc
        raise ToolError(str(exc)) from exc


# ---------------------------------------------------------------------------------------------
# The extension
# ---------------------------------------------------------------------------------------------

_STORE_SUMMARY_DESC = """\
How a store is doing, as an interactive card the owner can act on: revenue, orders, average order
value, profit and margin, with a revenue chart, best sellers and category mix in the full view. They
can switch the period on the card itself.

Prefer this over running an analytics command for the same question — it answers it and shows it.
The text you get back is a summary for you; the owner is reading the card.

`store` takes one store or several, each as the owner names it — the name they gave it, or its
platform when they have one store there — or by its id; omit it for every store on the account.
`period` is one of last_7d, last_30d, last_90d, this_month, last_month, this_year.\
"""

_ORDERS_DESC = """\
The order board as an interactive card: who is waiting, for how long, and for how much, oldest wait
first. The owner can switch the store and the status and open an order.

Prefer this over running an orders command for the same question, and pass the owner's own words —
do not look an order up first. `order` opens one order in full (its items, where it ships, the
supplier's order and the tracking): the number they quote (#1001), the marketplace's order id
(14-15000-75039) or the SellerClaw id. A number two stores share shows both to choose from.
`query` narrows the board to orders matching the buyer's name or email, a SKU or item title, or
part of a number — and opens the order itself when only one matches. `store` narrows it to one
store: the owner's name for it, its platform when they have one store there, or its id. `status`
opens on one status; omit everything for the whole board across every store.
`sort` is which orders come first. By default (`waiting_first`) the board is a queue: the orders
waiting on someone, longest wait first, then the rest — its first row is the oldest open order, not
the latest. `newest` puts the newest orders first: for "my latest order" or "what came in today".
The board reads a page at a time; `offset` is where the next page starts, and the owner pages
through it on the card.

Open it also right after you ship, cancel or change an order: `order` with its id or number.\
"""

_ATTENTION_DESC = """\
What needs the owner right now, as an interactive card: the verdict (all clear, action needed,
urgent) and the queue of things only they can settle — a broken store connection, late shipments,
a supplier holding an order until it is paid, a marketplace refusing a listing, a request waiting
on their decision — with the week's figures in the full view.

Prefer this for "what needs me", "anything urgent" or "how is business today" over running
analytics commands. Rows that can only be settled on the SellerClaw website link to it; the owner
can hand any other row to you from the card, and it arrives as an ordinary message from them.\
"""

_LISTINGS_DESC = """\
Listings as an interactive card: which ones sell, which are out of stock or refused, and one of them
in full — photos, price, stock, whether a shopper can buy it and why not, what the marketplace
refused, and the same product in the owner's other stores.

Pass the owner's own words; do not look a listing up first. `query` finds listings by part of the
title, a SKU or the marketplace's item number, and opens the listing itself when only one matches.
Narrow a list by `store` — the owner's name for it, its platform when they have one store there, or
its id — or by `status` (draft, active, published, withdrawn, removed).
`sale_state` narrows it by whether a shopper can buy the listing — selling, out_of_stock,
not_selling (hidden, under review, refused or gone from the marketplace), not_published; pass
several. "Which listings aren't selling?" is `["out_of_stock", "not_selling"]`: a live listing
nobody can buy still has the status `active`, so `status` cannot answer it. `listing` opens one
listing by the id a list row carries.

Open it also right after you publish or change a listing: `listing` with the `listing_id` from that
answer, or `query` with its title or SKU.

For a product rather than one store's listing of it — what it is, who supplies it, where it is
listed — use `sellerclaw_products`. The card changes nothing; to change a listing, use the
listings commands.\
"""

_PRODUCTS_DESC = """\
A catalog product as an interactive card: what it costs from the supplier and how much they hold,
every store it is listed in with its price and whether it sells there, the supplier and its page,
and what the marketplaces refused — one card instead of a card per listing.

Prefer this for "tell me about X", "where is X listed", "who supplies X" or "how is X doing across
my stores". Pass the owner's own words as `query` — part of the name, or a SKU — and do not look
the product up first: one match opens the product, several show a list to choose from. `product`
opens one by the id a list row carries. With nothing passed, the newest products in the catalog.
Open it also right after you add or change a product: `product` with its id.

A listing imported from a store is not always in the catalog; when nothing matches, search the
listings (`sellerclaw_listings`). The card changes nothing; to change a product, use the catalog
commands.\
"""

_ADS_DESC = """\
Advertising across Google Ads, Meta Ads and eBay Promoted Listings as an interactive card: what was
spent, what it brought in and the return — one total per currency, never added across currencies —
and every running and paused campaign.

`days` is 7 (default), 30 or 90; `account` narrows the campaigns to one ad account id. Read from
SellerClaw's own daily copy of each platform, so it opens instantly; for live figures, or to change
a campaign, use the ads commands.\
"""

_CONNECTIONS_DESC = """\
Every connection the business runs on — stores, ad accounts, suppliers, email, research — as an
interactive card: whether each one works and, where the owner has to act, a link to the page on the
SellerClaw website that fixes it.

`view` picks the screen it opens on: `all` (the default) lists every connection by section,
`needs_fixing` only what the owner has to act on, and `stores`, `ads`, `suppliers`, `email` or
`research` one section. The owner can switch screens on the card.

Reconnecting a marketplace always happens on that page, signed in as the owner; you cannot do it for
them, and a connection the platform itself switched off will not come back by reconnecting.\
"""

_BILLING_DESC = """\
The owner's SellerClaw plan and credits as an interactive card: the plan and its state, the credits
left and when they reset, what this period's credits went on, and what happens when they run out.

Use it for "how many credits do I have", "what plan am I on", "what is using my credits" — and to
check the balance before starting something that costs a lot of credits, such as a video. Buying
credits, changing the plan or settling a failed payment happens on the SellerClaw website; the card
links to the right page, and you cannot do any of it for the owner.\
"""

_APPROVAL_DESC = """\
Show one thing waiting on the owner as an interactive card: what will happen, the details behind it,
and the buttons to approve or decline.

The owner answers on the card. Do not decide for them, and do not ask them to type the answer to you
instead.\
"""

_APPROVAL_DECIDE_DESC = """\
Record the owner's press on the approval card and hand the card back. Only the card's own buttons
call this: never call it yourself, not even when the owner says yes in the conversation — an answer
given in words is closed the way the approval card's description says.\
"""

_MEDIA_DESC = """\
The owner's media as an interactive card — the results just asked for, each filling itself in as it
finishes, or their library of pictures, videos and sounds. Every kind of job shows here: a generated
image or video, a voice, music, an edited video (with its frames and what was adjusted), a video or
a picture made from a page, a voice-over, a dubbed video (with its subtitles) and a dubbing draft —
the new soundtrack, each speaker's voice with a sample, the translation phrase by phrase with what
runs long, and the lip-sync price at each quality, for the owner to read and listen to.

After starting any of them, pass its job ids as `job` and end your turn: the card shows each result
as soon as it is ready and hands you its link with the owner's next message, so do not check the
jobs again yourself. Changing a draft and dubbing it go through you, in the owner's words. With no
`job`, the library: `category` is image, video or audio (omit it for all),
`query` narrows by words in the file name, each anywhere in it (a generated file is named after its
prompt's first words), and `offset` skips that many of the newest — the answer's `library.next` is
where the next page starts, present while older files remain. From a finished result the owner
can open the studio in the card — to change an image, make a video from it, or make a video again
with changes — and what they start there is reported to you.\
"""

_MEDIA_STUDIO_DESC = """\
The media studio as an interactive card, in two halves. Generate: the owner makes an image, a video,
a voice (a text in a voice they listen to first) or a piece of music, choosing the settings and a
price-and-quality tier, each priced in credits; the Generate button starts it from the card with
their words as written — you are told what started, and its link when it is ready — and Ask in chat
reaches you as their message, for you to improve and run. From my files: the owner ticks their own
photos, videos and sounds in order (or uploads new ones) and asks you in the chat to put them
together — you get the files' links beside their message and make the finished file yourself.

Open it when the owner wants to choose the quality, the price, the voice or the settings themselves,
or to pick their own files — and, in the Claude app (claude.ai, desktop, mobile), for every new image,
video or piece of music: there the app's safety check refuses an assistant that starts one itself, and
the owner's own Generate press is what makes it, so fill in your prompt and their settings and let them
press it. Elsewhere, make it straight away with the default model. Carry over what the conversation
already says: `task` (image, image_edit, video, video_from_image, speech, music),
`prompt`, `model`, `params` (that model's settings, e.g. {"aspect_ratio": "9:16"}; a voice's
{"voice": id}; music's {"duration_seconds": 30}), and `reference`, the URL of a photo to work from —
or a list of them. `task` "files" opens From my files with the links in `reference` already picked.
To change a finished image, open it with its own link as the reference.\
"""

_MEDIA_SET_DEFAULT_DESC = """\
Record the owner's press of "Make default" on the studio card and hand back the models. Only the
card's button calls this: never call it yourself.\
"""

_MEDIA_UPLOAD_DESC = """\
Store the photo the owner chose on the studio card in their files and hand back its link. Only the
card's Upload button calls this: never call it yourself, and never send a file as base64 text. A file
on the owner's computer goes up through a one-time link (`files upload-link`), a file on the web by
its address (`files from-url`).\
"""

_MEDIA_GENERATE_DESC = """\
Start what the owner set up on the studio card, on their own press of Generate — an image or a video
(`count` of it to choose from, up to 4 images or 3 videos, each its own job and charge), a voice
(ready in this call) or a piece of music — and hand back the jobs for the card to follow. Only the
card's Generate button calls this: never call it yourself.\
"""


def build_extension(client_for_tool: ClientFactory, wording: CardWording = RUNNER_WORDING) -> Any:
    """The MCP Apps extension: the screens in :data:`SCREENS` and the tools bound to them.

    ``client_for_tool`` builds an Agent API client carrying whoever is on the other end of this
    request — passed in rather than imported so this module never has to know how the server
    authenticates. ``wording`` says how the cards name the tools beside them on this server.

    Registration order matters: the SDK checks every tool's ``resource_uri`` against the registered
    resources when the server is constructed, so a screen that is never registered fails at startup
    instead of on someone's card.
    """
    from mcp.server.apps import Apps, ResourceCsp
    from mcp.server.extension import ToolBinding
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.server.mcpserver.resources import FunctionResource
    from mcp.types import ToolAnnotations

    class CardApps(Apps):
        """``Apps``, plus the tools only a card calls — its buttons, hidden from the model.

        The SDK's ``Apps.tool`` binds every tool to a screen. A tool hidden from the model opens no
        screen of its own: it answers the card whose button called it. Bound anyway, ChatGPT lists
        it as "private tools can't render their widgets", so these carry only their visibility.
        """

        def __init__(self) -> None:
            super().__init__()
            self._card_only: list[ToolBinding] = []

        def card_only_tool(self, **tool_kwargs: Any) -> Callable[[Callable[..., Any]], Any]:
            def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
                self._card_only.append(
                    ToolBinding(fn=fn, meta={"ui": {"visibility": ["app"]}}, kwargs=tool_kwargs)
                )
                return fn

            return decorator

        def tools(self) -> Sequence[ToolBinding]:
            return [*super().tools(), *self._card_only]

    apps = CardApps()

    def card_tool(**options: Any) -> Callable[[Callable[..., Any]], Any]:
        """``apps.tool`` for a card: a paused account answers with the paywall, not an error.

        A button's tool (``visibility=["app"]``) keeps its ``resource_uri`` here for the reader —
        which card presses it — and is registered without one (see ``CardApps``).
        """
        options["description"] = wording.descriptions.get(options["name"], options["description"])

        def register(tool: Callable[..., Any]) -> Any:
            answered = _shaped(
                _ending_in(_answer_paused(tool), wording.shown_to_the_owner),
                options["name"],
                wording.shape_payload,
            )
            if options.get("visibility") == ["app"]:
                return apps.card_only_tool(
                    **{key: value for key, value in options.items() if key not in {"resource_uri", "visibility"}}
                )(answered)
            return apps.tool(**options)(answered)

        return register
    csp = ResourceCsp(
        # The screens make no requests of their own: everything they need arrives from the host,
        # and everything they do goes back through it as a tool call. Stated as an empty list
        # rather than left unset so the intent is on the record.
        connect_domains=[],
        resource_domains=[apps_base(), media_base(), *_IMAGE_CDN_DOMAINS],
    )
    resource_meta = {
        "ui": {
            "csp": csp.model_dump(by_alias=True, exclude_none=True),
            # The screens draw their own frame; a second one from the host would double it.
            "prefersBorder": False,
        },
        # The same policy under ChatGPT's own key, in its snake_case names. Its docs call ``ui.csp``
        # the standard, but a published ChatGPT app has been seen taking the policy only from here
        # and otherwise applying a default that blocks every outside script — a blank card that
        # developer mode never shows, because it enforces no policy at all ("CSP off"). Dumped from
        # the one object so the two cannot drift.
        "openai/widgetCSP": csp.model_dump(exclude_none=True),
        # Where the screens are hosted, which the plugin directory requires of a plugin with UI.
        # Only under ChatGPT's key: every host reads ``ui.domain``, and Claude accepts nothing there
        # but its own ``<hash>.claudemcpcontent.com`` — our origin in it would break Claude's cards.
        "openai/widgetDomain": apps_base(),
    }
    for screen in SCREENS:
        apps.add_resource(
            FunctionResource(
                uri=resource_uri(screen),
                name=f"sellerclaw-{screen}",
                title=f"SellerClaw {screen.replace('-', ' ')}",
                description=f"The interactive SellerClaw {screen.replace('-', ' ')} screen.",
                mime_type="text/html;profile=mcp-app",
                # ``FunctionResource`` calls this at read time, on a worker thread — the fetch never
                # blocks the event loop, and listing resources costs nothing.
                fn=lambda screen=screen: fetch_document(screen),  # type: ignore[misc]
                meta=resource_meta,
            )
        )

    def _reads_only(title: str) -> ToolAnnotations:
        return ToolAnnotations(
            title=title,
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            # Unlike the discovery tools, these reach the owner's account.
            open_world_hint=True,
        )

    def _acts(title: str, *, destructive: bool) -> ToolAnnotations:
        return ToolAnnotations(
            title=title,
            read_only_hint=False,
            # An approval sets the approved change going — new prices, a payment, ad spend — which
            # is hard to take back; picking a default model is not. Repeating either is refused or
            # changes nothing: an answered request is already answered.
            destructive_hint=destructive,
            idempotent_hint=True,
            open_world_hint=True,
        )

    def _store_selection(client: Client, store: str | list[str] | None) -> str | list[str] | None:
        """The stores a summary covers, as ids — each named by the owner's words or by its id.

        The card sends ids back on every period switch, so ids alone skip reading the stores.
        """
        given = [store] if isinstance(store, str) else list(store or [])
        words = [word for word in (_words(value) for value in given) if word is not None]
        if not words or any(word.casefold() == "all" for word in words):
            return None
        if all(_is_uuid(word) for word in words):
            ids = words
        else:
            stores = _store_identities(client)
            ids = [str(_store_id(word, stores)) for word in words]
        ids = list(dict.fromkeys(ids))
        return ids[0] if len(ids) == 1 else ids

    def _read_store_summary(
        client: Client, store: str | list[str] | None, period: str | None
    ) -> dict[str, Any]:
        primary, extra = _one_or_many(_store_selection(client, store))
        window = _query(period=period)
        metrics = client.request(
            "GET",
            f"/agent/analytics/stores/{primary}/metrics",
            # Marketplace fees are what turns "revenue" into money the owner keeps; the card drops
            # the profit tiles rather than showing a gross figure as if it were net.
            params={**window, "with_fees": True, **({"store": extra} if extra else {})},
            read_only=True,
        )
        timeseries = client.request(
            "GET",
            f"/agent/analytics/stores/{primary}/timeseries",
            params={**window, "granularity": "week", **({"store": extra} if extra else {})},
            read_only=True,
        )
        payload: dict[str, Any] = {"metrics": metrics, "timeseries": timeseries}
        if not extra and primary != "all":
            name = _store_display_name(client, primary)
            if name is not None:
                payload["store_name"] = name
        return payload

    def _read_order(
        client: Client, order_id: str, known: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        # ``known`` is the row a search already returned — the same shape the single read answers
        # with, so reading it again would only cost a round trip.
        order = (
            known
            if known is not None
            else client.request("GET", f"/agent/orders/{_segment(order_id)}", read_only=True)
        )
        payload: dict[str, Any] = {"order": order}
        # An order line carries the listing it was bought from, not a picture; the listing has one.
        # Best-effort per item: a listing since removed costs that row its thumbnail, not the card.
        listing_ids: list[str] = []
        for item in (order or {}).get("line_items") or []:
            listing_id = item.get("listing_id")
            if listing_id and listing_id not in listing_ids:
                listing_ids.append(listing_id)
        pictures: dict[str, str] = {}
        for listing_id in listing_ids[:_ORDER_PICTURES_CAP]:
            try:
                listing = client.request("GET", f"/agent/listings/{listing_id}", read_only=True)
            except CliError:
                continue
            image = (listing or {}).get("image_url") if isinstance(listing, dict) else None
            if image:
                pictures[listing_id] = image
        if pictures:
            payload["item_images"] = pictures
        return payload

    def _read_orders(
        client: Client,
        *,
        store: str | None,
        status: str | None,
        query: str | None,
        limit: int | None,
        offset: int | None = None,
        stores: list[dict[str, Any]] | None = None,
        open_only_match: bool = True,
        sort: str = "waiting_first",
    ) -> dict[str, Any]:
        """The board — or, when the owner's words name exactly one order, that order.

        ``store`` is a store id, already resolved from the owner's words (``_store_id``);
        ``stores`` are the identities read to resolve it, so a board does not read them twice.
        The board reads as a queue — the orders waiting on someone first, longest wait first — or,
        with ``sort="newest"``, newest first; a page at a time, ``offset`` is where the card's
        "Show more" picks up.
        """
        filters = _board_filters(store=store, status=status, query=query, limit=limit, sort=sort)
        orders = client.request(
            "GET",
            "/agent/orders",
            params=_query(
                sales_channel_id=store,
                status=status,
                q=query,
                sort=sort,
                limit=limit or _ORDERS_PAGE,
                offset=offset or None,
            ),
            read_only=True,
        )
        only = _only_match(orders) if query and open_only_match and not offset else None
        if only is not None:
            # Asked for "Jane's order" and there is one: the order, not a board of one row. Marked,
            # so the card's "Back" goes to the whole board instead of searching its way back here.
            order = _read_order(client, str(only.get("id")), known=only)
            return {**order, "filters": filters, "sole_match": True}
        return {
            "orders": orders,
            # The same store as the rows: a board of one store under the account's counts would
            # offer status chips for orders it does not show.
            "overview": client.request(
                "GET", "/agent/orders/overview", params=_query(sales_channel_id=store), read_only=True
            ),
            # Every store, so the card can offer the owner the others.
            "stores": stores if stores is not None else _store_identities(client),
            # Echoed so the card shows the store and status it was opened on and "Back" returns to
            # this board.
            "filters": filters,
        }

    def _read_named_order(
        client: Client,
        reference: str,
        *,
        store: str | None,
        status: str | None,
        query: str | None,
        limit: int | None,
        stores: list[dict[str, Any]] | None,
        sort: str = "waiting_first",
    ) -> dict[str, Any]:
        """The order the owner named — our id, its number or the marketplace's id.

        A number nothing answers to, or one two stores share, becomes a search for those words:
        the owner sees the orders it could mean and picks, instead of a refusal. That search stays a
        board even with one row: it matches parts of numbers, buyers and SKUs, so asked for 1001 it
        may find #10010 — shown as a match to choose, never opened as the order that was asked for.
        """
        try:
            payload = _read_order(client, reference)
        except CliError as exc:
            if exc.status not in (404, 409):
                raise
            return _read_orders(
                client,
                store=store,
                status=status,
                query=reference,
                limit=limit,
                stores=stores,
                open_only_match=False,
                sort=sort,
            )
        # The board the order was opened from, carried along for "Back".
        payload["filters"] = _board_filters(store=store, status=status, query=query, limit=limit, sort=sort)
        return payload

    def _store_id(store: str | None, stores: list[dict[str, Any]]) -> str | None:
        """The store a card is narrowed to, as the id the Agent API filters by.

        The owner names a store by what they called it or by its platform, not by our id; the card
        sends the id back. A word no store answers to, or one several do, is refused naming the
        stores, so the next call can pick — a card quietly widened to every store would pass for
        the store that was asked about. Taking the words here is what keeps Claude from opening the
        connections card just to look a store's id up: that card leads with whatever is broken on
        the account, which is not what the owner asked about.
        """
        reference = _words(store)
        # "all" is how the Agent API names every store; a card reads every store without a filter.
        if reference is None or reference.casefold() == "all":
            return None
        found = _stores_named(reference, stores)
        if len(found) == 1:
            return str(found[0]["id"])
        if not found and _is_uuid(reference):
            # A store row that could not be read: the API filters by the id all the same.
            return reference
        named = "; ".join(
            f"{row.get('display_name') or row.get('platform')} ({row.get('platform')}, id {row['id']})"
            for row in found or stores
        )
        if found:
            raise ToolError(
                f'{len(found)} stores answer to "{reference}": {named}. '
                "Pass `store` with the id of the one the owner meant."
            )
        if not stores:
            raise ToolError(
                f'The stores could not be read to find "{reference}"; pass `store` with the store\'s id.'
            )
        raise ToolError(f'No store answers to "{reference}". The stores are: {named}.')

    def _listing_detail(client: Client, reference: str) -> dict[str, Any] | None:
        """One listing by our id, or ``None`` when the words are not one of our ids."""
        if not _is_uuid(reference):
            return None
        try:
            detail = client.request("GET", f"/agent/listings/{reference}", read_only=True)
        except CliError as exc:
            if exc.status == 404:
                # Wix and others name their items with UUIDs too; the search below tries it as theirs.
                return None
            raise
        return detail if isinstance(detail, dict) else None

    def _listing_sections(client: Client, detail: dict[str, Any]) -> dict[str, Any]:
        sections: dict[str, Any] = {}
        # The same route answers a single row or a whole variation group; the two shapes are
        # drawn differently, so the card is told which one it holds rather than left to guess. A
        # group carries ``variations`` (``variants`` on a server older than this client).
        if "variations" in detail or "variants" in detail:
            sections["group"] = detail
        else:
            sections["listing"] = detail
            if detail.get("product_id"):
                try:
                    sections["problems"] = client.request(
                        "GET",
                        "/agent/listing-problems",
                        params=_query(
                            product_id=detail["product_id"],
                            sales_channel_id=detail.get("sales_channel_id"),
                        ),
                        read_only=True,
                    )
                except CliError:
                    # The listing still reads without them; the card simply has no refusals to show.
                    pass
        if detail.get("product_id"):
            try:
                sections["elsewhere"] = client.request(
                    "GET",
                    "/agent/listings/search",
                    params={"product_id": detail["product_id"], "limit": _ELSEWHERE_LIMIT},
                    read_only=True,
                )
            except CliError:
                # Like the refusals above: the other stores are a section of the card, not the card.
                pass
        return sections

    def _read_listings(
        client: Client,
        *,
        listing: str | None,
        product: str | None,
        store: str | None,
        status: str | None,
        query: str | None,
        sale_state: list[str] | None,
        limit: int | None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"stores": _store_identities(client)}
        store = _store_id(store, payload["stores"])
        if listing is not None:
            detail = _listing_detail(client, listing)
            if detail is not None:
                # Echoed so the card's "Back" returns to the very list the listing was opened from.
                payload["filters"] = _query(
                    store=store,
                    status=status,
                    query=query,
                    product=product,
                    sale_state=sale_state,
                    limit=limit,
                )
                return {**payload, **_listing_sections(client, detail)}
            # Not one of our ids: the marketplace's item number, a SKU, a title — a search.
            query = listing
        payload["filters"] = _query(
            store=store, status=status, query=query, product=product, sale_state=sale_state, limit=limit
        )
        found = client.request(
            "GET",
            "/agent/listings/search",
            params=_query(
                q=query,
                product_id=product,
                store_id=store,
                status=status,
                sale_state=sale_state,
                limit=limit,
            ),
            read_only=True,
        )
        only = _only_match(found) if query else None
        detail = (
            _listing_detail(client, str(only.get("listing_id") or "")) if only is not None else None
        )
        if detail is not None:
            # The owner named one listing and there is one: open it, and mark it so "Back" lists
            # every listing instead of searching its way straight back here.
            return {**payload, **_listing_sections(client, detail), "sole_match": True}
        payload["listings"] = found
        return payload

    def _product_sections(client: Client, product: dict[str, Any]) -> dict[str, Any]:
        sections: dict[str, Any] = {"product": product, "stores": _store_identities(client)}
        product_id = product.get("id")
        # Where it is listed and what the marketplaces refused are sections of the card, not the
        # card: a product still reads without them, it just says nothing about its stores.
        try:
            sections["listings"] = client.request(
                "GET",
                "/agent/listings/search",
                params={"product_id": product_id, "limit": _ELSEWHERE_LIMIT},
                read_only=True,
            )
        except CliError:
            pass
        try:
            sections["problems"] = client.request(
                "GET", "/agent/listing-problems", params={"product_id": product_id}, read_only=True
            )
        except CliError:
            pass
        return sections

    def _read_products(
        client: Client, *, product: str | None, query: str | None, limit: int | None
    ) -> dict[str, Any]:
        if product is not None:
            found: Any = None
            if _is_uuid(product):
                try:
                    found = client.request(
                        "GET", f"/agent/products/{product}", read_only=True
                    )
                except CliError as exc:
                    if exc.status != 404:
                        raise
            if isinstance(found, dict):
                return {
                    **_product_sections(client, found),
                    # The list the product was opened from, carried along for "Back".
                    "filters": _query(query=query, limit=limit),
                }
            # Not one of our ids: a name, a SKU, a supplier's item — a search.
            query = product
        filters = _query(query=query, limit=limit)
        products = client.request(
            "GET",
            "/agent/products",
            params=_query(q=query, limit=limit or _PRODUCTS_LIMIT),
            read_only=True,
        )
        only = _only_match(products) if query else None
        if only is not None:
            one = client.request("GET", f"/agent/products/{only.get('id')}", read_only=True)
            if isinstance(one, dict):
                return {**_product_sections(client, one), "filters": filters, "sole_match": True}
        return {"products": products, "filters": filters}

    def _read_attention(client: Client) -> dict[str, Any]:
        return {"summary": client.request("GET", "/agent/dashboard/summary", read_only=True)}

    def _read_ads(client: Client, days: int | None, account: str | None) -> dict[str, Any]:
        window = _query(window_days=days)
        return {
            "overview": client.request("GET", "/agent/ads/overview", params=window, read_only=True),
            "campaigns": client.request(
                "GET",
                "/agent/ads/campaigns",
                params={**window, **_query(account_id=account)},
                read_only=True,
            ),
        }

    def _read_connections(client: Client, view: str | None) -> dict[str, Any]:
        if view is not None and view not in _CONNECTION_VIEWS:
            raise ToolError(f"view is one of {', '.join(_CONNECTION_VIEWS)}; got {view!r}.")
        return {
            "integrations": client.request("GET", "/agent/integrations", read_only=True),
            # Echoed so the card opens on the screen asked for; every screen is drawn from this one
            # answer, so the owner's switching asks for nothing more.
            "filters": _query(view=view),
        }

    def _read_billing(client: Client) -> dict[str, Any]:
        return {"billing": client.request("GET", "/agent/billing/overview", read_only=True)}

    def _read_approval(
        client: Client, request_id: str, known: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        # ``known`` is the row the write already returned. Re-reading it would cost a round trip to
        # learn what we were just told, and would let a change landing in between show the owner a
        # card that disagrees with the press they just made.
        payload: dict[str, Any] = {
            "request": known
            if known is not None
            else client.request(
                "GET", f"/agent/goals/action-requests/{request_id}", read_only=True
            )
        }
        pending = client.request(
            "GET",
            "/agent/goals/action-requests",
            params={"status": "pending", "limit": _PENDING_CAP},
            read_only=True,
        )
        items = (pending or {}).get("items") or []
        # At the cap the real number is unknown, and a card saying "3 more waiting" when there are
        # two hundred is worse than one that says nothing.
        if len(items) < _PENDING_CAP:
            payload["pending_count"] = len([item for item in items if item.get("id") != request_id])
        return payload

    @card_tool(
        resource_uri=resource_uri("store-summary"),
        visibility=["model", "app"],
        name="sellerclaw_store_summary",
        title="Show the store summary",
        description=_STORE_SUMMARY_DESC,
        annotations=_reads_only("Show the store summary"),
    )
    def sellerclaw_store_summary(
        store: str | list[str] | None = None, period: str | None = None
    ) -> Any:
        with _refusals_in_their_own_words(), client_for_tool(_READ_TIMEOUT_SECONDS) as client:
            payload = _read_store_summary(client, store, period)
        return _result(payload, _summarize_store_summary(payload))

    @card_tool(
        resource_uri=resource_uri("orders"),
        visibility=["model", "app"],
        name="sellerclaw_orders",
        title="Show the order board",
        description=_ORDERS_DESC,
        annotations=_reads_only("Show the order board"),
    )
    def sellerclaw_orders(
        status: str | None = None,
        limit: int | None = None,
        order: str | None = None,
        query: str | None = None,
        store: str | None = None,
        offset: int | None = None,
        sort: str | None = None,
    ) -> Any:
        first = (_words(sort) or "waiting_first").lower()
        if first not in _ORDER_SORTS:
            raise ToolError(f"sort is one of {', '.join(_ORDER_SORTS)}; got {sort!r}.")
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            reference = _words(order)
            # Read only to turn the owner's name for a store into its id; a board without one
            # reads them itself, for the card's store switcher.
            stores = _store_identities(client) if _words(store) else None
            store_id = _store_id(store, stores or [])
            if reference is not None:
                payload = _read_named_order(
                    client,
                    reference,
                    store=store_id,
                    status=status,
                    query=_words(query),
                    limit=limit,
                    stores=stores,
                    sort=first,
                )
            else:
                payload = _read_orders(
                    client,
                    store=store_id,
                    status=status,
                    query=_words(query),
                    limit=limit,
                    offset=offset,
                    stores=stores,
                    sort=first,
                )
        if "order" in payload:
            return _result(payload, _summarize_order(payload))
        return _result(payload, _summarize_orders(payload))

    @card_tool(
        resource_uri=resource_uri("approval"),
        visibility=["model", "app"],
        name="sellerclaw_approval",
        title="Show a request waiting on the owner",
        description=_APPROVAL_DESC,
        annotations=_reads_only("Show a request waiting on the owner"),
    )
    def sellerclaw_approval(request: str) -> Any:
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            payload = _read_approval(client, request)
        return _result(payload, _summarize_approval(payload, wording))

    @card_tool(
        resource_uri=resource_uri("approval"),
        # Only the card may call this, and that is the whole point: the owner's answer has to come
        # from the owner pressing the button, never from a model deciding on their behalf. The
        # cloud does not take this on trust — it checks the caller's own standing too — but nothing
        # here should make it look callable.
        visibility=["app"],
        name="sellerclaw_approval_decide",
        title="Record the owner's answer",
        description=_APPROVAL_DECIDE_DESC,
        annotations=_acts("Record the owner's answer", destructive=True),
    )
    def sellerclaw_approval_decide(
        request: str, decision: str, option: str | None = None
    ) -> Any:
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            answered = client.request(
                "POST",
                f"/agent/goals/action-requests/{request}/decide",
                json=_query(decision=decision, option_id=option),
            )
            payload = _read_approval(client, request, known=answered)
        return _result(payload, _summarize_approval(payload, wording))

    @card_tool(
        resource_uri=resource_uri("attention"),
        visibility=["model", "app"],
        name="sellerclaw_attention",
        title="Show what needs the owner",
        description=_ATTENTION_DESC,
        annotations=_reads_only("Show what needs the owner"),
    )
    def sellerclaw_attention() -> Any:
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            payload = _read_attention(client)
        return _result(payload, _summarize_attention(payload))

    @card_tool(
        resource_uri=resource_uri("listings"),
        visibility=["model", "app"],
        name="sellerclaw_listings",
        title="Show listings",
        description=_LISTINGS_DESC,
        annotations=_reads_only("Show listings"),
    )
    def sellerclaw_listings(
        listing: str | None = None,
        product: str | None = None,
        store: str | None = None,
        status: str | None = None,
        query: str | None = None,
        sale_state: list[str] | str | None = None,
        limit: int | None = None,
    ) -> Any:
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            payload = _read_listings(
                client,
                listing=_words(listing),
                product=product,
                store=store,
                status=status,
                query=_words(query),
                sale_state=_sale_states(sale_state),
                limit=limit,
            )
        return _result(payload, _summarize_listings(payload))

    @card_tool(
        resource_uri=resource_uri("products"),
        visibility=["model", "app"],
        name="sellerclaw_products",
        title="Show a catalog product",
        description=_PRODUCTS_DESC,
        annotations=_reads_only("Show a catalog product"),
    )
    def sellerclaw_products(
        product: str | None = None, query: str | None = None, limit: int | None = None
    ) -> Any:
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            payload = _read_products(
                client, product=_words(product), query=_words(query), limit=limit
            )
        return _result(payload, _summarize_products(payload))

    @card_tool(
        resource_uri=resource_uri("ads"),
        visibility=["model", "app"],
        name="sellerclaw_ads",
        title="Show the ads",
        description=_ADS_DESC,
        annotations=_reads_only("Show the ads"),
    )
    def sellerclaw_ads(days: int | None = None, account: str | None = None) -> Any:
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            payload = _read_ads(client, days, account)
        return _result(payload, _summarize_ads(payload))

    @card_tool(
        resource_uri=resource_uri("connections"),
        visibility=["model", "app"],
        name="sellerclaw_connections",
        title="Show the connections",
        description=_CONNECTIONS_DESC,
        annotations=_reads_only("Show the connections"),
    )
    def sellerclaw_connections(view: str | None = None) -> Any:
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            payload = _read_connections(client, (_words(view) or "").lower() or None)
        return _result(payload, _summarize_connections(payload))

    @card_tool(
        resource_uri=resource_uri("billing"),
        visibility=["model", "app"],
        name="sellerclaw_billing",
        title="Show the plan and credits",
        description=_BILLING_DESC,
        annotations=_reads_only("Show the plan and credits"),
    )
    def sellerclaw_billing() -> Any:
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            payload = _read_billing(client)
        return _result(payload, _summarize_billing(payload))

    def _library_page(
        client: Client, category: str, query: str | None, limit: int, offset: int = 0
    ) -> dict[str, Any]:
        return client.request(
            "GET",
            "/agent/files/",
            params=_query(category=category, q=query, limit=limit, offset=offset or None),
            read_only=True,
        )

    def _read_media_library(
        client: Client, category: str | None, query: str | None, offset: int = 0
    ) -> dict[str, Any]:
        """The owner's images, videos and sounds, newest first — every kind unless one was asked for.

        The file library also holds documents and spreadsheets; this card is about media. The first
        page reads each kind on its own, which is where each kind's total comes from, and merges them
        by date. A later page ("Show more") reads from where the card stopped — every kind as the one
        list the API calls ``media``. ``next`` is where the page after this one starts, present only
        while there is one.
        """
        files: list[dict[str, Any]] = []
        totals: dict[str, int] = {}
        if offset:
            page = _library_page(client, category or "media", query, _LIBRARY_LIMIT, offset)
            files = [{**item, "category": category or _media_kind(item)} for item in page.get("files") or []]
            total = int(page.get("total") or 0)
            if category:
                totals[category] = total
        else:
            for kind in (category,) if category else _LIBRARY_KINDS:
                page = _library_page(client, kind, query, _LIBRARY_LIMIT)
                totals[kind] = int(page.get("total") or 0)
                files.extend({**item, "category": kind} for item in page.get("files") or [])
            files.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
            total = sum(totals.values())
        library: dict[str, Any] = {"files": files[:_LIBRARY_LIMIT], "totals": totals}
        if offset:
            library["offset"] = offset
        shown_to = offset + len(library["files"])
        if library["files"] and shown_to < total:
            library["next"] = shown_to
        return {"library": library, "filters": _query(category=category, query=query)}

    def _media_jobs(job: str | list[str]) -> list[str]:
        ids = [job] if isinstance(job, str) else list(job)
        # Once each: the server answers each job once, and a repeat would otherwise be counted as
        # a job that is not the account's.
        ids = list(dict.fromkeys(part.strip() for value in ids for part in value.split(",") if part.strip()))
        if len(ids) > _JOBS_PER_READ:
            raise ToolError(f"Show at most {_JOBS_PER_READ} jobs at once; got {len(ids)}.")
        return ids

    def _media_task(task: str | None) -> str | None:
        if task is None or task in _MEDIA_TASKS:
            return task
        raise ToolError(f"task is one of {', '.join(_MEDIA_TASKS)}; got {task!r}.")

    def _studio_draft(
        task: str | None,
        prompt: str | None,
        model: str | None,
        reference: str | list[str] | None,
        params: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """What the conversation carries into the studio. ``task="files"`` opens it on the owner's own files,
        the links in ``reference`` already picked, in order."""
        if task == _FILES_SECTION:
            given = [reference] if isinstance(reference, str) else list(reference or [])
            links = list(dict.fromkeys(url for url in (_words(value) for value in given) if url))
            if len(links) > _STUDIO_FILES:
                raise ToolError(f"The studio picks at most {_STUDIO_FILES} files; got {len(links)}.")
            return _query(section=_FILES_SECTION, files=links or None)
        return _query(
            task=_media_task(task),
            prompt=_words(prompt),
            model=_words(model),
            references=_studio_references(reference),
            # The card keeps only the settings the model it opens on takes; the rest fall to defaults.
            params={name: value for name, value in (params or {}).items() if value is not None} or None,
        )

    def _studio_references(reference: str | list[str] | None) -> list[str] | None:
        given = [reference] if isinstance(reference, str) else list(reference or [])
        # Each once, in the order the conversation named them: the order is what a prompt means
        # by "the first photo".
        urls = list(dict.fromkeys(url for url in (_words(value) for value in given) if url))
        if len(urls) > _STUDIO_REFERENCES:
            raise ToolError(f"The studio takes at most {_STUDIO_REFERENCES} photos; got {len(urls)}.")
        return urls or None

    def _uploaded_photo(filename: str, content_base64: str) -> tuple[str, bytes]:
        name = (_words(filename) or "photo").replace("/", "_").replace("\\", "_")
        encoded = content_base64.strip()
        # A data URL is what a browser's reader hands back; take the payload after its comma.
        if encoded.startswith("data:") and "," in encoded:
            encoded = encoded.split(",", 1)[1]
        try:
            content = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise ToolError("The photo did not arrive whole; choose it again.") from None
        if not content:
            raise ToolError("The photo is empty; choose another one.")
        if len(content) > _UPLOAD_MAX_BYTES:
            raise ToolError(
                f"The photo is {len(content) // (1024 * 1024)} MB; the studio takes up to "
                f"{_UPLOAD_MAX_BYTES // (1024 * 1024)} MB."
            )
        return name, content

    def _read_media_studio(client: Client, draft: dict[str, Any]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "models": client.request("GET", "/agent/media/models", read_only=True),
            "draft": draft,
            # This server has the studio's upload tool. A card newer than the server it is served
            # with offers "Upload" only when this says so, instead of a button that fails.
            "can_upload": True,
        }
        # Pictures to edit or animate. Best-effort: without them the owner can still paste a link.
        try:
            recent = _library_page(client, "image", None, _STUDIO_PICTURES)
        except CliError:
            recent = None
        if recent and recent.get("files"):
            payload["recent_images"] = recent["files"]
        return payload

    @card_tool(
        resource_uri=resource_uri("media"),
        visibility=["model", "app"],
        name="sellerclaw_media",
        title="Show generated images and videos",
        description=_MEDIA_DESC,
        annotations=_reads_only("Show generated images and videos"),
    )
    def sellerclaw_media(
        job: str | list[str] | None = None,
        category: str | None = None,
        query: str | None = None,
        offset: int | None = None,
    ) -> Any:
        ids = _media_jobs(job) if job else []
        if category not in (None, *_LIBRARY_KINDS):
            raise ToolError(f"category is image, video or audio; got {category!r}.")
        if offset is not None and offset < 0:
            raise ToolError(f"offset counts files from the newest, so it is 0 or more; got {offset}.")
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            if ids:
                found = client.request("GET", "/agent/media/jobs", params={"id": ids}, read_only=True)
                payload = {"jobs": (found or {}).get("jobs") or [], "asked": ids}
            else:
                payload = _read_media_library(client, category, _words(query), offset or 0)
        return _result(payload, _summarize_media(payload, wording))

    @card_tool(
        resource_uri=resource_uri("media-studio"),
        visibility=["model", "app"],
        name="sellerclaw_media_studio",
        title="Open the media studio",
        description=_MEDIA_STUDIO_DESC,
        annotations=_reads_only("Open the media studio"),
    )
    def sellerclaw_media_studio(
        task: str | None = None,
        prompt: str | None = None,
        model: str | None = None,
        reference: str | list[str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        draft = _studio_draft(task, prompt, model, reference, params)
        with _refusals_in_their_own_words(), client_for_tool(DEFAULT_TIMEOUT_SECONDS) as client:
            payload = _read_media_studio(client, draft)
        return _result(payload, _summarize_media_studio(payload, wording))

    @card_tool(
        resource_uri=resource_uri("media-studio"),
        # The owner's setting, set by the owner's press — never by a model choosing for them. The
        # cloud refuses it to our own unattended agent as well.
        visibility=["app"],
        name="sellerclaw_media_set_default",
        title="Make a model the default",
        description=_MEDIA_SET_DEFAULT_DESC,
        annotations=_acts("Make a model the default", destructive=False),
    )
    def sellerclaw_media_set_default(task: str, model: str) -> Any:
        chosen = _media_task(task)
        # Reordering the owner's models reconciles their routing before it answers.
        with _refusals_in_their_own_words(), client_for_tool(_READ_TIMEOUT_SECONDS) as client:
            models = client.request(
                "PUT", f"/agent/media/models/{chosen}/default", json={"model": model}
            )
        payload = {"models": models, "draft": {"task": chosen, "model": model}}
        return _result(payload, _summarize_media_studio(payload, wording))

    @card_tool(
        resource_uri=resource_uri("media-studio"),
        # The studio's own "Upload" press: a photo on the owner's device, which neither Claude nor
        # the card's frame can reach our API with any other way.
        visibility=["app"],
        name="sellerclaw_media_upload_image",
        title="Upload a photo",
        description=_MEDIA_UPLOAD_DESC,
        annotations=ToolAnnotations(
            title="Upload a photo",
            read_only_hint=False,
            destructive_hint=False,
            # Pressed twice, the photo is stored twice.
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )
    def sellerclaw_media_upload_image(filename: str, content_base64: str) -> Any:
        name, content = _uploaded_photo(filename, content_base64)
        content_type, _ = mimetypes.guess_type(name)
        # The files API checks the type by its bytes, the account's space and pace, and scans it.
        with _refusals_in_their_own_words(), client_for_tool(_UPLOAD_TIMEOUT_SECONDS) as client:
            stored = client.request(
                "POST",
                "/agent/files/upload-for-user",
                files={"file": (name, content, content_type or "application/octet-stream")},
            )
        payload = {"file": stored}
        return _result(
            payload,
            f"The owner uploaded {stored.get('filename') or name} to their files: {stored.get('download_url')}. "
            "It is picked on the studio card; wait for Generate.",
        )

    def _just_queued(job_id: str, task: str, prompt: str, model: str) -> dict[str, Any]:
        """A job the server accepted, as far as this press knows it without reading it back."""
        kind = "video" if task in ("video", "video_from_image") else task if task in ("speech", "music") else "image"
        return {"id": job_id, "kind": kind, "status": "queued", "prompt": prompt.strip(), "model": model}

    def _studio_request(
        task: str,
        prompt: str,
        model: str,
        params: dict[str, Any] | None,
        photos: list[str] | None,
        count: int = 1,
    ) -> tuple[str, dict[str, Any]]:
        """The Agent API call behind a studio press: which queue, and the body it takes.

        ``count`` versions go in the one call — the same image repeated, or a video's ``count`` — so
        the server takes them all or refuses them all against the limit, never the first few alone.
        """
        chosen = _media_task(task)
        words = _words(prompt)
        if words is None:
            raise ToolError("Write what to say first." if chosen == "speech" else "Describe what to make first.")
        given = params or {}
        if chosen == "speech":
            if photos:
                raise ToolError("A voice is made from words alone; it takes no photos.")
            return "/agent/media/speech", _query(text=words, model=model, voice=_words(str(given.get("voice") or "")))
        if chosen == "music":
            if photos:
                raise ToolError("Music is made from a description alone; it takes no photos.")
            seconds = given.get("duration_seconds")
            instrumental = given.get("instrumental")
            return "/agent/media/music-jobs", _query(
                prompt=words,
                model=model,
                seconds=int(seconds) if seconds is not None else None,
                instrumental=bool(instrumental) if instrumental is not None else None,
            )
        kind = "video" if chosen in ("video", "video_from_image") else "image"
        if not 1 <= count <= _MAX_VERSIONS[kind]:
            raise ToolError(f"Make 1 to {_MAX_VERSIONS[kind]} {kind}s at once; got {count}.")
        links = list(dict.fromkeys(url.strip() for url in photos or [] if url and url.strip()))
        wanted = {"image_edit": "1 to 6 photos", "video_from_image": "one photo"}.get(str(chosen))
        if wanted is None and links:
            raise ToolError(f"{chosen} is made without photos; with photos it is image_edit or video_from_image.")
        if wanted is not None and not (1 <= len(links) <= (6 if chosen == "image_edit" else 1)):
            raise ToolError(f"{chosen} is made from {wanted}; got {len(links)}.")
        settings = params or None
        if chosen in ("image", "image_edit"):
            image = _query(prompt=words, model=model, params=settings, reference_urls=links or None)
            return "/agent/media/image-jobs", {"images": [image] * count}
        video = _query(
            prompt=words,
            model=model,
            params=settings,
            reference_image_url=links[0] if links else None,
            count=count if count > 1 else None,
        )
        return "/agent/media/video-jobs", video

    @card_tool(
        resource_uri=resource_uri("media-studio"),
        # The studio's Generate: the owner's own press starts it and spends their credits, with the
        # description as they wrote it. Having Claude write a fuller prompt is the card's other
        # button, which goes through the conversation instead.
        visibility=["app"],
        name="sellerclaw_media_generate",
        title="Generate from the studio",
        description=_MEDIA_GENERATE_DESC,
        annotations=ToolAnnotations(
            title="Generate from the studio",
            read_only_hint=False,
            destructive_hint=False,
            # Pressed twice, two are made — and billed.
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )
    def sellerclaw_media_generate(
        task: str,
        prompt: str,
        model: str,
        params: dict[str, Any] | None = None,
        photos: list[str] | None = None,
        count: int = 1,
    ) -> Any:
        path, body = _studio_request(task, prompt, model, params, photos, count)
        # A voice is made inside the call: a long text through ElevenLabs takes most of a minute.
        timeout = _SPEECH_TIMEOUT_SECONDS if task == "speech" else DEFAULT_TIMEOUT_SECONDS
        with _refusals_in_their_own_words(), client_for_tool(timeout) as client:
            queued = client.request("POST", path, json=body)
            # A voice is made inside the call and answers its one job; the rest answer the jobs queued.
            ids = [str(job_id) for job_id in (queued or {}).get("job_ids") or []]
            if not ids and (queued or {}).get("job_id"):
                ids = [str(queued["job_id"])]
            # Answered in the results card's own shape, so the studio follows the job the same way.
            try:
                found = client.request("GET", "/agent/media/jobs", params={"id": ids}, read_only=True) if ids else {}
            except CliError:
                # It is queued and paid for: a read that failed must not look like a press that did
                # not take, or a second press makes — and bills — a second one. The card's own
                # checks read the real state.
                found = {"jobs": [_just_queued(job_id, task, prompt, model) for job_id in ids]}
        payload = {"jobs": (found or {}).get("jobs") or [], "asked": ids}
        return _result(payload, _summarize_media_jobs(payload))

    return apps



def tool_names() -> Sequence[str]:
    """The tools this extension adds, for the server's own tests and docs."""
    return (
        "sellerclaw_attention",
        "sellerclaw_store_summary",
        "sellerclaw_orders",
        "sellerclaw_listings",
        "sellerclaw_products",
        "sellerclaw_ads",
        "sellerclaw_connections",
        "sellerclaw_billing",
        "sellerclaw_approval",
        "sellerclaw_approval_decide",
        "sellerclaw_media",
        "sellerclaw_media_studio",
        "sellerclaw_media_set_default",
        "sellerclaw_media_upload_image",
        "sellerclaw_media_generate",
    )
