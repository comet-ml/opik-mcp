"""The `opik-price` skill's helper turns a sheet into a safe whole-list save.

The backend replaces the organization's whole price list on every save, so the
helper must send every saved row back, convert units exactly, and never save a
list the user didn't preview. These tests drive its command line against a stub
Opik, the way an agent runs it.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import threading
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Protocol, override

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2] / "plugins/opik/skills/opik-price/scripts/model_prices.py"
)
PRICES = "/api/v1/private/model-prices"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("opik_price_model_prices", SCRIPT)
    assert spec is not None, f"can't load {SCRIPT}"
    assert spec.loader is not None, f"can't load {SCRIPT}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


model_prices = _load_script()


@dataclass(frozen=True)
class Call:
    method: str
    path: str
    headers: dict[str, str]
    body: object


@dataclass
class StubOpik:
    url: str = ""
    answers: dict[tuple[str, str], list[tuple[int, object]]] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)

    def answer(self, *, method: str, path: str, status: int, body: object) -> None:
        self.answers.setdefault((method, path), []).append((status, body))

    def take(self, *, method: str, path: str) -> tuple[int, object]:
        queue = self.answers.get((method, path), [(404, {"message": "no stub"})])
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def sent(self, *, method: str, path: str) -> list[Call]:
        return [call for call in self.calls if call.method == method and call.path == path]


def _handler(stub: StubOpik) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            body: object = json.loads(raw) if raw else None
            stub.calls.append(Call(self.command, self.path, dict(self.headers.items()), body))
            status, answer = stub.take(method=self.command, path=self.path)
            payload = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_PUT = do_POST = _reply

        @override
        def log_message(self, format: str, *args: object) -> None:
            return

    return Handler


@pytest.fixture
def opik(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[StubOpik]:
    stub = StubOpik()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(stub))
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    stub.url = f"http://127.0.0.1:{server.server_address[1]}/api"
    monkeypatch.setattr(model_prices, "connection_from_sdk", lambda: None)
    monkeypatch.setenv("OPIK_CONFIG_PATH", str(tmp_path / "missing.config"))
    monkeypatch.setenv("OPIK_URL_OVERRIDE", stub.url)
    monkeypatch.setenv("OPIK_WORKSPACE", "team")
    monkeypatch.setenv("OPIK_API_KEY", "secret-key-123")
    yield stub
    server.shutdown()
    server.server_close()


class RunScript(Protocol):
    def __call__(self, *args: str) -> tuple[int, str]: ...


@pytest.fixture
def run(capsys: pytest.CaptureFixture[str]) -> RunScript:
    def invoke(*args: str) -> tuple[int, str]:
        code = int(model_prices.main(list(args)))
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return invoke


def _sheet(tmp_path: Path, document: object) -> str:
    path = tmp_path / "rows.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return str(path)


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _names(tmp_path: Path, names: list[dict[str, str]]) -> str:
    path = tmp_path / "names.json"
    path.write_text(json.dumps(names), encoding="utf-8")
    return str(path)


def _put_rows(call: Call) -> list[dict[str, object]]:
    body = call.body
    assert isinstance(body, dict), f"PUT body is not an object: {body!r}"
    rows = body["rows"]
    assert isinstance(rows, list)
    return [row for row in rows if isinstance(row, dict)]


GPT_4O = {
    "id": "1",
    "model": "gpt-4o",
    "provider": "openai",
    "kind": "fixed",
    "input_price": "2",
    "output_price": "8",
    "note": "contract A",
    "created_by": "admin",
}
ACME_X = {"id": "2", "model": "acme-x", "provider": "acme", "kind": "fixed", "input_price": "1"}
SAVED = {"version": 6, "rows": [GPT_4O, ACME_X]}
NOTHING_CHANGED = {
    "version": 6,
    "saved": False,
    "created": [],
    "updated": [],
    "deleted": [],
    "unchanged": 2,
    "warnings": [],
}


def test_per_token_prices_arrive_per_million_without_float_noise(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body={"version": 0, "rows": []})
    opik.answer(method="PUT", path=f"{PRICES}?dry_run=true", status=200, body=NOTHING_CHANGED)
    sheet = _sheet(
        tmp_path,
        {
            "unit": "per_token",
            "rows": [
                {"model": "m1", "provider": "acme", "input": 3e-06, "output": "0.0000025"},
                {"model": "m2", "provider": "acme", "input": "$0.0025", "unit": "per_1k"},
            ],
        },
    )

    run("preview", sheet)

    rows = _put_rows(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    assert [(row["model"], row.get("input_price"), row.get("output_price")) for row in rows] == [
        ("m1", "3", "2.5"),
        ("m2", "2.5", None),
    ]


def test_a_sheet_row_changes_only_its_own_fields_and_every_other_row_is_sent_back(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(method="PUT", path=f"{PRICES}?dry_run=true", status=200, body=NOTHING_CHANGED)
    sheet = _sheet(tmp_path, {"rows": [{"model": "GPT-4o", "provider": "OpenAI", "output": 6}]})

    run("preview", sheet)

    rows = _put_rows(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    assert rows == [
        {
            "model": "gpt-4o",
            "provider": "openai",
            "kind": "fixed",
            "input_price": "2",
            "output_price": "6",
            "note": "contract A",
        },
        {"model": "acme-x", "provider": "acme", "kind": "fixed", "input_price": "1"},
    ]


def test_the_preview_shows_each_change_against_its_sheet_row(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    before = GPT_4O
    opik.answer(
        method="PUT",
        path=f"{PRICES}?dry_run=true",
        status=200,
        body={
            **NOTHING_CHANGED,
            "updated": [{"before": before, "after": {**before, "output_price": "6"}}],
            "created": [
                {"model": "acme-y", "provider": "acme", "kind": "fixed", "input_price": "5"}
            ],
            "unchanged": 1,
            "warnings": [{"row": 2, "field": "model", "code": "no_base", "message": "No built-in"}],
        },
    )
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {"ref": "Sheet1 row 4", "model": "gpt-4o", "provider": "openai", "output": 6},
                {"ref": "Sheet1 row 5", "model": "acme-y", "provider": "acme", "input": 5},
                {"ref": "Sheet1 row 9", "skip": "batch prices aren't supported"},
            ]
        },
    )

    code, out = run("preview", sheet)

    assert code == 0, out
    assert "UPDATE   gpt-4o · openai   [Sheet1 row 4]\n         output 8 → 6" in out
    assert "NEW      acme-y · acme (custom model)   [Sheet1 row 5]" in out
    assert "SKIPPED  [Sheet1 row 9]\n         batch prices aren't supported" in out
    assert f"save {sheet} --expected-version 6" in out
    assert not opik.sent(method="PUT", path=PRICES), "a preview must only ever send a dry run"


def test_a_backend_error_points_at_the_sheet_row_and_nothing_can_be_saved(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(
        method="PUT",
        path=f"{PRICES}?dry_run=true",
        status=422,
        body={
            "errors": [
                {"row": 2, "field": "cache_read_price", "code": "x", "message": "must be > 0"}
            ]
        },
    )
    sheet = _sheet(
        tmp_path,
        {"rows": [{"ref": "B7", "model": "acme-y", "provider": "acme", "cache_read": 0}]},
    )

    code, out = run("preview", sheet)

    assert code == model_prices.EXIT_INVALID, out
    assert "ERROR    acme-y · acme   [B7]\n         must be > 0" in out


def test_rows_that_are_wrong_before_sending_never_reach_opik(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {"ref": "r1", "model": "acme-y", "provider": "acme", "input": "1.5"},
                {"ref": "r2", "model": "ACME-Y", "provider": "acme", "input": "2"},
                {"ref": "r3", "model": "acme-z", "provider": "acme", "input": "€3"},
            ]
        },
    )

    code, out = run("preview", sheet)

    assert code == model_prices.EXIT_INVALID, out
    assert "the same model and provider as r1" in out
    assert "'€3' is not a number of dollars" in out
    assert not opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")


def test_save_refuses_when_the_list_moved_since_the_preview(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body={**SAVED, "version": 7})
    sheet = _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 6}]})

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", _sha256(sheet))

    assert code == model_prices.EXIT_CONFLICT, out
    assert "version 7, not 6" in out
    assert not opik.sent(method="PUT", path=PRICES)


def test_a_save_that_loses_the_race_is_a_conflict(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(method="PUT", path=PRICES, status=409, body={"errors": ["The list changed"]})
    sheet = _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 6}]})

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", _sha256(sheet))

    assert code == model_prices.EXIT_CONFLICT, out
    assert "Run preview again" in out


def test_a_save_is_read_back_and_reports_what_new_spans_cost(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    after = {**GPT_4O, "output_price": "6"}
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(method="GET", path=PRICES, status=200, body={"version": 7, "rows": [after, ACME_X]})
    opik.answer(
        method="PUT",
        path=PRICES,
        status=200,
        body={
            **NOTHING_CHANGED,
            "version": 7,
            "saved": True,
            "updated": [{"before": GPT_4O, "after": after}],
            "unchanged": 1,
        },
    )
    opik.answer(
        method="POST",
        path=f"{PRICES}/resolve",
        status=200,
        body={
            "lines": [
                {"name": "input", "rate_per_million": "2", "source": "organization"},
                {"name": "output", "rate_per_million": "6", "source": "organization"},
                {"name": "cache_read", "rate_per_million": "1.25", "source": "built_in"},
                {"name": "cache_write", "rate_per_million": "0", "source": "none"},
            ]
        },
    )
    sheet = _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 6}]})

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", _sha256(sheet))

    assert code == 0, out
    body = opik.sent(method="PUT", path=PRICES)[0].body
    assert isinstance(body, dict)
    assert body["expected_version"] == 6
    assert "Saved price list version 7: 1 updated, 0 new, 0 unchanged, 0 skipped." in out
    assert "Checked: all 1 rows read back as sent." in out
    assert "gpt-4o · openai: input 2 (yours) · output 6 (yours) · cache read 1.25 (built-in)" in out


def test_turned_off_prices_stop_with_the_reason(opik: StubOpik, run: RunScript) -> None:
    opik.answer(
        method="GET",
        path=PRICES,
        status=503,
        body={"code": 503, "message": "Custom model prices are disabled"},
    )

    code, out = run("show")

    assert code == model_prices.EXIT_UNAVAILABLE, out
    assert "TOGGLE_MODEL_PRICES_ENABLED" in out


class ServeAt(Protocol):
    def __call__(self, base_url: str) -> None: ...


@pytest.fixture
def served_at(opik: StubOpik, monkeypatch: pytest.MonkeyPatch) -> ServeAt:
    """Points the script at a public Opik URL and answers it from the stub."""

    def serve(base_url: str) -> None:
        monkeypatch.setenv("OPIK_URL_OVERRIDE", base_url)
        open_url = urllib.request.urlopen

        def to_stub(request: urllib.request.Request, timeout: float) -> object:
            request.full_url = request.full_url.replace(base_url, opik.url, 1)
            return open_url(request, timeout=timeout)

        monkeypatch.setattr(urllib.request, "urlopen", to_stub)

    return serve


@pytest.mark.parametrize(
    ("base_url", "said", "not_said"),
    [
        (
            "https://www.comet.com/opik/api",
            "aren't available on Opik Cloud yet",
            "TOGGLE_MODEL_PRICES_ENABLED",
        ),
        (
            "https://staging.comet.com/opik/api",
            "TOGGLE_MODEL_PRICES_ENABLED=true",
            "aren't available on Opik Cloud",
        ),
    ],
)
def test_turned_off_prices_ask_only_what_the_user_can_do_there(
    opik: StubOpik, run: RunScript, served_at: ServeAt, base_url: str, said: str, not_said: str
) -> None:
    served_at(base_url)
    opik.answer(
        method="GET",
        path=PRICES,
        status=503,
        body={"code": 503, "message": "Custom model prices are disabled"},
    )

    code, out = run("show")

    assert len(opik.sent(method="GET", path=PRICES)) == 1, "the request must reach the stub"
    assert code == model_prices.EXIT_UNAVAILABLE, out
    assert said in out
    assert not_said not in out


def test_a_wrong_opik_cloud_url_points_at_the_url_not_at_a_version(
    opik: StubOpik, run: RunScript, served_at: ServeAt
) -> None:
    served_at("https://www.comet.com/opik/api")
    opik.answer(
        method="GET", path=PRICES, status=404, body={"code": 404, "message": "HTTP 404 Not Found"}
    )

    code, out = run("show")

    assert len(opik.sent(method="GET", path=PRICES)) == 1, "the request must reach the stub"
    assert code == model_prices.EXIT_FAILED, out
    assert "check the Opik URL" in out
    assert "2.4.4" not in out


def test_an_opik_without_the_prices_api_names_the_version_it_needs(
    opik: StubOpik, run: RunScript
) -> None:
    opik.answer(
        method="GET", path=PRICES, status=404, body={"code": 404, "message": "HTTP 404 Not Found"}
    )

    code, out = run("show")

    assert code == model_prices.EXIT_UNAVAILABLE, out
    assert "need Opik 2.4.4 or later" in out


def test_a_failed_admin_check_asks_to_retry_instead_of_blaming_the_toggle(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(
        method="PUT",
        path=f"{PRICES}?dry_run=true",
        status=503,
        body={"code": 503, "message": "Could not check whether you are an organization admin"},
    )
    sheet = _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 6}]})

    code, out = run("preview", sheet)

    assert code == model_prices.EXIT_FAILED, out
    assert "Try again" in out
    assert "TOGGLE_MODEL_PRICES_ENABLED" not in out


def test_a_preview_by_a_non_admin_says_who_can_preview(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(
        method="PUT",
        path=f"{PRICES}?dry_run=true",
        status=403,
        body={"code": 403, "message": "Only organization admins can change organization settings"},
    )
    sheet = _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 6}]})

    code, out = run("preview", sheet)

    assert code == model_prices.EXIT_FORBIDDEN, out
    assert "Only an admin of the workspace's organization can preview or save prices" in out


def test_a_new_row_for_any_provider_is_not_called_a_custom_model(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    gemini = {"model": "gemini-2.5-flash", "provider": "", "kind": "fixed", "input_price": "0.25"}
    opik.answer(method="GET", path=PRICES, status=200, body={"version": 3, "rows": []})
    opik.answer(
        method="PUT",
        path=f"{PRICES}?dry_run=true",
        status=200,
        body={**NOTHING_CHANGED, "version": 3, "created": [gemini], "unchanged": 0},
    )
    sheet = _sheet(tmp_path, {"rows": [{"model": "gemini-2.5-flash", "input": "0.25"}]})

    code, out = run("preview", sheet)

    assert code == 0, out
    assert "gemini-2.5-flash · any provider (replaces the built-in price on every provider)" in out


def test_check_says_where_each_span_name_gets_its_price(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    gpt_4o_row = {"model": "gpt-4o", "provider": "openai", "kind": "fixed", "output_price": "6"}
    opik.answer(
        method="POST",
        path=f"{PRICES}/resolve",
        status=200,
        body={
            "match": {"provider": "openai", "name_form": "date_stripped", "row": gpt_4o_row},
            "lines": [
                {"name": "input", "rate_per_million": "2.5", "source": "built_in"},
                {"name": "output", "rate_per_million": "6", "source": "organization"},
                {"name": "cache_write", "rate_per_million": "0", "source": "none"},
            ],
        },
    )
    opik.answer(
        method="POST",
        path=f"{PRICES}/resolve",
        status=200,
        body={
            "match": {"provider": "openai", "name_form": "exact"},
            "lines": [{"name": "input", "rate_per_million": "0.1", "source": "built_in"}],
        },
    )
    opik.answer(method="POST", path=f"{PRICES}/resolve", status=200, body={"lines": []})

    names = _names(
        tmp_path,
        [
            {"model": "gpt-4o-2024-08-06", "provider": "openai"},
            {"model": "gpt-4.1-nano", "provider": "openai"},
            {"model": "GPT-4o (Aug)", "provider": "openai"},
        ],
    )

    code, out = run("check", names)

    assert code == 0, out
    assert [call.body for call in opik.sent(method="POST", path=f"{PRICES}/resolve")] == [
        {"model": "gpt-4o-2024-08-06", "provider": "openai"},
        {"model": "gpt-4.1-nano", "provider": "openai"},
        {"model": "GPT-4o (Aug)", "provider": "openai"},
    ]
    assert (
        "gpt-4o-2024-08-06 · openai: your row gpt-4o · openai, matched by its name without the date"
        "\n      input 2.5 (built-in) · output 6 (yours)\n" in out
    )
    assert "gpt-4.1-nano · openai: built-in price\n      input 0.1 (built-in)" in out
    assert "GPT-4o (Aug) · openai: NO PRICE" in out


def test_the_api_key_is_sent_but_never_printed(opik: StubOpik, run: RunScript) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)

    code, out = run("show")

    assert code == 0, out
    assert opik.calls[0].headers.get("Authorization") == "secret-key-123"
    assert opik.calls[0].headers.get("Comet-Workspace") == "team"
    assert "secret-key-123" not in out
    assert "/team/configuration?tab=cost-center" in out


def test_an_unquoted_price_keeps_every_digit_the_sheet_wrote(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body={"version": 0, "rows": []})
    opik.answer(method="PUT", path=f"{PRICES}?dry_run=true", status=200, body=NOTHING_CHANGED)
    sheet = tmp_path / "rows.json"
    sheet.write_text(
        '{"unit": "per_token", "rows": '
        '[{"model": "m1", "provider": "acme", "input": 0.00000250000000000000001}]}',
        encoding="utf-8",
    )

    run("preview", str(sheet))

    rows = _put_rows(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    assert rows[0]["input_price"] == "2.50000000000000001"


def test_save_refuses_a_rows_file_changed_after_its_preview(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(
        method="PUT",
        path=f"{PRICES}?dry_run=true",
        status=200,
        body={
            **NOTHING_CHANGED,
            "updated": [{"before": GPT_4O, "after": {**GPT_4O, "output_price": "6"}}],
            "unchanged": 1,
        },
    )
    sheet = _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 6}]})
    _, preview_out = run("preview", sheet)
    previewed = _sha256(sheet)
    _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 1}]})

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", previewed)

    assert f"--rows-sha256 {previewed}" in preview_out
    assert code == model_prices.EXIT_INVALID, out
    assert "changed since its preview" in out
    assert not opik.sent(method="PUT", path=PRICES)


def test_the_read_back_checks_the_kind_and_the_alias_target(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    flash = {
        "model": "gw-flash",
        "provider": "bifrost",
        "kind": "alias",
        "alias_of": {"model": "gemini-2.5-flash", "provider": "gemini"},
    }
    gateway_4o = {
        "model": "gw-4o",
        "provider": "bifrost",
        "kind": "alias",
        "alias_of": {"model": "gpt-4o-mini", "provider": "openai"},
    }
    acme = {
        "model": "acme-x",
        "provider": "acme",
        "kind": "alias",
        "alias_of": {"model": "gpt-4o", "provider": "openai"},
    }
    opik.answer(method="GET", path=PRICES, status=200, body={"version": 3, "rows": []})
    opik.answer(
        method="GET",
        path=PRICES,
        status=200,
        body={"version": 4, "rows": [flash, gateway_4o, acme]},
    )
    opik.answer(
        method="PUT",
        path=PRICES,
        status=200,
        body={
            **NOTHING_CHANGED,
            "version": 4,
            "saved": True,
            "created": [flash, gateway_4o, acme],
            "unchanged": 0,
        },
    )
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "ref": "B2",
                    "model": "gw-flash",
                    "provider": "bifrost",
                    "same_as": {"model": "gemini-2.5-flash", "provider": "google_ai"},
                },
                {
                    "ref": "B3",
                    "model": "gw-4o",
                    "provider": "bifrost",
                    "same_as": {"model": "gpt-4o", "provider": "openai"},
                },
                {"ref": "B4", "model": "acme-x", "provider": "acme", "input": 1},
            ]
        },
    )

    code, out = run("save", sheet, "--expected-version", "3", "--rows-sha256", _sha256(sheet))

    assert code == model_prices.EXIT_FAILED, out
    mismatches = out.split("Check failed")[1]
    assert "gw-4o · bifrost [B3] priced like: saved gpt-4o-mini · openai, sent gpt-4o · openai" in (
        mismatches
    )
    assert "acme-x · acme [B4] kind: saved alias, sent fixed" in mismatches
    assert "gw-flash" not in mismatches


def test_a_save_says_when_opik_cant_tell_what_new_spans_cost(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    after = {**GPT_4O, "output_price": "6"}
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(method="GET", path=PRICES, status=200, body={"version": 7, "rows": [after, ACME_X]})
    opik.answer(
        method="PUT",
        path=PRICES,
        status=200,
        body={
            **NOTHING_CHANGED,
            "version": 7,
            "saved": True,
            "updated": [{"before": GPT_4O, "after": after}],
            "unchanged": 1,
        },
    )
    opik.answer(
        method="POST",
        path=f"{PRICES}/resolve",
        status=503,
        body={"code": 503, "message": "Could not check whether you are an organization admin"},
    )
    sheet = _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 6}]})

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", _sha256(sheet))

    assert code == 0, out
    assert "Checked: all 1 rows read back as sent." in out
    assert "Opik didn't say how new spans of gpt-4o · openai are priced" in out


def test_a_password_in_the_opik_url_is_never_printed(
    opik: StubOpik, run: RunScript, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = model_prices.Connection(
        url="https://reader:s3cret-pass@opik.example.com/api/",
        workspace="team",
        api_key=None,
        source="environment",
    )
    monkeypatch.setenv("OPIK_URL_OVERRIDE", "http://reader:s3cret-pass@127.0.0.1:9/api")

    code, out = run("show")

    assert "Opik https://opik.example.com/api · workspace team" in connection.describe()
    assert (
        connection.cost_center_location()
        == "https://opik.example.com/team/configuration?tab=cost-center"
    )
    assert code == model_prices.EXIT_FAILED, out
    assert "Can't reach Opik at http://127.0.0.1:9/api" in out
    assert "s3cret-pass" not in out


def test_a_field_that_is_not_text_is_an_error_not_an_empty_value(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {"ref": "r1", "model": "acme-y", "provider": 5, "input": "1"},
                {"ref": "r2", "model": "acme-z", "provider": "acme", "unit": 1000, "input": "1"},
                {
                    "ref": "r3",
                    "model": "acme-w",
                    "same_as": {"model": "gpt-4o", "provider": ["openai"]},
                },
            ]
        },
    )

    code, out = run("preview", sheet)

    assert code == model_prices.EXIT_INVALID, out
    assert "provider must be text" in out
    assert "unit must be text" in out
    assert "same_as must be an object whose model and provider are text" in out
    assert not opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")


def test_a_file_unit_that_is_not_text_stops_before_reading_rows(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    sheet = _sheet(
        tmp_path, {"unit": 1000, "rows": [{"model": "acme-y", "provider": "acme", "input": "1"}]}
    )

    code, out = run("preview", sheet)

    assert code == model_prices.EXIT_INVALID, out
    assert "unit must be text" in out
    assert not opik.calls


def test_a_rate_given_twice_in_one_row_is_an_error(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    sheet = _sheet(
        tmp_path,
        {"rows": [{"model": "acme-y", "provider": "acme", "input": "1", "input_price": "2"}]},
    )

    code, out = run("preview", sheet)

    assert code == model_prices.EXIT_INVALID, out
    assert "input is given twice, as input and input_price" in out
    assert not opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")


def test_a_save_whose_read_back_fails_says_the_prices_are_saved(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    after = {**GPT_4O, "output_price": "6"}
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(method="GET", path=PRICES, status=500, body={"message": "read failed"})
    opik.answer(
        method="PUT",
        path=PRICES,
        status=200,
        body={
            **NOTHING_CHANGED,
            "version": 7,
            "saved": True,
            "updated": [{"before": GPT_4O, "after": after}],
            "unchanged": 1,
        },
    )
    sheet = _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 6}]})

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", _sha256(sheet))

    assert code == model_prices.EXIT_FAILED, out
    assert "Saved price list version 7" in out
    assert "The prices are saved as version 7, but reading them back failed" in out
    assert "Don't save again" in out


def test_a_skipped_row_is_not_checked(opik: StubOpik, run: RunScript, tmp_path: Path) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(method="PUT", path=f"{PRICES}?dry_run=true", status=200, body=NOTHING_CHANGED)
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {"ref": "r1", "skip": "batch price", "model": 123, "unit": 1000},
                {"ref": "r2", "model": "gpt-4o", "provider": "openai", "output": 8},
            ]
        },
    )

    code, out = run("preview", sheet)

    assert code == 0, out
    assert "must be text" not in out
    assert opik.sent(method="PUT", path=f"{PRICES}?dry_run=true"), out


def test_a_read_back_that_is_not_json_still_says_the_prices_are_saved(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    after = {**GPT_4O, "output_price": "6"}
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(method="GET", path=PRICES, status=200, body=b"<html>gateway page</html>")
    opik.answer(
        method="PUT",
        path=PRICES,
        status=200,
        body={
            **NOTHING_CHANGED,
            "version": 7,
            "saved": True,
            "updated": [{"before": GPT_4O, "after": after}],
            "unchanged": 1,
        },
    )
    sheet = _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 6}]})

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", _sha256(sheet))

    assert code == model_prices.EXIT_FAILED, out
    assert "The prices are saved as version 7, but reading them back failed" in out
    assert "isn't JSON" in out


def test_check_refuses_a_provider_that_is_not_text(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    names = tmp_path / "names.json"
    names.write_text(json.dumps([{"model": "gpt-4o", "provider": 5}]), encoding="utf-8")

    code, out = run("check", str(names))

    assert code == model_prices.EXIT_INVALID, out
    assert "model and provider must be text" in out
    assert not opik.sent(method="POST", path=f"{PRICES}/resolve")


def test_check_names_every_rate_it_prints(opik: StubOpik, run: RunScript, tmp_path: Path) -> None:
    opik.answer(
        method="POST",
        path=f"{PRICES}/resolve",
        status=200,
        body={
            "match": {"provider": "acme"},
            "lines": [
                {"name": "input", "rate_per_million": "1", "source": "organization"},
                {"name": "output", "rate_per_million": "2", "source": "organization"},
                {"name": "cache_read", "rate_per_million": "0.5", "source": "built_in"},
                {"name": "cache_write", "rate_per_million": "0.6", "source": "built_in"},
            ],
        },
    )

    code, out = run("check", _names(tmp_path, [{"model": "acme-x", "provider": "acme"}]))

    assert code == 0, out
    assert (
        "input 1 (yours) · output 2 (yours) · "
        "cache read 0.5 (built-in) · cache write 0.6 (built-in)" in out
    )


def test_a_number_past_decimals_limits_stops_instead_of_crashing(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    names = tmp_path / "names.json"
    names.write_text(
        '[{"model": "gpt-4o", "provider": "openai", "seen": 1e9999999999999999999}]',
        encoding="utf-8",
    )

    code, out = run("check", str(names))

    assert code == model_prices.EXIT_INVALID, out
    assert "is not valid JSON" in out
    assert not opik.calls


def test_a_save_lists_a_row_that_prices_nothing_as_no_price(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    alias = {
        "model": "my-gpt",
        "provider": "",
        "kind": "alias",
        "alias_of": {"model": "gpt-4o-mini", "provider": ""},
    }
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(
        method="GET", path=PRICES, status=200, body={"version": 7, "rows": [GPT_4O, ACME_X, alias]}
    )
    opik.answer(
        method="PUT",
        path=PRICES,
        status=200,
        body={**NOTHING_CHANGED, "version": 7, "saved": True, "created": [alias]},
    )
    opik.answer(method="POST", path=f"{PRICES}/resolve", status=200, body={"lines": []})
    sheet = _sheet(tmp_path, {"rows": [{"model": "my-gpt", "same_as": {"model": "gpt-4o-mini"}}]})

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", _sha256(sheet))

    assert code == 0, out
    assert "Checked: all 1 rows read back as sent." in out
    assert (
        "my-gpt · any provider: NO PRICE for spans that send no provider: they cost $0. "
        "Run check with the provider its spans send." in out
    )


def test_invisible_characters_at_a_names_ends_are_dropped_like_opik_does(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=SAVED)
    opik.answer(method="PUT", path=f"{PRICES}?dry_run=true", status=200, body=NOTHING_CHANGED)
    sheet = _sheet(
        tmp_path,
        {"rows": [{"model": "\ufeffgpt-4o\u200b", "provider": "openai\u00a0", "output": 6}]},
    )

    run("preview", sheet)

    rows = _put_rows(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    assert [(row["model"], row["provider"], row.get("output_price")) for row in rows] == [
        ("gpt-4o", "openai", "6"),
        ("acme-x", "acme", None),
    ]


def test_a_refused_api_key_has_its_own_exit_code(opik: StubOpik, run: RunScript) -> None:
    opik.answer(
        method="GET", path=PRICES, status=401, body={"code": 401, "message": "Unauthorized"}
    )

    code, out = run("show")

    assert code == model_prices.EXIT_KEY_REFUSED, out
    assert code != model_prices.EXIT_FORBIDDEN
    assert "Opik refused the API key" in out


def test_inside_comet_the_cost_center_is_the_admin_dashboard_not_the_opik_tab() -> None:
    def where(url: str) -> object:
        return model_prices.Connection(
            url=url, workspace="team", api_key=None, source="environment"
        ).cost_center_location()

    assert where("https://www.comet.com/opik/api/") == (
        "https://www.comet.com, then your avatar menu → Admin dashboard → Opik cost center"
    )
    assert where("https://comet.example.com/opik/api") == (
        "https://comet.example.com, then your avatar menu → Admin dashboard → Opik cost center"
    )
    assert where("https://opik.example.com/api") == (
        "https://opik.example.com/team/configuration?tab=cost-center"
    )
