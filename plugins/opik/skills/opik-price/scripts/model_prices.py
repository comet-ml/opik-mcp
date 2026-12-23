#!/usr/bin/env python3
from __future__ import annotations

import argparse
import configparser
import hashlib
import importlib
import json
import os
import shlex
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path

Json = dict[str, object]
Key = tuple[str, str]

CLOUD_URL = "https://www.comet.com/opik/api/"
CLOUD_HOSTS = frozenset({"www.comet.com", "comet.com"})
PRICES_PATH = "/v1/private/model-prices"
FIELDS = ("input_price", "output_price", "cache_read_price", "cache_write_price")
FIELD_BY_SHEET_NAME = {
    "input": "input_price",
    "output": "output_price",
    "cache_read": "cache_read_price",
    "cache_write": "cache_write_price",
    **{name: name for name in FIELDS},
}
LABELS = {
    "input_price": "input",
    "output_price": "output",
    "cache_read_price": "cache read",
    "cache_write_price": "cache write",
}
LINE_LABELS = {field.removesuffix("_price"): label for field, label in LABELS.items()}
UNITS = {"per_1m": Decimal(1), "per_1k": Decimal(1000), "per_token": Decimal(1_000_000)}
UNIT_NOTE = "Token prices are dollars per 1M tokens."
WHOSE = {"organization": "yours", "built_in": "built-in"}
# Opik answers 503 both when the prices toggle is off and when it can't ask Comet whether the
# caller is an organization admin; only this message means the toggle.
PRICES_DISABLED = "Custom model prices are disabled"
FIRST_VERSION_WITH_PRICES = "2.4.4"
NAME_FORMS = {
    "lower_cased": "its name in lower case",
    "normalized": "its normalized name",
    "date_stripped": "its name without the date",
    "normalized_date_stripped": "its normalized name without the date",
    "version_stripped": "its name without the version",
    "normalized_version_stripped": "its normalized name without the version",
}
TEXT_FIELDS = ("ref", "model", "provider", "unit", "note")
FIRST_VERSION_WITH_RATES = "2.4.20"
RATES_OFF = (
    "custom rates are off for this organization. On a self-hosted Opik, whoever runs it sets "
    "TOGGLE_CUSTOM_RATES_ENABLED=true on opik-backend; on Opik Cloud, ask Comet"
)
RATES_TOO_OLD = f"custom rates need Opik {FIRST_VERSION_WITH_RATES} or later"
# Opik's limits (PricedFieldChecks in the Opik backend).
MAX_FIELDS = 50
MAX_RATES_PER_ROW = 20
MAX_RATE = Decimal(1_000_000)
MAX_RATE_DECIMALS = 10
SMALLEST_RATE = Decimal(1).scaleb(-MAX_RATE_DECIMALS)
MAX_RATE_PER = 1_000_000_000
MAX_FIELD_KEY_LENGTH = 100
MAX_LABEL_LENGTH = 100
ORIGINAL_USAGE = "original_usage."
UNIT_NAMES = {
    "second": ("second", "seconds"),
    "millisecond": ("millisecond", "milliseconds"),
    "minute": ("minute", "minutes"),
    "character": ("character", "characters"),
    "image": ("image", "images"),
    "frame": ("frame", "frames"),
    "request": ("request", "requests"),
    "token": ("token", "tokens"),
    "unit": ("unit", "units"),
}
CATEGORIES = ("audio", "video", "image", "request", "other")
CATEGORY_OF_UNIT = {"image": "image", "frame": "video", "request": "request"}
FIELD_SPEC_KEYS = ("key", "label", "unit", "per", "category", "note")
EDITABLE_FIELD_KEYS = ("field_key", "label", "category", "unit", "rate_per", "note")
READ_ONLY_FIELDS = ("id", "created_at", "created_by", "last_updated_at", "last_updated_by")
# Opik saves these provider spellings under another name (ProviderRegistry in the Opik
# backend), so a sheet row is matched to a saved row under the name Opik saves it as.
PROVIDER_ALIASES = {
    "google_ai": "gemini",
    "google_vertexai": "vertex_ai-language-models",
    "anthropic_vertexai": "vertex_ai-anthropic_models",
    "vertex-ai": "vertex_ai-language-models",
    "moonshotai": "moonshot",
    "z-ai": "zai",
    "together": "together_ai",
}

EXIT_FAILED = 1
EXIT_INVALID = 2
EXIT_CONFLICT = 3
EXIT_FORBIDDEN = 4
EXIT_UNAVAILABLE = 5
EXIT_KEY_REFUSED = 6
# Opik saves a name without the whitespace, control and invisible characters at its ends
# (CustomModelPriceValidator.stripInvisible). Python's strip() keeps a zero-width space or a byte
# order mark, so a pasted name would match no saved row and never reach the list.
INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf", "Zs", "Zl", "Zp"})


def say(text: str = "") -> None:
    sys.stdout.write(f"{text}\n")


class Stop(Exception):
    def __init__(self, message: str, code: int = EXIT_FAILED) -> None:
        super().__init__(message)
        self.code = code


class OpikError(Exception):
    def __init__(self, status: int, body: object) -> None:
        super().__init__(f"Opik answered {status}")
        self.status = status
        self.body = body


def as_dict(value: object) -> Json:
    return value if isinstance(value, dict) else {}


def as_list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


@dataclass(frozen=True)
class Connection:
    url: str
    workspace: str
    api_key: str | None
    source: str

    @property
    def shown_url(self) -> str:
        parts = urllib.parse.urlsplit(self.url.rstrip("/"))
        return urllib.parse.urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))

    def describe(self) -> str:
        key = "API key set" if self.api_key else "no API key"
        return f"Opik {self.shown_url} · workspace {self.workspace} · {key} ({self.source})"

    def is_cloud(self) -> bool:
        return urllib.parse.urlparse(self.url).hostname in CLOUD_HOSTS

    def cost_center_location(self) -> str | None:
        base = self.shown_url
        if not base.endswith("/api"):
            return None
        site = base.removesuffix("/api")
        # Inside Comet, Opik serves under /opik and hides its own Cost center tab: the page is
        # Comet's admin dashboard, whose address needs an organization id this API never gives.
        if site.endswith("/opik"):
            comet = site.removesuffix("/opik")
            return f"{comet}, then your avatar menu → Admin dashboard → Opik cost center"
        workspace = urllib.parse.quote(self.workspace)
        return f"{site}/{workspace}/configuration?tab=cost-center"


def connection_from_sdk() -> Connection | None:
    try:
        sdk_config = importlib.import_module("opik.config")
    except ImportError:
        return None
    config = sdk_config.OpikConfig()
    api_key = config.api_key
    return Connection(
        url=str(config.url_override),
        workspace=str(config.workspace or "default"),
        api_key=str(api_key) if api_key else None,
        source="Opik SDK settings",
    )


def connection_from_files() -> Connection:
    path = Path(os.environ.get("OPIK_CONFIG_PATH", "").strip() or "~/.opik.config").expanduser()
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(path)
    section = dict(parser.items("opik")) if parser.has_section("opik") else {}

    def setting(name: str) -> str | None:
        value = os.environ.get(f"OPIK_{name.upper()}") or section.get(name)
        return value.strip() if value and value.strip() else None

    return Connection(
        url=setting("url_override") or CLOUD_URL,
        workspace=setting("workspace") or "default",
        api_key=setting("api_key"),
        source=f"environment and {path}",
    )


def load_connection() -> Connection:
    return connection_from_sdk() or connection_from_files()


def call(
    connection: Connection, method: str, path: str, body: object = None, *, dry_run: bool = False
) -> object:
    url = connection.url.rstrip("/") + PRICES_PATH + path + ("?dry_run=true" if dry_run else "")
    headers = {"Accept": "application/json", "Comet-Workspace": connection.workspace}
    if connection.api_key:
        headers["Authorization"] = connection.api_key
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        raw_error = error.read()
        try:
            parsed: object = json.loads(raw_error)
        except ValueError:
            parsed = raw_error.decode("utf-8", "replace")
        raise OpikError(error.code, parsed) from None
    except urllib.error.URLError as error:
        raise Stop(f"Can't reach Opik at {connection.shown_url}: {error.reason}") from None
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        raise Stop(
            f"Opik at {connection.shown_url} answered with something that isn't JSON: check "
            "that the URL points at Opik's API."
        ) from None


def error_text(body: object) -> str:
    data = as_dict(body)
    messages = [as_str(item) for item in as_list(data.get("errors")) if isinstance(item, str)]
    message = as_str(data.get("message"))
    return "; ".join(messages) or message or (body if isinstance(body, str) else "")


def stop_for(error: OpikError, connection: Connection, *, writing: bool = False) -> Stop:
    detail = error_text(error.body)
    if error.status == 503 and detail != PRICES_DISABLED:
        return Stop(
            f"Opik is unavailable for now ({detail or 'no reason given'}). Nothing was saved. "
            "Try again in a minute.",
            EXIT_FAILED,
        )
    if error.status == 503 and connection.is_cloud():
        return Stop(
            "Custom model prices aren't available on Opik Cloud yet, so there is nowhere to save "
            "these prices. Nothing was changed.",
            EXIT_UNAVAILABLE,
        )
    if error.status == 503:
        return Stop(
            "Custom model prices are turned off on this Opik. Whoever runs it turns them on with "
            "TOGGLE_MODEL_PRICES_ENABLED=true on opik-backend. Nothing was changed.",
            EXIT_UNAVAILABLE,
        )
    if error.status == 404 and connection.is_cloud():
        return Stop(
            f"Opik Cloud has no model prices API at {connection.shown_url}: check the Opik URL "
            "(OPIK_URL_OVERRIDE, or url_override in ~/.opik.config). Nothing was changed.",
            EXIT_FAILED,
        )
    if error.status == 404:
        return Stop(
            f"This Opik has no model prices API: custom model prices need Opik "
            f"{FIRST_VERSION_WITH_PRICES} or later. Nothing was changed.",
            EXIT_UNAVAILABLE,
        )
    if error.status == 401:
        return Stop(
            "Opik refused the API key. Run `opik configure`, or set OPIK_API_KEY.",
            EXIT_KEY_REFUSED,
        )
    if error.status == 403:
        who = (
            "Only an admin of the workspace's organization can preview or save prices."
            if writing
            else "Opik refused access."
        )
        return Stop(f"{who} Opik said: {detail}" if detail else who, EXIT_FORBIDDEN)
    if error.status == 409:
        return Stop(
            "The price list changed since it was read: someone saved in between. Nothing was "
            "saved. Run preview again and confirm the new changes.",
            EXIT_CONFLICT,
        )
    return Stop(f"Opik answered {error.status}. {detail}".strip())


def fetch_list(connection: Connection) -> Json:
    try:
        return as_dict(call(connection, "GET", ""))
    except OpikError as error:
        raise stop_for(error, connection) from None


def parse_price(value: object) -> Decimal:
    if isinstance(value, Decimal):
        price = value
    elif isinstance(value, int) and not isinstance(value, bool):
        price = Decimal(value)
    elif isinstance(value, str):
        try:
            price = Decimal(value.strip().removeprefix("$").strip())
        except InvalidOperation:
            raise ValueError(f"'{value}' is not a number of dollars") from None
    else:
        raise ValueError("is not a number")
    if not price.is_finite():
        raise ValueError(f"'{value}' is not a number of dollars")
    return price


# Trailing zeros come off as text: Decimal.normalize() would round to the context's 28 digits.
def plain(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def strip_invisible(value: str) -> str:
    start, end = 0, len(value)
    while start < end and unicodedata.category(value[start]) in INVISIBLE_CATEGORIES:
        start += 1
    while end > start and unicodedata.category(value[end - 1]) in INVISIBLE_CATEGORIES:
        end -= 1
    return value[start:end]


def model_key(model: str) -> str:
    name = strip_invisible(model)
    slash = name.find("/")
    return (name[slash + 1 :] if slash != -1 else name).strip().lower()


def provider_key(provider: str, model: str) -> str:
    name = strip_invisible(provider).lower()
    if not name:
        slash = model.find("/")
        prefix = model[:slash].strip().lower() if slash > 0 else ""
        name = prefix
    return PROVIDER_ALIASES.get(name, name)


def key_of(model: str, provider: str) -> Key:
    return model_key(model), provider_key(provider, model)


def describe(model: str, provider: str) -> str:
    return f"{model} · {provider or 'any provider'}"


def name_of(row: Json) -> str:
    return describe(as_str(row.get("model")), as_str(row.get("provider")))


def row_key(row: Json) -> Key:
    return key_of(as_str(row.get("model")), as_str(row.get("provider")))


def usage_key(key: str) -> str:
    name = key.strip()
    while name.startswith(ORIGINAL_USAGE):
        name = name[len(ORIGINAL_USAGE) :]
    return name


def describe_per(rate_per: int, unit: str) -> str:
    one, many = UNIT_NAMES.get(unit, (unit or "unit", unit or "units"))
    if rate_per == 1:
        return f"per {one}"
    for size, mark in ((1_000_000, "M"), (1000, "K")):
        if rate_per >= size and rate_per % size == 0:
            return f"per {rate_per // size:,}{mark} {many}"
    return f"per {rate_per:,} {many}"


@dataclass
class FieldBook:
    is_enabled: bool | None
    own: list[Json] = field(default_factory=list)
    built_in: list[Json] = field(default_factory=list)
    new: list[Json] = field(default_factory=list)
    refused_keys: set[str] = field(default_factory=set)

    @classmethod
    def of(cls, current: Json, new: Sequence[Json] = ()) -> FieldBook:
        flag = current.get("custom_rates_enabled")
        return cls(
            is_enabled=flag if isinstance(flag, bool) else None,
            own=[as_dict(item) for item in as_list(current.get("fields"))],
            built_in=[as_dict(item) for item in as_list(current.get("built_in_fields"))],
            new=list(new),
        )

    def find(self, key: str) -> Json | None:
        wanted = usage_key(key).lower()
        return next(
            (
                item
                for item in (*self.own, *self.built_in, *self.new)
                if as_str(item.get("field_key")).lower() == wanted
            ),
            None,
        )

    def per(self, key: str) -> str:
        item = self.find(key)
        if item is None:
            return ""
        return describe_per(as_int(item.get("rate_per")) or 1, as_str(item.get("unit")))

    def rate_text(self, *, key: str, rate: str) -> str:
        per = self.per(key)
        return f"${rate} {per}" if per else f"${rate}"


@dataclass(frozen=True)
class SheetRate:
    key: str
    price: Decimal
    per: int


def quoted_rate(price: Decimal, *, per: int, rate_per: int) -> tuple[Decimal, bool]:
    # Bounded by comparisons alone first: Fraction would expand a price like 1e999999 digit by
    # digit, and multiplying it would overflow Decimal.
    if price > MAX_RATE * per:
        return price, False
    if price < SMALLEST_RATE / 2 * per / rate_per:
        return Decimal(0), False
    exact = Fraction(price) * rate_per / per
    rate = Decimal(round(exact / Fraction(SMALLEST_RATE))) * SMALLEST_RATE
    return rate, Fraction(rate) == exact


@dataclass
class SheetRow:
    ref: str
    model: str = ""
    provider: str = ""
    prices: dict[str, str] = field(default_factory=dict)
    note: str | None = None
    same_as: dict[str, str] | None = None
    rates: list[SheetRate] = field(default_factory=list)
    skip: str | None = None
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    custom_rates: list[Json] | None = None
    is_sheet_row: bool = True

    @property
    def key(self) -> Key:
        return key_of(self.model, self.provider)

    def label(self) -> str:
        if self.model:
            return describe(self.model, self.provider)
        return "(no model)" if self.is_sheet_row else ""

    def to_api(self) -> Json:
        row: Json = {"model": self.model, "provider": self.provider}
        if self.same_as is not None:
            row["kind"] = "alias"
            row["alias_of"] = dict(self.same_as)
        else:
            row["kind"] = "fixed"
            row.update(self.prices)
            if self.custom_rates is not None:
                row["custom_rates"] = self.custom_rates
        if self.note:
            row["note"] = self.note
        return row


def problem_at(ref: str, errors: list[str]) -> SheetRow:
    return SheetRow(ref=ref, errors=errors, is_sheet_row=False)


def parse_row(raw: object, position: int, default_unit: str) -> SheetRow:
    data = as_dict(raw)
    row = SheetRow(ref=as_str(data.get("ref")).strip() or f"row {position}")
    if not data:
        row.errors.append("each row must be a JSON object")
        return row
    row.model = strip_invisible(as_str(data.get("model")))
    row.provider = strip_invisible(as_str(data.get("provider")))
    skip = data.get("skip")
    if skip:
        row.skip = as_str(skip) or "skipped"
        return row
    # A field of another type must not read as empty: an empty provider would price every
    # provider, and an empty unit would fall back to the file's.
    row.errors.extend(
        f"{name} must be text"
        for name in TEXT_FIELDS
        if not isinstance(data.get(name), (str, type(None)))
    )
    if not row.model:
        row.errors.append("no model name")
    unit = as_str(data.get("unit")) or default_unit
    if unit not in UNITS:
        row.errors.append(f"unit '{unit}' is not one of {', '.join(UNITS)}")
        return row
    known = {
        "ref",
        "model",
        "provider",
        "unit",
        "note",
        "same_as",
        "skip",
        "rates",
        *FIELD_BY_SHEET_NAME,
    }
    unknown = sorted(name for name in data if name not in known)
    if unknown:
        row.errors.append(f"unknown fields: {', '.join(unknown)}")
    given_as: dict[str, str] = {}
    for sheet_name, api_field in FIELD_BY_SHEET_NAME.items():
        value = data.get(sheet_name)
        if value is None or value == "":
            continue
        if api_field in given_as:
            row.errors.append(
                f"{LABELS[api_field]} is given twice, as {given_as[api_field]} and {sheet_name}"
            )
            continue
        given_as[api_field] = sheet_name
        try:
            row.prices[api_field] = plain(parse_price(value) * UNITS[unit])
        except ValueError as error:
            row.errors.append(f"{LABELS[api_field]} {error}")
    row.rates = parse_rates(data.get("rates"), row.errors)
    note = data.get("note")
    if isinstance(note, str) and note.strip():
        row.note = note.strip()
    same_as = data.get("same_as")
    if same_as is not None:
        target = as_dict(same_as)
        if not isinstance(same_as, dict) or not all(
            isinstance(target.get(name), (str, type(None))) for name in ("model", "provider")
        ):
            row.errors.append("same_as must be an object whose model and provider are text")
        elif not strip_invisible(as_str(target.get("model"))):
            row.errors.append("same_as needs the model it prices like")
        elif row.prices:
            row.errors.append("a row priced like another model can't have its own prices")
        elif row.rates:
            row.errors.append("a row priced like another model can't have custom rates")
        else:
            row.same_as = {
                "model": strip_invisible(as_str(target.get("model"))),
                "provider": strip_invisible(as_str(target.get("provider"))),
            }
    elif not row.prices and not row.rates and not row.errors:
        row.errors.append("no price in this row")
    return row


def parse_rates(raw: object, errors: list[str]) -> list[SheetRate]:
    if raw is None:
        return []
    if not isinstance(raw, dict):
        errors.append(
            'rates must be an object, like {"web_search_requests": {"price": 10, "per": 1000}}'
        )
        return []
    rates: list[SheetRate] = []
    seen: set[str] = set()
    for sent_key, spec in raw.items():
        key = usage_key(as_str(sent_key))
        if not key:
            errors.append("a rate has no usage key")
            continue
        if key.lower() in seen:
            errors.append(f"the rate for {key} is given twice")
            continue
        seen.add(key.lower())
        entry = as_dict(spec)
        if not entry or set(entry) - {"price", "per"}:
            errors.append(
                f'{key}: write the rate as {{"price": <dollars>, "per": <units the price is for>}}'
            )
            continue
        try:
            price = parse_price(entry.get("price"))
        except ValueError as error:
            errors.append(f"{key} price {error}")
            continue
        per = entry.get("per")
        if not isinstance(per, int) or isinstance(per, bool) or not 1 <= per <= MAX_RATE_PER:
            errors.append(
                f"{key}: per is how many units the price is for, a whole number from 1 to "
                f"{MAX_RATE_PER:,}"
            )
            continue
        if price < 0:
            errors.append(f"{key} can't be negative")
            continue
        if price == 0:
            errors.append(
                f"{key} must be above 0. Leave it out if this model doesn't charge for it"
            )
            continue
        rates.append(SheetRate(key=key, price=price, per=per))
    return rates


@dataclass(frozen=True)
class FileField:
    ref: str
    spec: Json | None
    errors: list[str]
    sent_key: str = ""


def parse_fields(raw: object) -> list[FileField]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        return [FileField(ref="fields", spec=None, errors=["fields must be a list"])]
    return [parse_field(item, position) for position, item in enumerate(raw, start=1)]


def parse_field(raw: object, position: int) -> FileField:
    data = as_dict(raw)
    sent_key = as_str(data.get("key")).strip()
    key = usage_key(sent_key)
    ref = f"field {key}" if key else f"field {position}"
    errors: list[str] = []
    if not data:
        return FileField(ref=ref, spec=None, errors=["each field must be a JSON object"])
    unknown = sorted(name for name in data if name not in FIELD_SPEC_KEYS)
    if unknown:
        errors.append(f"unknown fields: {', '.join(unknown)}")
    if not key:
        errors.append("no key: the usage key spans send")
    elif len(key) > MAX_FIELD_KEY_LENGTH or not all(
        part and all(char.isascii() and (char.isalnum() or char == "_") for char in part)
        for part in key.split(".")
    ):
        errors.append(
            f"the key is up to {MAX_FIELD_KEY_LENGTH} letters, digits and underscores, in parts "
            "joined by dots"
        )
    label = strip_invisible(as_str(data.get("label")))
    if not label:
        errors.append("no label")
    elif len(label) > MAX_LABEL_LENGTH:
        errors.append(f"the label is longer than {MAX_LABEL_LENGTH} characters")
    unit = as_str(data.get("unit"))
    if unit not in UNIT_NAMES:
        errors.append(f"unit '{unit}' is not one of {', '.join(UNIT_NAMES)}")
    per = data.get("per")
    if not isinstance(per, int) or isinstance(per, bool) or not 1 <= per <= MAX_RATE_PER:
        errors.append(
            f"per is how many units its rates are quoted per, a whole number from 1 to "
            f"{MAX_RATE_PER:,}"
        )
        per = 1
    category = as_str(data.get("category")) or CATEGORY_OF_UNIT.get(unit, "other")
    if category not in CATEGORIES:
        errors.append(f"category '{category}' is not one of {', '.join(CATEGORIES)}")
    spec: Json = {
        "field_key": key,
        "label": label,
        "category": category,
        "unit": unit,
        "rate_per": per,
    }
    note = as_str(data.get("note")).strip()
    if note:
        spec["note"] = note
    return FileField(ref=ref, spec=spec, errors=errors, sent_key=sent_key)


@dataclass(frozen=True)
class RowsFile:
    sha256: str
    rows: list[SheetRow]
    fields: list[FileField] = field(default_factory=list)


def load_json_file(path: str) -> tuple[bytes, object]:
    try:
        raw = Path(path).read_bytes()
    except OSError as error:
        raise Stop(f"Can't read {path}: {error.strerror}", EXIT_INVALID) from None
    try:
        # Decimal, not float: an unquoted price keeps every digit the sheet wrote.
        return raw, json.loads(raw.decode("utf-8"), parse_float=Decimal)
    # Decimal refuses an exponent past its limits with InvalidOperation, which isn't a ValueError.
    except (ValueError, InvalidOperation) as error:
        raise Stop(f"{path} is not valid JSON: {error}", EXIT_INVALID) from None


def read_rows_file(path: str) -> RowsFile:
    raw, data = load_json_file(path)
    document = as_dict(data)
    rows = as_list(data) if isinstance(data, list) else as_list(document.get("rows"))
    if not isinstance(document.get("unit"), (str, type(None))):
        raise Stop("unit must be text", EXIT_INVALID)
    unit = as_str(document.get("unit")) or "per_1m"
    if unit not in UNITS:
        raise Stop(f"unit '{unit}' is not one of {', '.join(UNITS)}", EXIT_INVALID)
    if not rows:
        raise Stop(f"{path} has no rows", EXIT_INVALID)
    return RowsFile(
        sha256=hashlib.sha256(raw).hexdigest(),
        rows=[parse_row(row, position, unit) for position, row in enumerate(rows, start=1)],
        fields=parse_fields(document.get("fields")),
    )


@dataclass
class Plan:
    version: int
    rows: list[Json]
    sheet_by_index: dict[int, SheetRow]
    sheet_rows: list[SheetRow]
    book: FieldBook = field(default_factory=lambda: FieldBook(is_enabled=None))
    fields: list[Json] | None = None
    field_refs: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def errors(self) -> list[SheetRow]:
        return [row for row in self.sheet_rows if row.errors]


def merge(saved: Json, sheet: SheetRow) -> Json:
    incoming = sheet.to_api()
    incoming["model"] = saved.get("model", sheet.model)
    incoming["provider"] = saved.get("provider", sheet.provider)
    if incoming.get("kind") != saved.get("kind"):
        if "note" not in incoming and "note" in saved:
            incoming["note"] = saved["note"]
        return incoming
    return {**saved, **incoming}


def rates_unavailable(book: FieldBook) -> str | None:
    if book.is_enabled is None:
        return RATES_TOO_OLD
    return None if book.is_enabled else RATES_OFF


def accept_fields(
    book: FieldBook, file_fields: Sequence[FileField]
) -> tuple[list[Json], list[SheetRow], list[str]]:
    accepted: list[Json] = []
    problems: list[SheetRow] = []
    warnings: list[str] = []
    for item in file_fields:
        errors = list(item.errors)
        spec = item.spec
        key = as_str((spec or {}).get("field_key"))
        if spec is None or errors:
            book.refused_keys.add(key.lower())
            problems.append(problem_at(item.ref, errors))
            continue
        unavailable = rates_unavailable(book)
        known = book.find(key)
        if unavailable:
            errors.append(f"{unavailable}. Or remove this field")
        elif known is not None and as_dict(known) in book.built_in:
            errors.append(f"{key} is a built-in field: rate it in a row without defining it")
        elif known is not None and as_dict(known) in book.new:
            errors.append(f"{key} is defined twice")
        elif known is not None:
            if (as_int(known.get("rate_per")) or 1, as_str(known.get("unit"))) != (
                spec["rate_per"],
                spec["unit"],
            ):
                quoted = describe_per(as_int(known.get("rate_per")) or 1, as_str(known.get("unit")))
                errors.append(
                    f"{key} is already a field quoted {quoted}: rate it that way, or give the new "
                    "price another key"
                )
            else:
                saved_label, file_label = as_str(known.get("label")), as_str(spec["label"])
                if saved_label != file_label:
                    warnings.append(
                        f'  [{item.ref}] {key} is already a field, labelled "{saved_label}". The '
                        f'label "{file_label}" is ignored: change it in the Cost center.'
                    )
                continue
        if errors:
            book.refused_keys.add(key.lower())
            problems.append(problem_at(item.ref, errors))
            continue
        accepted.append(spec)
        book.new.append(spec)
        if item.sent_key != key:
            warnings.append(
                f"  [{item.ref}] {item.sent_key} is saved as {key}: Opik stores span usage "
                f"without the {ORIGINAL_USAGE} prefix."
            )
    if len(book.own) + len(accepted) > MAX_FIELDS:
        problems.append(
            problem_at(
                "fields",
                [
                    f"an organization has at most {MAX_FIELDS} fields of its own: it has "
                    f"{len(book.own)}, and the file adds {len(accepted)}"
                ],
            )
        )
    return accepted, problems, warnings


def sheet_rates(sheet: SheetRow, book: FieldBook, saved: Json | None) -> list[Json] | None:
    unavailable = rates_unavailable(book)
    if unavailable:
        sheet.errors.append(f"{unavailable}. Or mark this row skip")
        return None
    keeps_saved = saved is not None and saved.get("kind") == "fixed"
    merged = [dict(as_dict(rate)) for rate in as_list((saved or {}).get("custom_rates"))]
    merged = merged if keeps_saved else []
    for rate in sheet.rates:
        known = book.find(rate.key)
        if known is None:
            if rate.key.lower() not in book.refused_keys:
                sheet.errors.append(
                    f"no field reads {rate.key}: add it to the file's fields with its label, unit "
                    "and per, or use a key Opik already prices"
                )
            continue
        key = as_str(known.get("field_key"))
        rate_per = as_int(known.get("rate_per")) or 1
        unit = as_str(known.get("unit"))
        per = describe_per(rate_per, unit)
        sheet_per = describe_per(rate.per, unit)
        value, is_exact = quoted_rate(rate.price, per=rate.per, rate_per=rate_per)
        if value > MAX_RATE:
            sheet.errors.append(f"{key} is over ${MAX_RATE:,} {per}")
            continue
        if value == 0:
            smallest = plain(SMALLEST_RATE)
            sheet.errors.append(
                f"{key}: ${plain(rate.price)} {sheet_per} is under ${smallest} {per}"
            )
            continue
        if not is_exact:
            sheet.notes.append(
                f"{key} ${plain(rate.price)} {sheet_per} is rounded to ${plain(value)} {per}"
            )
        existing = next(
            (item for item in merged if as_str(item.get("field_key")).lower() == key.lower()), None
        )
        if existing is not None:
            existing["rate"] = plain(value)
        else:
            merged.append({"field_key": key, "rate": plain(value)})
    if len(merged) > MAX_RATES_PER_ROW:
        sheet.errors.append(
            f"at most {MAX_RATES_PER_ROW} custom rates on a model, this one would have "
            f"{len(merged)}"
        )
    return None if sheet.errors else merged


def editable_field(item: Json) -> Json:
    return {name: item[name] for name in EDITABLE_FIELD_KEYS if item.get(name) is not None}


def build_plan(
    current: Json, sheet_rows: list[SheetRow], file_fields: Sequence[FileField] = ()
) -> Plan:
    book = FieldBook.of(current)
    new_fields, field_problems, field_warnings = accept_fields(book, file_fields)
    rows = [
        {k: v for k, v in as_dict(row).items() if k not in READ_ONLY_FIELDS}
        for row in as_list(current.get("rows"))
    ]
    index_by_key = {row_key(row): index for index, row in enumerate(rows)}
    first_by_key: dict[Key, SheetRow] = {}
    sheet_by_index: dict[int, SheetRow] = {}
    for sheet in sheet_rows:
        if sheet.skip or sheet.errors:
            continue
        earlier = first_by_key.get(sheet.key)
        if earlier is not None:
            sheet.errors.append(f"the same model and provider as {earlier.ref}")
            continue
        first_by_key[sheet.key] = sheet
        index = index_by_key.get(sheet.key)
        if sheet.rates:
            sheet.custom_rates = sheet_rates(sheet, book, None if index is None else rows[index])
            if sheet.errors:
                continue
        if index is None:
            rows.append(sheet.to_api())
            index = len(rows) - 1
        else:
            rows[index] = merge(rows[index], sheet)
        sheet_by_index[index] = sheet
    rated = {rate.key.lower() for sheet in sheet_rows for rate in sheet.rates}
    refs = {usage_key(as_str((item.spec or {}).get("field_key"))): item.ref for item in file_fields}
    for spec in new_fields:
        key = as_str(spec.get("field_key"))
        if key.lower() not in rated:
            field_problems.append(
                problem_at(refs.get(key, "fields"), [f"no row rates {key}: rate it, or remove it"])
            )
    plan = Plan(
        as_int(current.get("version")),
        rows,
        sheet_by_index,
        [*sheet_rows, *field_problems],
        book=book,
        field_refs=refs,
        warnings=field_warnings,
    )
    if new_fields:
        plan.fields = [*(editable_field(item) for item in book.own), *new_fields]
    return plan


def send(connection: Connection, plan: Plan, *, dry_run: bool) -> Json:
    try:
        return as_dict(
            call(
                connection,
                "PUT",
                "",
                {
                    "rows": plan.rows,
                    **({"fields": plan.fields} if plan.fields is not None else {}),
                    "expected_version": plan.version,
                },
                dry_run=dry_run,
            )
        )
    except OpikError as error:
        if error.status == 422:
            attach_problems(plan, as_list(as_dict(error.body).get("errors")))
            return {}
        raise stop_for(error, connection, writing=True) from None


def attach_problems(plan: Plan, problems: list[object]) -> None:
    for raw in problems:
        problem = as_dict(raw)
        index = problem.get("row")
        message = as_str(problem.get("message")) or as_str(problem.get("code")) or as_str(raw)
        sheet = plan.sheet_by_index.get(index) if isinstance(index, int) else None
        if sheet is not None:
            sheet.errors.append(message)
            continue
        if isinstance(index, int):
            where = _saved_row_label(plan, index)
        else:
            where = _field_label(plan, as_str(problem.get("field")))
        plan.sheet_rows.append(problem_at(where, [message]))


def _field_label(plan: Plan, path: str) -> str:
    if path.startswith("fields[") and plan.fields is not None:
        position = path[len("fields[") :].partition("]")[0]
        if position.isdigit() and int(position) < len(plan.fields):
            key = as_str(plan.fields[int(position)].get("field_key"))
            return plan.field_refs.get(key, f"field {key}")
    return "the fields" if path.startswith("fields") else "the list"


def _saved_row_label(plan: Plan, index: int) -> str:
    if 0 <= index < len(plan.rows):
        row = plan.rows[index]
        return f"saved row {name_of(row)}"
    return f"row {index}"


def resolve(connection: Connection, model: str, provider: str) -> Json:
    return as_dict(call(connection, "POST", "/resolve", {"model": model, "provider": provider}))


def resolve_quietly(connection: Connection, model: str, provider: str) -> Json | None:
    try:
        return resolve(connection, model, provider)
    except (OpikError, Stop):
        return None


def lines_of(answer: Json) -> list[Json]:
    return [as_dict(line) for line in as_list(answer.get("lines"))]


def row_whose_rates_apply(answer: Json) -> Json:
    match = as_dict(answer.get("match"))
    row = as_dict(match.get("row"))
    return row if row.get("kind") == "fixed" else as_dict(match.get("target_row"))


def rates_of(lines: list[Json]) -> str:
    return " · ".join(
        f"{LINE_LABELS.get(name, name)} {as_str(line.get('rate_per_million'))} ({whose})"
        for line in lines
        for name in [as_str(line.get("name"))]
        for whose in [WHOSE.get(as_str(line.get("source")), "")]
        if whose
    )


def rates_by_key(row: Json) -> dict[str, str]:
    return {
        as_str(rate.get("field_key")): as_str(rate.get("rate"))
        for rate in map(as_dict, as_list(row.get("custom_rates")))
    }


def rate_changes(*, before: Json, after: Json, book: FieldBook) -> list[str]:
    old, new = rates_by_key(before), rates_by_key(after)
    parts = []
    for key in [*old, *(key for key in new if key not in old)]:
        if old.get(key) == new.get(key):
            continue
        per = book.per(key)
        was = f"${old[key]}" if key in old else "not set"
        now = f"${new[key]}" if key in new else "removed"
        parts.append(f"rate {key} {was} → {now}{f' {per}' if per else ''}")
    return parts


def rates_of_row(row: Json, book: FieldBook) -> str:
    return ", ".join(
        f"{key} {book.rate_text(key=key, rate=rate)}" for key, rate in rates_by_key(row).items()
    )


def changes_between(before: Json, after: Json, book: FieldBook, *, priced_now: Json | None) -> str:
    parts = []
    for name in FIELDS:
        old, new = as_str(before.get(name)), as_str(after.get(name))
        if old != new:
            parts.append(f"{LABELS[name]} {old or '—'} → {new or '—'}")
    parts.extend(rate_changes(before=before, after=after, book=book))
    if before.get("kind") != after.get("kind"):
        parts.append(f"kind {as_str(before.get('kind'))} → {as_str(after.get('kind'))}")
    target = target_change(before=before, after=after, book=book, priced_now=priced_now)
    if target:
        parts.append(target)
    if as_str(before.get("note")) != as_str(after.get("note")):
        parts.append("note changed")
    return " · ".join(parts)


def target_change(*, before: Json, after: Json, book: FieldBook, priced_now: Json | None) -> str:
    old, new = as_dict(before.get("alias_of")), as_dict(after.get("alias_of"))
    if old == new:
        return ""
    if not old:
        return f"priced like {name_of(new)}"
    if new:
        return f"priced like {name_of(old)} → {name_of(new)}"
    stopped = f"no longer priced like {name_of(old)}"
    if priced_now is None:
        return f"{stopped}, so it stops inheriting that model's other prices and its custom rates"
    lost = no_longer_inherited(after, priced_now, book)
    return f"{stopped}, so it stops inheriting {lost}" if lost else stopped


def no_longer_inherited(row: Json, priced_now: Json, book: FieldBook) -> str:
    prices = [
        f"{LINE_LABELS.get(name, name)} {as_str(line.get('rate_per_million'))}"
        for line in lines_of(priced_now)
        for name in [as_str(line.get("name"))]
        if as_str(line.get("source")) in WHOSE and not as_str(row.get(f"{name}_price"))
    ]
    kept = {key.lower() for key in rates_by_key(row)}
    rates = [
        f"{key} {book.rate_text(key=key, rate=rate)}"
        for key, rate in rates_by_key(row_whose_rates_apply(priced_now)).items()
        if key.lower() not in kept
    ]
    lost = [", ".join(prices)] if prices else []
    if rates:
        lost.append(f"the rates {', '.join(rates)}")
    return " and ".join(lost)


def prices_of(row: Json, book: FieldBook | None = None) -> str:
    if row.get("kind") == "alias":
        return f"priced like {name_of(as_dict(row.get('alias_of')))}"
    parts = [f"{LABELS[name]} {as_str(row[name])}" for name in FIELDS if as_str(row.get(name))]
    rates = rates_of_row(row, book or FieldBook(is_enabled=None))
    if rates:
        parts.append(f"rates: {rates}")
    return " · ".join(parts)


def over_built_in(row: Json, lines: list[Json], book: FieldBook) -> str:
    rates = {as_str(line.get("name")): line for line in lines}
    parts = []
    for name in FIELDS:
        new = as_str(row.get(name))
        if not new:
            continue
        line = rates.get(name.removesuffix("_price"), {})
        old = as_str(line.get("rate_per_million")) if line.get("source") == "built_in" else ""
        parts.append(f"{LABELS[name]} {old} → {new}" if old else f"{LABELS[name]} {new}")
    custom = rates_of_row(row, book)
    if custom:
        parts.append(f"rates: {custom}")
    return " · ".join(parts)


def takeover_warning(sheet: SheetRow, row: Json, priced_now: Json, book: FieldBook) -> str | None:
    taken_from = as_dict(as_dict(priced_now.get("match")).get("row"))
    if not taken_from or row_key(taken_from) == row_key(row):
        return None
    now = how_priced(priced_now, as_str(row.get("provider")))
    if taken_from.get("kind") == "fixed":
        now = f"{now}: {prices_of(taken_from, book)}"
    if row.get("kind") == "alias":
        then = f"they are priced like {name_of(as_dict(row.get('alias_of')))}"
    else:
        then = "they use this row, plus the built-in prices for anything it leaves out"
    return (
        f"  [{sheet.ref}] {sheet.label()}: spans with this name are priced now by {now}. "
        f"After the save {then}."
    )


@dataclass
class Outcome:
    updated: int = 0
    added: int = 0
    unchanged: int = 0
    new_fields: int = 0
    lines: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def current_pricing(connection: Connection, result: Json) -> dict[Key, Json]:
    rows = [as_dict(row) for row in as_list(result.get("created"))]
    for change in map(as_dict, as_list(result.get("updated"))):
        before = as_dict(change.get("before"))
        if before.get("kind") == "alias" and as_dict(change.get("after")).get("kind") == "fixed":
            rows.append(before)
    pricing: dict[Key, Json] = {}
    for row in rows:
        answer = resolve_quietly(connection, as_str(row.get("model")), as_str(row.get("provider")))
        if answer is not None:
            pricing[row_key(row)] = answer
    return pricing


def classify(plan: Plan, result: Json, priced_now: dict[Key, Json]) -> Outcome:
    created = {row_key(row): row for row in map(as_dict, as_list(result.get("created")))}
    updated = {
        row_key(as_dict(change.get("after"))): (
            as_dict(change.get("before")),
            as_dict(change.get("after")),
        )
        for change in map(as_dict, as_list(result.get("updated")))
    }
    custom = {
        index
        for warning in map(as_dict, as_list(result.get("warnings")))
        if warning.get("code") == "no_base"
        for index in [warning.get("row")]
        if isinstance(index, int)
    }
    outcome = Outcome()
    book = plan.book
    for created_field in map(as_dict, as_list(result.get("fields_created"))):
        field_key = as_str(created_field.get("field_key"))
        outcome.new_fields += 1
        outcome.lines.append(
            entry(
                "NEW",
                f"field {as_str(created_field.get('label'))} ({field_key})",
                plan.field_refs.get(field_key, "fields"),
                "quoted "
                + describe_per(
                    as_int(created_field.get("rate_per")) or 1, as_str(created_field.get("unit"))
                ),
            )
        )
    for index, sheet in plan.sheet_by_index.items():
        key = row_key(plan.rows[index])
        if key in updated:
            before, after = updated[key]
            outcome.updated += 1
            detail = changes_between(before, after, book, priced_now=priced_now.get(key))
            outcome.lines.append(entry("UPDATE", sheet.label(), sheet.ref, detail))
        elif key in created:
            row = created[key]
            outcome.added += 1
            takeover = takeover_warning(sheet, row, priced_now.get(key, {}), book)
            if takeover:
                outcome.warnings.append(takeover)
            if row.get("kind") == "alias":
                outcome.lines.append(entry("NEW", name_of(row), sheet.ref, prices_of(row, book)))
            elif index in custom:
                label = f"{name_of(row)} (custom model)"
                outcome.lines.append(entry("NEW", label, sheet.ref, prices_of(row, book)))
            elif not as_str(row.get("provider")):
                label = f"{name_of(row)} (replaces the built-in price on every provider)"
                outcome.lines.append(entry("NEW", label, sheet.ref, prices_of(row, book)))
            else:
                label = f"{name_of(row)} (replaces the built-in price)"
                lines = lines_of(priced_now.get(key, {}))
                outcome.lines.append(
                    entry("NEW", label, sheet.ref, over_built_in(row, lines, book))
                )
        else:
            outcome.unchanged += 1
            outcome.lines.append(entry("SAME", sheet.label(), sheet.ref))
    return outcome


def entry(status: str, label: str, ref: str, detail: str = "") -> str:
    head = f"{status:<8} {label}   [{ref}]" if label else f"{status:<8} [{ref}]"
    return f"{head}\n         {detail}" if detail else head


def warnings_for(plan: Plan, result: Json) -> list[str]:
    lines = []
    for warning in map(as_dict, as_list(result.get("warnings"))):
        index = warning.get("row")
        sheet = plan.sheet_by_index.get(index) if isinstance(index, int) else None
        if isinstance(index, int) and sheet is None:
            continue
        where = f"[{sheet.ref}] {sheet.label()}: " if sheet else ""
        lines.append(f"  {where}{as_str(warning.get('message'))} ({as_str(warning.get('code'))})")
    return lines


def problem_lines(plan: Plan) -> list[str]:
    return [
        entry("ERROR", sheet.label(), sheet.ref, "; ".join(sheet.errors))
        for sheet in plan.sheet_rows
        if sheet.errors
    ]


def skipped_lines(plan: Plan) -> list[str]:
    return [
        entry("SKIPPED", sheet.label() if sheet.model else "", sheet.ref, sheet.skip)
        for sheet in plan.sheet_rows
        if sheet.skip
    ]


def new_fields_text(count: int) -> str:
    if not count:
        return ""
    return f" {count} new {'field' if count == 1 else 'fields'}."


def totals(outcome: Outcome, plan: Plan) -> str:
    errors = len(plan.errors)
    skipped = sum(1 for sheet in plan.sheet_rows if sheet.skip)
    fields = new_fields_text(outcome.new_fields)
    return (
        f"Totals: {outcome.updated} updated, {outcome.added} new, {outcome.unchanged} unchanged, "
        f"{errors} with errors, {skipped} skipped.{fields}"
    )


def print_problems_and_stop(plan: Plan) -> None:
    say("\n".join(problem_lines(plan) + skipped_lines(plan)))
    say()
    say(totals(Outcome(), plan))
    if not plan.errors:
        say("Nothing to save: every row is skipped.")
        raise Stop("", 0)
    say("Nothing is saved until every error is fixed, or its row is marked skip. Preview again.")
    raise Stop("", EXIT_INVALID)


def preview(connection: Connection, path: str) -> Plan:
    rows_file = read_rows_file(path)
    current = fetch_list(connection)
    plan = build_plan(current, rows_file.rows, rows_file.fields)
    say(connection.describe())
    saved_rows = len(as_list(current.get("rows")))
    say(f"Price list version {plan.version}, {saved_rows} saved rows. {UNIT_NOTE}")
    say("Preview only: nothing is saved.\n")
    if plan.errors or not plan.sheet_by_index:
        print_problems_and_stop(plan)
    result = send(connection, plan, dry_run=True)
    if plan.errors or not result:
        print_problems_and_stop(plan)
    if as_list(result.get("deleted")) or as_list(result.get("fields_deleted")):
        raise Stop(
            "The preview would delete saved rows or fields, which an upload never does. Nothing "
            "was saved.",
            EXIT_FAILED,
        )
    outcome = classify(plan, result, current_pricing(connection, result))
    say("\n".join(outcome.lines + skipped_lines(plan)))
    warnings = [*plan.warnings, *outcome.warnings, *warnings_for(plan, result)]
    if warnings:
        say("\nWarnings (the rows save, but check them):")
        say("\n".join(warnings))
    notes = [
        f"  [{sheet.ref}] {sheet.label()}: {note}"
        for sheet in plan.sheet_by_index.values()
        for note in sheet.notes
    ]
    if notes:
        say("\nRounded to the 10 decimals a rate keeps:")
        say("\n".join(notes))
    say("")
    say(totals(outcome, plan))
    if outcome.updated or outcome.added:
        say("To save after the user confirms:")
        command = ["python3", str(Path(__file__).resolve()), "save", str(Path(path).resolve())]
        say(
            f"  {shlex.join(command)} --expected-version {plan.version} "
            f"--rows-sha256 {rows_file.sha256}"
        )
    else:
        say("Nothing to save: every row already matches the saved prices.")
    return plan


def alias_target_key(target: Json) -> Key:
    model = strip_invisible(as_str(target.get("model")))
    return model, provider_key(as_str(target.get("provider")), model)


def verify(connection: Connection, plan: Plan) -> list[str]:
    saved = fetch_list(connection)
    by_key = {row_key(row): row for row in map(as_dict, as_list(saved.get("rows")))}
    mismatches = []
    for index, sheet in plan.sheet_by_index.items():
        stored = by_key.get(row_key(plan.rows[index]))
        if stored is None:
            mismatches.append(f"{sheet.label()} [{sheet.ref}] is not in the saved list")
            continue
        sent_kind = "alias" if sheet.same_as is not None else "fixed"
        if as_str(stored.get("kind")) != sent_kind:
            mismatches.append(
                f"{sheet.label()} [{sheet.ref}] kind: saved "
                f"{as_str(stored.get('kind')) or '—'}, sent {sent_kind}"
            )
            continue
        stored_target = as_dict(stored.get("alias_of"))
        if sheet.same_as is not None and alias_target_key(stored_target) != alias_target_key(
            dict(sheet.same_as)
        ):
            mismatches.append(
                f"{sheet.label()} [{sheet.ref}] priced like: saved {name_of(stored_target)}, "
                f"sent {name_of(dict(sheet.same_as))}"
            )
            continue
        mismatches.extend(
            f"{sheet.label()} [{sheet.ref}] {LABELS[name]}: saved "
            f"{as_str(stored.get(name)) or '—'}, sent {sent}"
            for name, sent in sheet.prices.items()
            if Decimal(as_str(stored.get(name)) or "NaN") != Decimal(sent)
        )
        stored_rates = {key.lower(): rate for key, rate in rates_by_key(stored).items()}
        mismatches.extend(
            f"{sheet.label()} [{sheet.ref}] rate {key}: saved "
            f"{stored_rates.get(key.lower()) or '—'}, sent {sent}"
            for key, sent in rates_by_key({"custom_rates": sheet.custom_rates or []}).items()
            if Decimal(stored_rates.get(key.lower()) or "NaN") != Decimal(sent)
        )
    return mismatches


@dataclass
class EffectiveRates:
    lines: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)


def effective_rates(connection: Connection, plan: Plan) -> EffectiveRates:
    effective = EffectiveRates()
    for index in plan.sheet_by_index:
        row = plan.rows[index]
        answer = resolve_quietly(connection, as_str(row.get("model")), as_str(row.get("provider")))
        if answer is None:
            effective.unread.append(name_of(row))
            continue
        rates = rates_of(lines_of(answer))
        rated_by = row if row.get("kind") == "fixed" else row_whose_rates_apply(answer)
        custom = rates_of_row(rated_by, plan.book)
        if custom:
            rates = f"{rates} · custom rates: {custom}" if rates else f"custom rates: {custom}"
        if rates:
            effective.lines.append(f"  {name_of(row)}: {rates}")
        elif as_str(row.get("provider")):
            effective.lines.append(f"  {name_of(row)}: NO PRICE: new spans cost $0.")
        else:
            effective.lines.append(
                f"  {name_of(row)}: NO PRICE for spans that send no provider: they cost $0. "
                "Run check with the provider its spans send."
            )
    return effective


def save(connection: Connection, path: str, expected_version: int, rows_sha256: str) -> None:
    rows_file = read_rows_file(path)
    if rows_file.sha256 != rows_sha256.strip().lower():
        raise Stop(
            "The rows file changed since its preview, so the user hasn't seen these rows. "
            "Nothing was saved. Run preview again and ask the user again.",
            EXIT_INVALID,
        )
    current = fetch_list(connection)
    if as_int(current.get("version")) != expected_version:
        raise Stop(
            f"The price list is at version {as_int(current.get('version'))}, not "
            f"{expected_version} as previewed: someone saved in between. Nothing was saved. "
            "Run preview again and confirm the new changes.",
            EXIT_CONFLICT,
        )
    plan = build_plan(current, rows_file.rows, rows_file.fields)
    if plan.errors or not plan.sheet_by_index:
        print_problems_and_stop(plan)
    say(connection.describe())
    result = send(connection, plan, dry_run=False)
    if plan.errors or not result:
        print_problems_and_stop(plan)
    if not result.get("saved"):
        say("Nothing saved: every row already matches the saved prices.")
        return
    outcome = classify(plan, result, {})
    skipped = sum(1 for sheet in plan.sheet_rows if sheet.skip)
    fields = new_fields_text(outcome.new_fields)
    say(
        f"Saved price list version {as_int(result.get('version'))}: {outcome.updated} updated, "
        f"{outcome.added} new, {outcome.unchanged} unchanged, {skipped} skipped.{fields}"
    )
    try:
        mismatches = verify(connection, plan)
    except Stop as error:
        raise Stop(
            f"The prices are saved as version {as_int(result.get('version'))}, but reading them "
            f"back failed: {error} Don't save again: run show to see the saved list.",
            EXIT_FAILED,
        ) from None
    if mismatches:
        say("Check failed. The saved list differs from what was sent:")
        say("\n".join(f"  {line}" for line in mismatches))
        raise Stop("", EXIT_FAILED)
    say(f"Checked: all {len(plan.sheet_by_index)} rows read back as sent.")
    effective = effective_rates(connection, plan)
    if effective.lines:
        say("New spans of these models are now priced at (token prices in dollars per 1M tokens):")
        say("\n".join(effective.lines))
    if effective.unread:
        say(
            f"Opik didn't say how new spans of {', '.join(effective.unread)} are priced. "
            "The prices are saved; run check for these models to see their rates."
        )
    say("Spans logged before keep their cost. Every Opik server uses the new prices within 60 s.")
    place = connection.cost_center_location()
    if place:
        say(f"Cost center: {place}")


def describe_fields(items: list[Json]) -> str:
    return "; ".join(
        f"{as_str(item.get('label'))} ({as_str(item.get('field_key'))}) "
        f"{describe_per(as_int(item.get('rate_per')) or 1, as_str(item.get('unit')))}"
        for item in items
    )


def show(connection: Connection) -> None:
    current = fetch_list(connection)
    rows = [as_dict(row) for row in as_list(current.get("rows"))]
    book = FieldBook.of(current)
    say(connection.describe())
    say(f"Price list version {as_int(current.get('version'))}, {len(rows)} rows. {UNIT_NOTE}")
    if book.is_enabled is False:
        say("Custom rates: off for this organization.")
    elif book.is_enabled:
        say(f"Your fields: {describe_fields(book.own) or 'none yet'}")
        say(f"Built-in fields: {describe_fields(book.built_in)}")
    for row in rows:
        note = f'   note: "{as_str(row.get("note"))}"' if as_str(row.get("note")) else ""
        say(f"  {name_of(row)}: {prices_of(row, book)}{note}")
    place = connection.cost_center_location()
    if place:
        say(f"Cost center: {place}")


def how_priced(answer: Json, provider: str) -> str:
    match = as_dict(answer.get("match"))
    if not match:
        return "NO PRICE: spans with this model and provider cost $0 now"
    form = NAME_FORMS.get(as_str(match.get("name_form")), "")
    via = f", matched by {form}" if form else ""
    row = as_dict(match.get("row"))
    if not row:
        filed_under = as_str(match.get("provider"))
        where = f" under {filed_under}" if filed_under != provider.strip().lower() else ""
        return f"built-in price{where}{via}"
    if row.get("kind") == "alias":
        return f"your row {name_of(row)}, {prices_of(row)}{via}"
    return f"your row {name_of(row)}{via}"


@dataclass(frozen=True)
class SpanName:
    model: str
    provider: str


def read_names_file(path: str) -> list[SpanName]:
    _, data = load_json_file(path)
    entries = [as_dict(entry) for entry in as_list(data)]
    # Read as empty, a provider of another type would check the model under every provider.
    if any(
        not isinstance(entry.get(name), (str, type(None)))
        for entry in entries
        for name in ("model", "provider")
    ):
        raise Stop("Each name's model and provider must be text.", EXIT_INVALID)
    names = [
        SpanName(model=as_str(entry.get("model")), provider=as_str(entry.get("provider")).strip())
        for entry in entries
    ]
    if not names:
        raise Stop(f"{path} has no names: write a list of {{model, provider}}", EXIT_INVALID)
    if any(not name.model.strip() for name in names):
        raise Stop("Give each model a name.", EXIT_INVALID)
    return names


def check(connection: Connection, path: str) -> None:
    book: FieldBook | None = None
    names = read_names_file(path)
    say(connection.describe())
    say(f"How spans are priced now. {UNIT_NOTE}")
    for name in names:
        try:
            answer = resolve(connection, name.model, name.provider)
        except OpikError as error:
            raise stop_for(error, connection) from None
        rates = rates_of(lines_of(answer))
        span = f"{name.model} · {name.provider or 'no provider'}"
        say(f"  {span}: {how_priced(answer, name.provider)}")
        if rates:
            say(f"      {rates}")
        priced_by = row_whose_rates_apply(answer)
        if rates_by_key(priced_by):
            book = book or FieldBook.of(fetch_list(connection))
            say(f"      custom rates: {rates_of_row(priced_by, book)}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=f"Read and update the model prices of an Opik organization. {UNIT_NOTE}"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="the saved price list and its version")
    check_parser = commands.add_parser(
        "check", help="how spans with the names in a JSON file are priced now"
    )
    check_parser.add_argument(
        "names_file",
        help='a JSON list of {"model": ..., "provider": ...}; leave provider out for none',
    )
    preview_parser = commands.add_parser(
        "preview", help="what a rows file would change; saves nothing"
    )
    preview_parser.add_argument("rows_file")
    save_parser = commands.add_parser(
        "save", help="save a rows file, only at the previewed version"
    )
    save_parser.add_argument("rows_file")
    save_parser.add_argument("--expected-version", type=int, required=True)
    save_parser.add_argument(
        "--rows-sha256", required=True, help="the rows file's fingerprint the preview printed"
    )
    args = parser.parse_args(argv)
    try:
        connection = load_connection()
        if args.command == "show":
            show(connection)
        elif args.command == "check":
            check(connection, args.names_file)
        elif args.command == "preview":
            preview(connection, args.rows_file)
        else:
            save(connection, args.rows_file, args.expected_version, args.rows_sha256)
    except Stop as stop:
        if str(stop):
            sys.stderr.write(f"{stop}\n")
        return stop.code
    return 0


if __name__ == "__main__":
    sys.exit(main())
