from __future__ import annotations

import difflib
import sys
from typing import TypeVar, cast

import click
import typer

# typer >= 0.26 ships its own vendored copy of click as ``typer._click``. The running
# Typer app raises usage errors (NoSuchOption / NoSuchCommand / ...) as instances of
# THAT module's exception classes, which are *not* the public ``click`` package's. So
# our interception in ``main()`` must match both — match only public ``click`` and the
# vendored exceptions fall through to the generic handler and exit 2 instead of 1.
try:
    from typer import _click as _typer_click  # type: ignore[attr-defined]
except ImportError:  # older typer uses the public click package directly
    _typer_click = click

from sellerclaw_cli import __version__
from sellerclaw_cli._command_group import REGISTRY, positionals_of
from sellerclaw_cli._errors import ServerError, UserInputError
from sellerclaw_cli._output import OutputFormat, print_error
from sellerclaw_cli.commands import (
    _auth_cli,
    _discover,
    account,
    action_requests,
    ad_accounts,
    agent_files,
    amazon,
    amazon_ads,
    amazon_fba,
    amazon_finances,
    amazon_listings,
    amazon_orders,
    amazon_store,
    analytics,
    attributes,
    bigcommerce,
    bigcommerce_listings,
    bigcommerce_orders,
    bigcommerce_store,
    catalog,
    catalog_file,
    categories,
    channels,
    chats,
    competitors,
    ebay,
    ebay_feedback,
    ebay_finances,
    ebay_listings,
    ebay_orders,
    ebay_promoted,
    ebay_shipping,
    ebay_store,
    email,
    etsy,
    etsy_finances,
    etsy_listings,
    etsy_orders,
    etsy_store,
    facebook_ads,
    goals,
    google_ads,
    integrations,
    kb,
    klaviyo,
    listing_problems,
    listings,
    media,
    models,
    orders,
    pdf,
    price_list,
    reports,
    research_catalog,
    research_seo,
    research_social,
    research_trends,
    reviews,
    scheduled_tasks,
    sellercart,
    sellercart_blog,
    sellercart_delivery,
    sellercart_discounts,
    sellercart_domain,
    sellercart_feeds,
    sellercart_media,
    sellercart_menus,
    sellercart_messages,
    sellercart_pages,
    sellercart_payouts,
    sellercart_products,
    sellercart_translations,
    sheets,
    shipping_boxes,
    shipping_labels,
    shopify,
    shopify_collections,
    shopify_finances,
    shopify_listings,
    shopify_menus,
    shopify_orders,
    shopify_pages,
    shopify_store,
    shopify_themes,
    social,
    spreadsheet,
    store_audit,
    subagent_tasks,
    suppliers,
    support_requests,
    team,
    team_tasks,
    tiktok_shop_listings,
    tiktok_shop_orders,
    tiktok_shop_store,
    walmart,
    walmart_listings,
    walmart_orders,
    walmart_store,
    web,
    wix,
    wix_listings,
    wix_orders,
    wix_store,
    woocommerce,
    woocommerce_listings,
    woocommerce_orders,
    woocommerce_store,
)

_ClickError = TypeVar("_ClickError", bound=BaseException)


def _exception_types(anchor: type[_ClickError], *others: object) -> tuple[type[_ClickError], ...]:
    """Group ``anchor`` with the same error as the *installed* typer happens to define, skipping misses.

    Which module owns a class moves between typer releases (0.27.2 pulled ``Abort`` out of the vendored
    ``typer._click.exceptions`` and back into ``typer.exceptions``), so every lookup is a ``getattr``
    that may return nothing. Resolving defensively keeps a typer upgrade from turning the import of
    this module — i.e. every single ``sellerclaw`` invocation — into an ``AttributeError``. The
    vendored classes are not subclasses of the public click ones, but carry the same attributes, so
    the handlers in ``main()`` may treat them as the anchor type.
    """
    kept: list[type[_ClickError]] = [anchor]
    for candidate in others:
        if isinstance(candidate, type) and issubclass(candidate, BaseException) and candidate not in kept:
            kept.append(cast("type[_ClickError]", candidate))
    return tuple(kept)


# Match usage/abort errors raised by either the public click package or typer's vendored copy (see
# the ``_typer_click`` shim above) so ``main()`` never lets a vendored exception fall through to the
# generic handler. ``typer.Abort`` is the public re-export and points at whichever class the
# installed typer actually raises.
_vendored = getattr(_typer_click, "exceptions", _typer_click)

_USAGE_ERRORS = _exception_types(click.exceptions.UsageError, getattr(_vendored, "UsageError", None))
_NO_SUCH_OPTION = _exception_types(click.exceptions.NoSuchOption, getattr(_vendored, "NoSuchOption", None))
_ABORTS = _exception_types(click.exceptions.Abort, getattr(_vendored, "Abort", None), getattr(typer, "Abort", None))
_CLICK_EXCEPTIONS = _exception_types(
    click.ClickException, getattr(_typer_click, "ClickException", None), getattr(_vendored, "ClickException", None)
)

app = typer.Typer(
    name="sellerclaw",
    help=(
        "Command-line client for the SellerClaw Agent API (hand-curated for AI agents).\n\n"
        "Quick start: run `sellerclaw guide` for conventions, the group list, and how to call "
        "commands.\n\n"
        "Discovery: `sellerclaw groups` -> `sellerclaw commands --group <group>` -> "
        "`sellerclaw describe <group> <command>` (or `sellerclaw <group> --help`).\n"
        "Invoke: `sellerclaw <group> <command> [POSITIONAL ...] [--flags] [-b BODY]`.\n\n"
        "All output is JSON on stdout; structured errors go to stderr with non-zero exit codes "
        "(1=user/api, 2=server/network, 3=auth)."
    ),
    add_completion=True,
)


@app.callback(invoke_without_command=True)
def _root(
    ctx: typer.Context,
    fmt: OutputFormat = typer.Option(
        OutputFormat.JSON,
        "--format",
        "-f",
        help="Output format. Default 'json' (single-line, LLM-friendly).",
        case_sensitive=False,
    ),
    timeout: float | None = typer.Option(
        None,
        "--timeout",
        help=(
            "Seconds to wait for the API, overriding the command's own budget. Every command "
            "declares one — `sellerclaw describe <group> <cmd>` reports it as timeout_seconds. "
            "Raise it for an unusually large batch."
        ),
        min=1,
    ),
    wait: bool = typer.Option(
        False,
        "--wait/--no-wait",
        help=(
            "For commands that start background work (drafting, publishing): hold the terminal "
            "until the job finishes and print the finished job. Off by default — the command "
            "returns the queued job with the exact command to read it later."
        ),
    ),
    version: bool = typer.Option(False, "--version", help="Show version and exit."),
) -> None:
    if version:
        typer.echo(__version__)
        raise typer.Exit(0)
    ctx.ensure_object(dict)
    ctx.obj["format"] = fmt
    ctx.obj["timeout"] = timeout
    ctx.obj["wait"] = wait
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(0)


# Discovery + auth + file uploads (hand-written, non-declarative).
_discover.register(app)
_auth_cli.register(app)
agent_files.register(app)

# MCP server subcommand (`sellerclaw mcp`). The module imports the optional `mcp` SDK lazily, so
# this registration adds no import cost or hard dependency to the base CLI.
from sellerclaw_cli import mcp_server  # noqa: E402 — registered alongside the other subcommands

mcp_server.register(app)

# Hand-curated command groups (declarative; see _command_group.py and commands/<group>.py).
_GROUPS = (
    account,
    ad_accounts,
    analytics,
    competitors,
    catalog,
    catalog_file,
    shipping_boxes,
    orders,
    shipping_labels,
    listings,
    listing_problems,
    categories,
    attributes,
    reviews,
    channels,
    chats,
    integrations,
    models,
    kb,
    klaviyo,
    suppliers,
    subagent_tasks,
    team,
    team_tasks,
    scheduled_tasks,
    reports,
    action_requests,
    support_requests,
    email,
    social,
    goals,
    google_ads,
    facebook_ads,
    amazon_ads,
    media,
    sellercart,
    sellercart_pages,
    sellercart_products,
    sellercart_menus,
    sellercart_messages,
    sellercart_media,
    sellercart_payouts,
    sellercart_delivery,
    sellercart_discounts,
    sellercart_blog,
    sellercart_domain,
    sellercart_translations,
    sellercart_feeds,
    shopify_listings,
    shopify_orders,
    shopify_store,
    shopify,
    shopify_collections,
    shopify_finances,
    shopify_pages,
    shopify_menus,
    shopify_themes,
    ebay_listings,
    ebay_orders,
    ebay_store,
    ebay_finances,
    ebay_promoted,
    ebay_feedback,
    ebay_shipping,
    ebay,
    amazon_listings,
    amazon_orders,
    amazon_finances,
    amazon_store,
    amazon_fba,
    amazon,
    spreadsheet,
    sheets,
    pdf,
    price_list,
    store_audit,
    research_seo,
    research_social,
    research_trends,
    research_catalog,
    web,
    woocommerce_listings,
    woocommerce_orders,
    woocommerce_store,
    woocommerce,
    bigcommerce_listings,
    bigcommerce_orders,
    bigcommerce_store,
    bigcommerce,
    etsy_listings,
    etsy_orders,
    etsy_store,
    etsy_finances,
    etsy,
    tiktok_shop_listings,
    tiktok_shop_orders,
    tiktok_shop_store,
    walmart_listings,
    walmart_orders,
    walmart_store,
    walmart,
    wix_listings,
    wix_orders,
    wix_store,
    wix,
)

for _group in _GROUPS:
    _group.register(app)


def _spec_for(group: str | None, command: str | None):
    """The declarative ``Cmd`` for a group+command, or None (root/hand-written commands)."""
    if group is None or command is None:
        return None
    for g in REGISTRY:
        if g.name == group:
            return next((c for c in g.commands if c.name == command), None)
    return None


def _group_and_command(ctx: click.Context | None) -> tuple[str | None, str | None]:
    """Best-effort (group, command) for the context where a usage error fired.

    Errors at a command ctx → (group, command); at a group ctx → (group, None); at root → (None, None).
    """
    if ctx is None or ctx.parent is None:
        return None, None
    if ctx.parent.parent is None:
        return ctx.info_name, None  # ctx is a group (or a root-level command)
    return ctx.parent.info_name, ctx.info_name


def _quoted_token(message: str) -> str | None:
    """Pull the offending name out of a Click message like ``No such command 'progress'.``"""
    start = message.find("'")
    end = message.find("'", start + 1)
    return message[start + 1 : end] if 0 <= start < end else None


def _commands_in(group: str) -> list[str]:
    """Command names of a registered group (empty when the group is unknown)."""
    return [c.name for c in next((g.commands for g in REGISTRY if g.name == group), ())]


def _sibling_group_hint(group: str, wanted: str) -> str | None:
    """Redirect a channel group to the channel-agnostic group that actually owns the verb.

    Marketplace groups are named ``<channel>-<entity>`` (``shopify-listings``, ``walmart-orders``)
    and carry only the channel-specific verbs; reading one row by its SellerClaw id lives in the
    cross-channel ``listings`` / ``orders`` group, because the id is not channel-scoped. Derived from
    the registry rather than a hand-kept table, so every channel added later is covered for free.
    """
    if "-" not in group:
        return None
    entity = group.rsplit("-", 1)[-1]
    if entity == group or wanted not in _commands_in(entity):
        return None
    return (
        f"`{wanted}` is not a {group} command — it lives in the channel-agnostic group: "
        f"`sellerclaw {entity} {wanted} ...` (works for every store)."
    )


def _extra_word_hint(group: str, bad: str, argv: list[str]) -> str | None:
    """Catch an entity noun wedged in front of the real command (``catalog products get <id>``)."""
    if bad not in argv:
        return None
    index = argv.index(bad)
    following = argv[index + 1] if index + 1 < len(argv) else None
    if following is None or following not in _commands_in(group):
        return None
    return f"`{bad}` is not a command — drop it: `sellerclaw {group} {following} ...`."


def _emit_usage_error(exc: click.exceptions.UsageError) -> int:
    """Re-emit a Click usage error in our structured stderr contract with a fix to try.

    Click's default "No such option/command" is terse and exits 2; an agent then guesses. We name the
    real alternatives (always listing the group's actual commands rather than only a fuzzy guess),
    redirect a channel group to the cross-channel group that owns the verb, and flag the two
    confusions that bite most — a `--flag` on a body command, a `--flag` that is really a positional.
    """
    ctx = getattr(exc, "ctx", None)
    group, command = _group_and_command(ctx)
    spec = _spec_for(group, command)
    parts: list[str] = [exc.format_message()]  # already includes Click's own "Did you mean …?" for options

    if isinstance(exc, _NO_SUCH_OPTION):
        bad = (exc.option_name or "").lstrip("-")
        if spec is not None and bad in positionals_of(spec.path):
            parts.append(f"`{bad}` is a positional argument — pass it without `--`, in path order.")
        if spec is not None and spec.body_options:
            # The body is reachable as options here, so "not --options" would be false — and it
            # sends the caller off to hand-write JSON for a call it nearly had right.
            options = ", ".join(f.option_spelling or "" for f in spec.body_options)
            parts.append(f"Accepted options: {options} (or the whole JSON body via -b).")
        elif spec is not None and spec.body:
            named = bad.replace("-", "_")
            if any(f.name == named for f in spec.body):
                # The agent wrote the field it meant, only as a flag: say exactly where it goes.
                parts.append(f'`{named}` is a body field — put it inside the -b JSON: {{"{named}": ...}}.')
            fields = ", ".join(f.name for f in spec.body)
            parts.append(f"This command takes a JSON body via -b, not --options (fields: {fields}).")
        elif spec is not None and (spec.body_freeform or spec.has_body):
            parts.append("This command takes a free-form JSON body via -b, not --options.")
        elif spec is not None and spec.flags:
            options = ", ".join(f.primary_option for f in spec.flags)
            parts.append(f"Accepted options: {options}.")
    elif command is None and "No such command" in exc.format_message():
        bad = _quoted_token(exc.format_message()) or ""
        if group is not None:
            # Unknown command inside a known group. A fuzzy guess alone is a coin flip, so show the
            # real command list, and check whether the verb simply lives in another group.
            names = _commands_in(group)
            for hint in (
                _extra_word_hint(group, bad, sys.argv[1:]),
                _sibling_group_hint(group, bad),
            ):
                if hint:
                    parts.append(hint)
            parts.append(f"Commands in `{group}`: {', '.join(names)}.")
        else:
            # Unknown top-level token → a wrong GROUP name (e.g. `shopify-products`).
            names = [g.name for g in REGISTRY]
            near = difflib.get_close_matches(bad, names, n=3, cutoff=0.6) if bad else []
            if near:
                parts.append("Did you mean group: " + ", ".join(near) + "?")

    if group and command:
        parts.append(f"Run `sellerclaw describe {group} {command}` for positionals, options, and body fields.")
    elif group:
        parts.append(f"Run `sellerclaw describe {group}` to see every command in the group with its options.")
    else:
        parts.append("Run `sellerclaw guide` for the whole command surface.")

    print_error(UserInputError(" ".join(parts)))
    return UserInputError.exit_code


def main() -> None:
    """Console entry point. Runs the Typer app with ``standalone_mode=False`` so Click usage errors
    surface as our structured, self-correcting JSON instead of Click's terse default box.

    With ``standalone_mode=False`` Click *returns* the exit code from ``typer.Exit`` / ``ctx.exit`` (help,
    version, our already-printed errors) instead of calling ``sys.exit`` — so we propagate that return
    value; only genuinely uncaught exceptions reach the ``except`` arms.
    """
    try:
        code = app(standalone_mode=False)
    except _USAGE_ERRORS as exc:
        raise SystemExit(_emit_usage_error(exc)) from None
    except _ABORTS:
        print_error(UserInputError("aborted"))
        raise SystemExit(1) from None
    except _CLICK_EXCEPTIONS as exc:
        print_error(UserInputError(exc.format_message()))
        raise SystemExit(exc.exit_code) from None
    except SystemExit:
        raise
    except Exception as exc:  # never leak a raw traceback to an agent
        print_error(ServerError(f"unexpected CLI error: {type(exc).__name__}: {exc}"))
        raise SystemExit(2) from None
    raise SystemExit(code or 0)
