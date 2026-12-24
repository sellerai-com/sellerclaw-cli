"""Build hand-curated Typer command groups from declarative specs.

This replaces the old spec-driven code generator. Command names, paths and flags are
hand-authored per group (see ``commands/<group>.py``); ``build_group`` turns each
declarative ``Cmd`` into a Typer command at import time — there is no generation step
and no bundled OpenAPI spec. Every command is a thin wrapper around
``_runtime.run_operation``; the populated ``REGISTRY`` powers the discovery commands
(``groups`` / ``commands`` / ``describe`` / ``guide``).

Conventions enforced by callers (not the helper): no ``agent-`` prefix, no HTTP method
in names, verbs from ``list/get/create/update/delete`` + domain verbs, provider/platform
in the group name, parent ids positional, filters as ``--flags``, body via ``-b``.
"""

from __future__ import annotations

import difflib
import inspect
import mimetypes
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

import typer

from sellerclaw_cli import _task_context
from sellerclaw_cli._agent_id import resolve_agent_id
from sellerclaw_cli._client import DEFAULT_TIMEOUT_SECONDS, Client
from sellerclaw_cli._errors import CliError, UserInputError
from sellerclaw_cli._runtime import BODY_OPTION_HELP, emit_error, parse_json_body, run_operation

#: Budget for a command that draws real work into the request instead of just reading a row: a model
#: call per product to place the category and fill the item specifics, then the marketplace's own
#: latency on top. Under the default such a call gets cut off while it is still working, and the
#: caller cannot tell that from a failure — it re-sends, and ends up with two of whatever it made.
#: Declared per command and reported by ``describe``, so the caller sizes its own wait to match.
#:
#: The same budget covers a *read* the app spends real time fetching from an outside data provider
#: (see ``provider_reads`` on :func:`build_group`). Those wait on someone else's queue: the research
#: providers are allowed 120s for a single call, and the marketplace-product endpoints poll a task
#: for a further 90s on top. Under the default the caller gets "timed out" while the answer is still
#: on its way — which is how a product scan lost its whole Amazon side and reported the gap as the
#: provider being down.
LONG_TIMEOUT_SECONDS = 180.0

#: Every channel's ``sync-stock`` takes the same shape, so it is described in the same words:
#: one identifier, and only the fields you actually mean to change. Restating a value you did not
#: mean to touch is how a reprice used to carry a stale stock number to the marketplace.
SYNC_STOCK_PARTIAL_HELP = (
    "Only what you send changes: a price with no quantity leaves the stock alone, and the "
    "other way round."
)

_PATH_PARAM_RE = re.compile(r"\{([^}]+)\}")
# A short id prefix worth expanding against the task list: hex (UUID) fragments, optionally
# dash-separated, and shorter than a full 36-char UUID. This deliberately excludes non-hex tokens
# so a full id (used as-is) or an arbitrary string never triggers a list lookup / network call.
_ID_PREFIX_RE = re.compile(r"^[0-9a-fA-F]{4,}(?:-[0-9a-fA-F]+)*$")
_ACTIVE_SENTINELS = frozenset({"active", "@active", "-"})


def _looks_like_id_prefix(value: str) -> bool:
    return len(value) < 36 and bool(_ID_PREFIX_RE.match(value))


@dataclass(frozen=True)
class Flag:
    """A query-string filter exposed as a ``--kebab-name`` option.

    ``param`` lets the CLI flag name differ from the API query key (e.g. present a consistent
    ``--limit`` while the endpoint expects ``page_size``). ``minimum``/``maximum``/``choices``
    are validated locally so a bad value fails fast with a clear message instead of a server 422,
    and are advertised in ``--help`` and ``sellerclaw describe``. ``default`` is documentation
    only (unset flags are still dropped, so the server default applies).
    """

    name: str  # CLI flag base, snake_case (e.g. "page_size"); flag is derived as --kebab
    type: type = str
    required: bool = False
    repeatable: bool = False  # list value; repeat the flag to add entries
    help: str = ""
    param: str | None = None  # API query key when it differs from ``name``
    aliases: tuple[str, ...] = ()  # extra CLI spellings, e.g. ("--store-id",)
    minimum: int | None = None
    maximum: int | None = None
    default: object | None = None  # documented default (informational, not auto-sent)
    choices: tuple[str, ...] = ()

    @property
    def query_key(self) -> str:
        """API query-string key this flag maps to."""
        return self.param or self.name

    @property
    def primary_option(self) -> str:
        """Canonical ``--kebab`` CLI spelling."""
        return "--" + self.name.replace("_", "-")

    @property
    def option_names(self) -> tuple[str, ...]:
        """All accepted CLI spellings (primary first, then any aliases)."""
        return (self.primary_option, *self.aliases)


def flag(
    name: str,
    *,
    type: type = str,
    required: bool = False,
    repeatable: bool = False,
    help: str = "",
    param: str | None = None,
    aliases: tuple[str, ...] = (),
    minimum: int | None = None,
    maximum: int | None = None,
    default: object | None = None,
    choices: tuple[str, ...] = (),
) -> Flag:
    """Concise constructor for a query flag inside a ``Cmd``."""
    return Flag(
        name=name,
        type=type,
        required=required,
        repeatable=repeatable,
        help=help,
        param=param,
        aliases=aliases,
        minimum=minimum,
        maximum=maximum,
        default=default,
        choices=choices,
    )


@dataclass(frozen=True)
class BodyField:
    """One key in a command's JSON ``-b`` body.

    Declaring the body schema (instead of a bare ``has_body=True``) lets ``sellerclaw describe``
    list the exact fields and lets the CLI validate the body *locally* before the API call — a
    missing/unknown field fails instantly with the allowed list and the closest match, so an agent
    can self-correct without a server round-trip. ``type`` is documentation + a light local check
    (``str``/``int``/``float``/``bool``/``dict``/``list``). ``example`` seeds the ``describe`` example.
    """

    name: str
    type: type = str
    required: bool = False
    repeatable: bool = False  # JSON array of ``type``
    help: str = ""
    choices: tuple[str, ...] = ()
    example: object | None = None
    # ``null`` is a real value for this field, not an omission: sending it asks the API to *unset*
    # what is stored. Without this the "missing required field" check below reads an explicit null
    # as nothing sent and refuses the call — so a setting only ``null`` can clear stays unclearable
    # from the CLI however well the API supports it.
    nullable: bool = False
    # The empty string is a real value for this field: it asks the API to clear what is stored and
    # fall back to its own default. Declared because it interacts with ``choices`` — "" is never one
    # of the listed options, so without this the local check refuses the one value that unsets a
    # setting, and the caller has no way back from a choice it already made.
    clearable: bool = False
    # This field is also reachable as a real ``--kebab-option``, so a short value never has to be
    # hand-written as JSON inside shell quotes. The caller of this CLI is usually an agent driving a
    # POSIX shell, and a plan step reading "Search CJ for men's leather belts" ends a ``-b '{...}'``
    # string at the apostrophe: the shell fails before the CLI is even reached, so no error message
    # here could have helped. Declared per field rather than for every body, because only short
    # scalars belong on a command line — a Markdown report still goes in a file.
    option: str | None = None
    # For a list-typed field whose items are single-key objects: each occurrence of ``option``
    # becomes ``{item_key: value}`` and they append in order. ``set-plan`` is the case — a plan is
    # ``[{"text": ...}, ...]``, and asking a caller to spell that out is asking for the quoting
    # trouble again.
    item_key: str | None = None
    # The option also reads its value from a file: ``--html @page.html`` sends the file's text. For a long
    # text an agent writes to disk anyway (a whole HTML page), so it never has to be escaped into JSON.
    from_file: bool = False

    @property
    def toggle(self) -> bool:
        """A yes/no field with an option: spelled ``--x`` / ``--no-x``, never ``--x true``.

        Unset sends nothing, so a partial update leaves the stored value alone; ``--no-x`` is how a
        caller turns the thing off, which a lone ``--x`` switch could never say.
        """
        return self.option is not None and self.type is bool and not self.repeatable and not self.item_key

    @property
    def option_spelling(self) -> str | None:
        """How the option reads on a command line — both halves for a toggle."""
        if self.option is None or not self.toggle:
            return self.option
        return f"{self.option}/--no-{self.option.removeprefix('--')}"


def body_field(
    name: str,
    *,
    type: type = str,
    required: bool = False,
    repeatable: bool = False,
    help: str = "",
    choices: tuple[str, ...] = (),
    example: object | None = None,
    nullable: bool = False,
    clearable: bool = False,
    option: str | None = None,
    item_key: str | None = None,
    from_file: bool = False,
) -> BodyField:
    """Concise constructor for a JSON body field inside a ``Cmd``."""
    return BodyField(
        name=name,
        type=type,
        required=required,
        repeatable=repeatable,
        help=help,
        choices=choices,
        example=example,
        nullable=nullable,
        clearable=clearable,
        option=option,
        item_key=item_key,
        from_file=from_file,
    )


def _flag_help(f: Flag) -> str:
    """Help text augmented with the documented constraints, for ``--help`` / discovery."""
    parts: list[str] = [f.help or f.name]
    notes: list[str] = []
    if f.choices:
        notes.append("one of: " + ", ".join(f.choices))
    if f.minimum is not None or f.maximum is not None:
        lo = f.minimum if f.minimum is not None else ""
        hi = f.maximum if f.maximum is not None else ""
        notes.append(f"range {lo}-{hi}")
    if f.default is not None:
        notes.append(f"default {f.default}")
    if notes:
        parts.append("[" + "; ".join(notes) + "]")
    return " ".join(parts)


def _body_option_help(field: BodyField) -> str:
    """Help for a body field's option — its own words, plus the choices it accepts."""
    parts = [field.help.strip()] if field.help.strip() else []
    if field.choices:
        parts.append(f"[one of: {', '.join(field.choices)}]")
    if field.item_key:
        parts.append("[repeat for each entry, in order]")
    elif field.type in (list, dict):
        parts.append("[JSON, or @file.json]")
    if field.from_file:
        parts.append("[or @path to read it from a file]")
    return " ".join(parts)


def _validate_flag(f: Flag, value: object) -> None:
    """Reject out-of-range / out-of-choice values locally (clear error, no server round-trip)."""
    if value is None or value == [] or value is False:
        return
    # A repeatable flag arrives as a list; each value is held to the same choices as a single one.
    for item in value if isinstance(value, list) else [value]:
        if f.choices and isinstance(item, str) and item not in f.choices:
            emit_error(
                UserInputError(
                    f"{f.primary_option}: must be one of {', '.join(f.choices)} (got {item!r})"
                )
            )
    if isinstance(value, int) and not isinstance(value, bool):
        if f.minimum is not None and value < f.minimum:
            emit_error(UserInputError(f"{f.primary_option}: must be >= {f.minimum} (got {value})"))
        if f.maximum is not None and value > f.maximum:
            emit_error(UserInputError(f"{f.primary_option}: must be <= {f.maximum} (got {value})"))


@dataclass(frozen=True)
class Cmd:
    """One CLI command: a verb mapped to an API method + path.

    A command takes a JSON ``-b`` body when either ``body`` (a documented field schema) is set or
    ``has_body`` / ``body_freeform`` is True. Prefer declaring ``body`` so ``describe`` can teach the
    fields and the CLI can validate locally; reserve ``body_freeform=True`` for genuinely
    open-ended payloads (e.g. a raw GraphQL query or a passthrough create) that have no fixed schema.
    """

    name: str  # CLI command name, kebab-case (e.g. "list", "get-strategy")
    method: str  # GET / POST / PATCH / PUT / DELETE
    path: str  # API path with {placeholders}; each placeholder becomes a positional arg
    summary: str = ""
    flags: tuple[Flag, ...] = ()
    has_body: bool = False
    body: tuple[BodyField, ...] = ()  # documented body schema (enables describe + local validation)
    body_strict: bool = True  # with a schema, reject unknown top-level keys (off → free extras allowed)
    body_freeform: bool = False  # takes a body but has no fixed schema (e.g. raw GraphQL) — no validation
    # The whole body ``describe`` shows as its example, for a command whose required fields alone do
    # not make a call that works — a raw request whose path answers to POST only. The example is what
    # gets copied, so without this the copy fails. Unset, the example is built from ``body``.
    body_example: Mapping[str, object] | None = None
    # A raw-GraphQL command: adds `-q/--query` (the document as plain text) and `--variables` (JSON)
    # so the caller never has to hand-wrap the query into a `{"query": "...\n..."}` JSON string and
    # double-escape it through the shell. `-b {"query":..., "variables":...}` still works as before.
    query_body: bool = False
    # "Active task" ergonomics for id-bearing task commands (see _task_context). ``active_slot`` names
    # the per-agent memory slot; when set, the LAST path positional is that task id. ``active_write``
    # marks the `start` command (record the id after success); when False the id may be omitted and
    # defaults to the remembered task. ``resolve_list_path`` (a GET path) enables short-prefix
    # expansion of that id against the caller's task list.
    active_slot: str | None = None
    active_write: bool = False
    resolve_list_path: str | None = None
    # Where to read the background job this command starts. A path template over the command's own
    # positionals plus ``{job_id}``; set it and the queued job comes back carrying that exact read
    # command, so the caller is never left holding an id it cannot use. ``--wait`` makes the CLI hold
    # on and return the finished job instead.
    job_poll_path: str | None = None
    # Body keys this command always sends, whatever the caller passed. For a verb that is one shape
    # of a general endpoint (``attributes map`` is a bulk-listing job of one kind), so the caller
    # states what is theirs — the products — and never the constant that picks the endpoint's branch.
    # Merged in after validation, so ``describe`` and the schema stay about the caller's own fields.
    body_const: tuple[tuple[str, Any], ...] = ()
    # HTTP budget for this command, when the default is wrong for it. Set it on commands that do real
    # work inside the request (drafting a product places a category and fills item specifics with a
    # model call, publishing then waits on the marketplace) — there, the default refuses a call that
    # is still working. ``describe`` reports the effective value so the caller can size its own wait.
    timeout: float | None = None
    # A POST that only *reads*: the body carries the query, and the call changes nothing in the
    # owner's business — it may cost credits, remember how a file's columns map, or hand out a preview
    # link, but no store, listing, order or message changes. It decides two things. Over MCP the
    # command is served by ``sellerclaw_read``, which a client runs without asking the owner each
    # time, so marking a command that changes anything is a real harm. And when the wait runs out,
    # a write that timed out may already have been applied, so the caller is told to check state
    # before resending, while for one of these the same call can simply be made again.
    read_only: bool = False
    # A command that sends a file rather than JSON: it takes the local path as its first argument
    # and posts the bytes as multipart/form-data. Declared here rather than hand-written as a
    # separate Typer command so the command still appears in ``describe`` and in the surface
    # snapshot the agent's skills are checked against.
    upload_file: bool = False
    # The answer's key that carries a link to a file the caller is about to open — a screenshot it
    # has to look at. Set it and the command takes ``-o/--output <file>``: the CLI saves the file
    # there and the answer gains ``saved_to``. Without it the caller held a URL where it needed a
    # file — the agent's ``read`` tool does not open links — so every look at its own work cost a
    # failed read and a ``curl``.
    save_url_field: str | None = None

    @property
    def effective_timeout(self) -> float:
        """Seconds this command waits for the API — its own budget, or the shared default."""
        return DEFAULT_TIMEOUT_SECONDS if self.timeout is None else self.timeout

    @property
    def active_positional(self) -> str | None:
        """The path positional that carries the active-task id (the last placeholder), if any."""
        if not self.active_slot:
            return None
        placeholders = _PATH_PARAM_RE.findall(self.path)
        return placeholders[-1] if placeholders else None

    @property
    def takes_body(self) -> bool:
        """Whether this command accepts a ``-b``/``--body`` JSON payload."""
        return self.has_body or self.body_freeform or bool(self.body) or self.query_body

    @property
    def body_options(self) -> tuple[BodyField, ...]:
        """Body fields this command also exposes as real ``--options``, in declaration order."""
        return tuple(f for f in self.body if f.option)


@dataclass(frozen=True)
class GroupSpec:
    """A registered group, captured for the discovery commands."""

    name: str
    help: str
    commands: tuple[Cmd, ...]


REGISTRY: list[GroupSpec] = []


def positionals_of(path: str) -> list[str]:
    """Path placeholders in order — each becomes a positional ``typer.Argument``."""
    return _PATH_PARAM_RE.findall(path)


def fill_path(path: str, values: Mapping[str, Any]) -> str:
    """``path`` with each ``{placeholder}`` replaced by its value, encoded as one path segment.

    What people call things does not stay inside a URL's rules: an order number is ``#1001``, and
    put in the path as it is, ``#`` starts the fragment — the request reaches ``/agent/orders/``
    and asks for something else entirely. Encoded, every value is one segment whatever it holds,
    and the server reads it back decoded.
    """
    for name, value in values.items():
        path = path.replace("{" + name + "}", quote(str(value), safe=""))
    return path


def command_help(cmd: Cmd) -> str:
    """Help blurb shown by ``<group> <cmd> --help`` and embedded in discovery output."""
    pieces: list[str] = []
    if cmd.summary:
        pieces.append(cmd.summary)
    pieces.append(f"{cmd.method} {cmd.path}")
    if cmd.query_body:
        pieces.append(
            "GraphQL via -q/--query (plain text) + --variables (JSON); or -b '{\"query\":...}'"
        )
    elif cmd.takes_body:
        if cmd.body:
            fields = ", ".join(f.name + ("*" if f.required else "") for f in cmd.body)
            pieces.append(f"JSON body via -b/--body (fields: {fields}; * = required)")
        else:
            pieces.append("JSON body via -b/--body (run `sellerclaw describe <group> <cmd>`)")
    if cmd.active_slot and not cmd.active_write and cmd.active_positional:
        pieces.append(
            f"{cmd.active_positional} is optional — defaults to your active task (set by `start`)"
        )
    return " | ".join(pieces)


def _closest_field(name: str, known: set[str]) -> str | None:
    """Closest known field name to a typo'd key, for 'did you mean' hints."""
    matches = difflib.get_close_matches(name, sorted(known), n=1, cutoff=0.6)
    return matches[0] if matches else None


_JSON_TYPE_NAMES: dict[type, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    dict: "object",
    list: "array",
}


def _type_ok(value: object, expected: type) -> bool:
    """Light JSON-type check; bools are not ints, ints are acceptable where a float is expected."""
    if expected is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if expected is bool:
        return isinstance(value, bool)
    return isinstance(value, expected)


def validate_body(group: str, cmd: Cmd, body: Any) -> None:
    """Validate a parsed ``-b`` body against the command's declared schema.

    Only runs when ``cmd.body`` is non-empty. Collects every problem (missing required keys, unknown
    keys with the closest match, wrong types, bad choices) into a single actionable error so the agent
    can fix the whole body in one pass — and never reaches the server with a known-bad payload.
    """
    fields = cmd.body
    if not fields:
        return

    hint = f"Run `sellerclaw describe {group} {cmd.name}` for the full body schema."
    required = [f for f in fields if f.required]
    allowed = sorted(f.name for f in fields)

    if body is None:
        if required:
            names = ", ".join(f.name for f in required)
            # Name the options too, where the command has them. A refusal that offers only -b sends
            # the caller straight back to writing JSON in shell quotes — the thing the options are
            # here to avoid — so the message has to know about both routes.
            routes = ", ".join(f.option for f in required if f.option) or ", ".join(
                f.option for f in cmd.body_options if f.option
            )
            opening = (
                f"this command needs a body: pass {routes}, or JSON via -b/--body"
                if routes
                else "this command needs a JSON body via -b/--body"
            )
            emit_error(
                UserInputError(
                    f"{opening}. Required field(s): {names}. "
                    f"Allowed field(s): {', '.join(allowed)}. {hint}"
                )
            )
        return

    if not isinstance(body, dict):
        emit_error(
            UserInputError(
                f"-b body must be a JSON object with field(s): {', '.join(allowed)}. "
                f"Got a {_JSON_TYPE_NAMES.get(type(body), type(body).__name__)}. {hint}"
            )
        )

    known = {f.name for f in fields}
    by_name = {f.name: f for f in fields}
    problems: list[str] = []

    # A nullable field sent as ``null`` is present and meaningful ("unset this"), so only its
    # absence counts as missing. For every other field the two are the same thing.
    missing = [
        f.name
        for f in required
        if f.name not in body or (body[f.name] is None and not f.nullable)
    ]
    if missing:
        problems.append(f"missing required field(s): {', '.join(missing)}")

    if cmd.body_strict:
        unknown_msgs: list[str] = []
        for key in body:
            if key in known:
                continue
            near = _closest_field(key, known)
            unknown_msgs.append(f"{key!r} (did you mean {near!r}?)" if near else repr(key))
        if unknown_msgs:
            problems.append(f"unknown field(s): {', '.join(unknown_msgs)}")

    for field_name, value in body.items():
        spec = by_name.get(field_name)
        if spec is None or value is None:
            continue
        type_name = _JSON_TYPE_NAMES.get(spec.type, spec.type.__name__)
        if spec.repeatable:
            if not isinstance(value, list):
                problems.append(f"{field_name}: expected an array of {type_name}")
                continue
            items = value
        else:
            items = [value]
        for item in items:
            if not _type_ok(item, spec.type):
                got = _JSON_TYPE_NAMES.get(type(item), type(item).__name__)
                problems.append(f"{field_name}: expected {type_name}, got {got}")
                break
        if spec.choices:
            allowed_values = set(spec.choices) | ({""} if spec.clearable else set())
            bad = [i for i in items if isinstance(i, str) and i not in allowed_values]
            if bad:
                clears = ', or "" to clear it' if spec.clearable else ""
                problems.append(
                    f"{field_name}: must be one of {', '.join(spec.choices)}{clears} "
                    f"(got {bad[0]!r})"
                )

    if problems:
        emit_error(UserInputError("; ".join(problems) + f". Allowed field(s): {', '.join(allowed)}. {hint}"))


def _flag_default(f: Flag) -> Any:
    names = f.option_names
    help_ = _flag_help(f)
    if f.repeatable:
        return typer.Option([], *names, help=help_)
    if f.type is bool:
        return typer.Option(False, *names, help=help_)
    if f.required:
        return typer.Option(..., *names, help=help_)
    return typer.Option(None, *names, help=help_)


def _flag_annotation(f: Flag) -> Any:
    if f.repeatable:
        return list[str]
    if f.type is bool or f.required:
        return f.type
    return f.type | None


def _build_query_body(*, query: str | None, variables: str | None, raw_body: str | None) -> Any:
    """Assemble the GraphQL request body for a ``query_body`` command.

    Prefers ``-q/--query`` (plain-text document) so the caller avoids wrapping the query in a
    JSON string and double-escaping it through the shell — the exact failure mode that made raw
    ``-b '{"query":"..."}'`` calls brittle. Falls back to the literal ``-b`` body when no ``-q``.
    """
    if query is not None:
        body: dict[str, Any] = {"query": query}
        if variables is not None:
            parsed = parse_json_body(variables)
            if not isinstance(parsed, dict):
                raise UserInputError("--variables must be a JSON object, e.g. '{\"id\": 1}'.")
            body["variables"] = parsed
        return body
    if variables is not None:
        raise UserInputError("--variables was given without -q/--query; pass the document too.")
    if raw_body is not None:
        return parse_json_body(raw_body)
    raise UserInputError(
        "provide the GraphQL document via -q/--query (plain text, recommended) "
        "or a JSON body via -b '{\"query\": \"...\"}'."
    )


def _build_option_body(cmd: Cmd, values: dict[str, Any], *, raw_body: str | None) -> Any:
    """Assemble the body from the per-field ``--options``, on top of the ``-b`` body when one is given.

    An option adds its field to the ``-b`` object: ``-b @edit.json --dry-run`` is the edit, checked. A field
    both set with different values is refused rather than given a precedence — one of the two would be
    dropped without a word, and "it ran, and did something else" is what an agent cannot see.
    """
    given = {f.name: values[f.name] for f in cmd.body_options if _option_given(f, values[f.name])}
    if not given:
        return parse_json_body(raw_body)
    body: dict[str, Any] = {}
    if raw_body is not None:
        base = parse_json_body(raw_body)
        if not isinstance(base, dict):
            names = ", ".join(f.option or "" for f in cmd.body_options if f.name in given)
            raise UserInputError(f"{names} add fields to a JSON object; the -b body is not one.")
        body = dict(base)
    for field in cmd.body_options:
        if field.name not in given:
            continue
        raw = given[field.name]
        value = [{field.item_key: item} for item in raw] if field.item_key else _option_value(field, raw)
        if field.name in body and body[field.name] != value:
            raise UserInputError(
                f"{field.option} and the -b body both set {field.name!r} "
                f"({value!r} and {body[field.name]!r}) — give it once."
            )
        body[field.name] = value
    return body


def _option_value(field: BodyField, raw: str) -> Any:
    """The option's text as the type the field declares — the shell only ever hands over strings.

    Every body option was a string field until one carried a number, and then the CLI refused its own
    option: the caller typed exactly what ``--help`` asked for and got "expected integer, got string"
    from the local body check, with nothing to act on. So the conversion happens here, once, for
    whatever a field declares.

    A ``nullable`` field also accepts the word ``null`` (or ``none``), because otherwise the option
    can set a value but never take it back, and the caller is pushed into hand-writing JSON for the
    one operation that undoes the other. Case-insensitive: an agent writing ``None`` means the same
    thing as one writing ``null``.
    """
    if not isinstance(raw, str):
        return raw
    text = raw.strip()
    if field.nullable and text.lower() in {"null", "none"}:
        return None
    if field.type in (list, dict):
        try:
            value = parse_json_body(text)
        except UserInputError as exc:
            raise UserInputError(f"{field.option}: {exc}") from None
        if not isinstance(value, field.type):
            kind = "a JSON array" if field.type is list else "a JSON object"
            raise UserInputError(f"{field.option} takes {kind}, got {type(value).__name__}.")
        return value
    if field.from_file and text.startswith("@"):
        path = Path(text[1:]).expanduser()
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise UserInputError(f"{field.option}: cannot read {path}: {exc.strerror or exc}") from None
    if field.type is int:
        try:
            return int(text)
        except ValueError:
            raise UserInputError(
                f"{field.option} takes a whole number"
                + (" (or null to unset it)" if field.nullable else "")
                + f", got {raw!r}."
            ) from None
    if field.type is float:
        try:
            return float(text)
        except ValueError:
            raise UserInputError(
                f"{field.option} takes a number"
                + (" (or null to unset it)" if field.nullable else "")
                + f", got {raw!r}."
            ) from None
    if field.type is bool:
        lowered = text.lower()
        if lowered in {"true", "yes", "1", "on"}:
            return True
        if lowered in {"false", "no", "0", "off"}:
            return False
        raise UserInputError(f"{field.option} takes true or false, got {raw!r}.")
    return raw


def _option_given(field: BodyField, value: Any) -> bool:
    """Whether this field's option carries something to send."""
    if field.item_key or field.repeatable:
        return bool(value)
    return value is not None


def _expand_id_prefix(cmd: Cmd, positionals: dict[str, Any], prefix: str) -> str | None:
    """Expand a short id ``prefix`` to a full id via the command's ``resolve_list_path``.

    Best-effort: returns the unique full id, errors on an ambiguous prefix, and returns None (so the
    caller falls through to the raw value and lets the server answer) on no match or a failed list
    call. Non-active path placeholders are substituted into the list path.
    """
    list_path = cmd.resolve_list_path
    if not list_path:
        return None
    list_path = fill_path(
        list_path,
        {name: value for name, value in positionals.items() if name != cmd.active_positional},
    )
    try:
        with Client.from_env() as client:
            data = client.request("GET", list_path)
    except CliError:
        return None  # can't reach the list — leave the value as-is for the server to resolve
    matches = sorted({i for i in _task_context.collect_ids(data) if i.startswith(prefix)})
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        emit_error(
            UserInputError(
                f"id prefix {prefix!r} matches {len(matches)} tasks — use more characters."
            )
        )
    return None


def _resolve_active_id(cmd: Cmd, positionals: dict[str, Any], raw: Any) -> str:
    """Resolve the active-task positional: fall back to the remembered task, or expand a prefix."""
    agent_id = resolve_agent_id()
    if raw is None or (isinstance(raw, str) and raw in _ACTIVE_SENTINELS):
        saved = _task_context.get_active(cmd.active_slot or "", agent_id)
        if not saved:
            emit_error(
                UserInputError(
                    "no active task for this agent — pass the id, or run "
                    "`start <id>` first so later commands can omit it."
                )
            )
        return saved
    value = str(raw)
    if cmd.resolve_list_path and _looks_like_id_prefix(value):
        expanded = _expand_id_prefix(cmd, positionals, value)
        if expanded:
            return expanded
    return value


def upload_payload(file_path: Path, *, filename: str | None = None) -> dict[str, tuple[str, bytes, str]]:
    """The multipart field for a file being uploaded, read off disk.

    Shared by the CLI command and the MCP tool so both send the picture itself. Posting the file as
    a JSON body — the shape every other command takes — is what an upload command that took ``-b``
    invited, and it ended with the text of a JSON document stored as an ad image.
    """
    name = filename or file_path.name
    content_type, _ = mimetypes.guess_type(name)
    try:
        content = file_path.read_bytes()
    except OSError as exc:
        raise UserInputError(f"failed to read file {file_path}: {exc}") from exc
    if not content:
        raise UserInputError(f"{file_path} is empty — nothing to upload.")
    return {"file": (name, content, content_type or "application/octet-stream")}


def _output_target(output: Path) -> Path:
    """Where ``-o`` saves the file — checked before the call, which may cost the owner credits."""
    target = output.expanduser().resolve()
    if target.is_dir():
        emit_error(
            UserInputError(
                f"-o/--output takes a file path, and {target} is a folder — e.g. -o {target / 'shot.png'}"
            )
        )
    return target


def _make_callback(group: str, cmd: Cmd):
    """Build a callback with a synthetic signature Typer can introspect.

    The real function is ``**kwargs``; Typer reads ``__signature__`` / ``__annotations__``
    to discover the positional args, flags and body option, and invokes the callback with
    those names as keyword arguments.
    """
    positionals = positionals_of(cmd.path)

    def _callback(**kwargs: Any) -> None:
        ctx = kwargs.pop("ctx")
        values = {name: kwargs.pop(name) for name in positionals}
        files: dict[str, tuple[str, bytes, str]] | None = None
        if cmd.upload_file:
            try:
                files = upload_payload(kwargs.pop("file"), filename=kwargs.get("filename"))
            except CliError as err:
                emit_error(err)
        resolved_active: str | None = None
        if cmd.active_positional is not None:
            resolved_active = _resolve_active_id(
                cmd, values, values.get(cmd.active_positional)
            )
            values[cmd.active_positional] = resolved_active
        path = fill_path(cmd.path, {name: values[name] for name in positionals})
        body: Any = None
        if cmd.takes_body:
            raw_body = kwargs.pop("body")
            try:
                if cmd.query_body:
                    body = _build_query_body(
                        query=kwargs.pop("query", None),
                        variables=kwargs.pop("variables", None),
                        raw_body=raw_body,
                    )
                elif cmd.body_options:
                    option_values = {
                        f.name: kwargs.pop(f.name, None) for f in cmd.body_options
                    }
                    body = _build_option_body(cmd, option_values, raw_body=raw_body)
                else:
                    body = parse_json_body(raw_body)
            except CliError as err:
                # A malformed body must surface as the structured stderr contract, not a traceback.
                emit_error(err)
        # Reject a body that breaks the declared schema before spending a network round-trip.
        validate_body(group, cmd, body)
        if cmd.body_const:
            body = {**(body if isinstance(body, dict) else {}), **dict(cmd.body_const)}
        # Map each flag to its API query key, validating constraints first; drop unset values so
        # we don't send `?status=`.
        params: dict[str, Any] = {}
        for f in cmd.flags:
            value = kwargs.get(f.name)
            _validate_flag(f, value)
            if value is not None and value != [] and value is not False:
                params[f.query_key] = value
        poll_path = cmd.job_poll_path
        if poll_path is not None:
            poll_path = fill_path(poll_path, {name: values[name] for name in positionals})
        save_url: tuple[str, Path] | None = None
        output = kwargs.pop("output", None)
        if cmd.save_url_field and output is not None:
            save_url = (cmd.save_url_field, _output_target(output))
        run_operation(
            ctx,
            cmd.method,
            path,
            params=params or None,
            json_body=body,
            files=files,
            timeout=cmd.effective_timeout,
            job_poll_path=poll_path,
            read_only=cmd.read_only,
            save_url=save_url,
        )
        # Only reached when the call succeeded (run_operation raises typer.Exit on error): remember
        # the task the `start` command just acted on, so follow-up commands can omit the id.
        if cmd.active_write and cmd.active_slot and resolved_active:
            _task_context.set_active(cmd.active_slot, resolve_agent_id(), resolved_active)

    parameters: list[inspect.Parameter] = [
        inspect.Parameter("ctx", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=typer.Context),
    ]
    annotations: dict[str, Any] = {"ctx": typer.Context, "return": type(None)}

    for name in positionals:
        # The active-task positional on a read command may be omitted (defaults to the remembered
        # task), so it is an optional argument; everything else stays required.
        optional_active = name == cmd.active_positional and not cmd.active_write
        if optional_active:
            help_text = f"{name.replace('_', ' ')} (optional; defaults to your active task)"
            default: Any = typer.Argument(None, help=help_text)
            annotation: Any = str | None
        else:
            default = typer.Argument(..., help=name.replace("_", " "))
            annotation = str
        parameters.append(
            inspect.Parameter(
                name,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=default,
                annotation=annotation,
            )
        )
        annotations[name] = annotation

    if cmd.upload_file:
        parameters.append(
            inspect.Parameter(
                "file",
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=typer.Argument(..., help="Path to the local file to upload."),
                annotation=Path,
            )
        )
        annotations["file"] = Path

    for f in cmd.flags:
        annotation = _flag_annotation(f)
        parameters.append(
            inspect.Parameter(
                f.name,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=_flag_default(f),
                annotation=annotation,
            )
        )
        annotations[f.name] = annotation

    if cmd.query_body:
        parameters.append(
            inspect.Parameter(
                "query",
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=typer.Option(
                    None,
                    "--query",
                    "-q",
                    help="GraphQL document (query or mutation) as plain text — no JSON wrapping "
                    "or escaping. Preferred over -b for raw GraphQL.",
                    metavar="GRAPHQL",
                ),
                annotation=str | None,
            )
        )
        annotations["query"] = str | None
        parameters.append(
            inspect.Parameter(
                "variables",
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=typer.Option(
                    None,
                    "--variables",
                    help="GraphQL variables as a JSON object (literal, @file.json, or @-).",
                    metavar="JSON",
                ),
                annotation=str | None,
            )
        )
        annotations["variables"] = str | None

    for field in cmd.body:
        option = field.option
        if option is None:
            continue
        field_annotation: Any
        if field.toggle:
            field_annotation = bool | None
            field_default = typer.Option(
                None, field.option_spelling or option, help=_body_option_help(field)
            )
        elif field.item_key or field.repeatable:
            field_annotation = list[str]
            field_default = typer.Option([], option, help=_body_option_help(field))
        else:
            field_annotation = str | None
            field_default = typer.Option(None, option, help=_body_option_help(field))
        parameters.append(
            inspect.Parameter(
                field.name,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=field_default,
                annotation=field_annotation,
            )
        )
        annotations[field.name] = field_annotation

    if cmd.save_url_field:
        parameters.append(
            inspect.Parameter(
                "output",
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=typer.Option(
                    None,
                    "--output",
                    "-o",
                    help=(
                        f"Save the file behind {cmd.save_url_field} at this path; the answer says "
                        "where in saved_to. Open that file — the link itself is not one."
                    ),
                    metavar="FILE",
                ),
                annotation=Path | None,
            )
        )
        annotations["output"] = Path | None

    if cmd.takes_body:
        body_annotation: Any = str | None
        parameters.append(
            inspect.Parameter(
                "body",
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=typer.Option(
                    None, "--body", "-b", help=BODY_OPTION_HELP, metavar="JSON"
                ),
                annotation=body_annotation,
            )
        )
        annotations["body"] = body_annotation

    _callback.__signature__ = inspect.Signature(parameters, return_annotation=type(None))  # type: ignore[attr-defined]
    _callback.__annotations__ = annotations
    _callback.__name__ = cmd.name.replace("-", "_")
    _callback.__doc__ = cmd.summary or None
    return _callback


# Free-text search grew a different name in almost every group the API accreted: `--q` here,
# `--search` there, `--query` / `--keyword` elsewhere. The caller can't know which, and a guessed
# spelling used to cost a whole turn to "No such option". So whichever name a command declares, all
# of them are accepted — the canonical name still leads in `--help` and `describe`.
SEARCH_FLAG_SPELLINGS: tuple[str, ...] = (
    "--q",
    "--query",
    "--search",
    "--text",
    "--keyword",
    "--keywords",
)
_SEARCH_FLAG_NAMES = frozenset({"q", "query", "search", "text", "keyword", "keywords"})


def _with_search_aliases(cmd: Cmd) -> Cmd:
    """Let a command's free-text search flag answer to every spelling of it."""
    if not any(f.name in _SEARCH_FLAG_NAMES for f in cmd.flags):
        return cmd
    # Never shadow another flag on the same command, nor `-q/--query` on a raw-GraphQL command
    # (there it carries the document itself).
    taken = {option for f in cmd.flags for option in f.option_names}
    if cmd.query_body:
        taken.add("--query")
    flags = tuple(
        replace(f, aliases=(*f.aliases, *(s for s in SEARCH_FLAG_SPELLINGS if s not in taken)))
        if f.name in _SEARCH_FLAG_NAMES
        else f
        for f in cmd.flags
    )
    return replace(cmd, flags=flags)


def _as_provider_read(cmd: Cmd) -> Cmd:
    """Give a command the shape of a read that waits on an outside provider.

    Applied per group rather than per command because these groups are read-only end to end, and a
    command added to one of them later should inherit the right budget instead of quietly taking
    the default. A command that states a budget of its own keeps it.
    """
    return replace(
        cmd,
        timeout=LONG_TIMEOUT_SECONDS if cmd.timeout is None else cmd.timeout,
        read_only=True,
    )


def build_group(
    name: str,
    help: str,
    commands: Sequence[Cmd],
    *,
    provider_reads: bool = False,
) -> typer.Typer:
    """Create a Typer sub-app for a group and record it in ``REGISTRY``.

    ``provider_reads`` marks a group whose every command is a lookup served by an outside data
    provider — research and site audits. Those get :data:`LONG_TIMEOUT_SECONDS` and are marked
    ``read_only``; both entries say why the shared default is wrong for them. Being ``read_only``,
    every command of such a group runs over MCP without the owner being asked, so a command that
    changes anything belongs in another group.
    """
    resolved = tuple(_with_search_aliases(cmd) for cmd in commands)
    if provider_reads:
        resolved = tuple(_as_provider_read(cmd) for cmd in resolved)
    app = typer.Typer(name=name, help=help, no_args_is_help=True)
    for cmd in resolved:
        app.command(cmd.name, help=command_help(cmd))(_make_callback(name, cmd))
    # Idempotent on re-import / re-build under the same name.
    REGISTRY[:] = [g for g in REGISTRY if g.name != name]
    REGISTRY.append(GroupSpec(name=name, help=help, commands=resolved))
    return app
