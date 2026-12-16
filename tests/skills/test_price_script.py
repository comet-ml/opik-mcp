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


SEARCHES = {
    "id": "f1",
    "field_key": "web_search_requests",
    "label": "Web searches",
    "category": "request",
    "unit": "request",
    "rate_per": 1000,
    "built_in": False,
    "created_by": "admin",
}
AUDIO_IN = {
    "field_key": "audio_input_tokens",
    "label": "Audio input tokens",
    "category": "audio",
    "unit": "token",
    "rate_per": 1_000_000,
    "built_in": True,
}
RATED_GPT_4O = {**GPT_4O, "custom_rates": [{"field_key": "web_search_requests", "rate": "8"}]}
RATED = {
    "version": 6,
    "rows": [RATED_GPT_4O, ACME_X],
    "fields": [SEARCHES],
    "built_in_fields": [AUDIO_IN],
    "custom_rates_enabled": True,
}


def _put_body(call: Call) -> dict[str, object]:
    assert isinstance(call.body, dict), f"PUT body is not an object: {call.body!r}"
    return call.body


def test_a_rate_is_quoted_per_its_fields_units_and_keeps_the_rows_other_rates(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    opik.answer(method="PUT", path=f"{PRICES}?dry_run=true", status=200, body=NOTHING_CHANGED)
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "model": "gpt-4o",
                    "provider": "openai",
                    "rates": {
                        "web_search_requests": {"price": 0.012, "per": 1},
                        "original_usage.audio_input_tokens": {"price": "40", "per": 1_000_000},
                    },
                },
                {
                    "model": "acme-x",
                    "provider": "acme",
                    "rates": {"web_search_requests": {"price": "10", "per": 1000}},
                },
            ]
        },
    )

    run("preview", sheet)

    body = _put_body(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    assert "fields" not in body, "a file that adds no field must leave the saved fields alone"
    rows = _put_rows(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    assert [row.get("custom_rates") for row in rows] == [
        [
            {"field_key": "web_search_requests", "rate": "12"},
            {"field_key": "audio_input_tokens", "rate": "40"},
        ],
        [{"field_key": "web_search_requests", "rate": "10"}],
    ]


def test_a_row_without_rates_keeps_its_saved_rates(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    opik.answer(method="PUT", path=f"{PRICES}?dry_run=true", status=200, body=NOTHING_CHANGED)
    sheet = _sheet(tmp_path, {"rows": [{"model": "gpt-4o", "provider": "openai", "output": 6}]})

    run("preview", sheet)

    rows = _put_rows(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    assert rows[0]["custom_rates"] == [{"field_key": "web_search_requests", "rate": "8"}]


def test_a_new_field_goes_with_every_saved_field_and_the_preview_names_it(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    images = {"field_key": "image_count", "label": "Images", "unit": "image", "rate_per": 1}
    after = {**ACME_X, "custom_rates": [{"field_key": "image_count", "rate": "0.04"}]}
    opik.answer(
        method="PUT",
        path=f"{PRICES}?dry_run=true",
        status=200,
        body={
            **NOTHING_CHANGED,
            "updated": [{"before": ACME_X, "after": after}],
            "unchanged": 1,
            "fields_created": [{**images, "category": "image"}],
        },
    )
    sheet = _sheet(
        tmp_path,
        {
            "fields": [{"key": "image_count", "label": "Images", "unit": "image", "per": 1}],
            "rows": [
                {
                    "ref": "Rates!B3",
                    "model": "acme-x",
                    "provider": "acme",
                    "rates": {"image_count": {"price": "0.04", "per": 1}},
                }
            ],
        },
    )

    code, out = run("preview", sheet)

    assert code == 0, out
    body = _put_body(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    assert body["fields"] == [
        {
            "field_key": "web_search_requests",
            "label": "Web searches",
            "category": "request",
            "unit": "request",
            "rate_per": 1000,
        },
        {**images, "category": "image"},
    ]
    assert (
        "NEW      field Images (image_count)   [field image_count]\n         quoted per image"
        in out
    )
    assert (
        "UPDATE   acme-x · acme   [Rates!B3]\n         rate image_count not set → $0.04 per image"
        in out
    )
    assert "0 skipped. 1 new field." in out


@pytest.mark.parametrize(
    ("listed", "reason"),
    [
        ({**RATED, "custom_rates_enabled": False}, "custom rates are off for this organization"),
        ({"version": 6, "rows": [GPT_4O, ACME_X]}, "custom rates need Opik 2.4.20 or later"),
    ],
)
def test_rates_stop_before_opik_while_custom_rates_are_unavailable(
    opik: StubOpik, run: RunScript, tmp_path: Path, listed: object, reason: str
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=listed)
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "model": "gpt-4o",
                    "provider": "openai",
                    "rates": {"web_search_requests": {"price": 10, "per": 1000}},
                }
            ]
        },
    )

    code, out = run("preview", sheet)

    assert code == 2, out
    assert reason in out
    assert not opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")


def test_a_rate_that_names_no_field_or_is_not_a_price_never_reaches_opik(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "ref": "r2",
                    "model": "acme-x",
                    "provider": "acme",
                    "rates": {"mystery_requests": {"price": 1, "per": 1}},
                },
                {
                    "ref": "r3",
                    "model": "acme-y",
                    "rates": {"web_search_requests": {"price": 0, "per": 1}},
                },
                {"ref": "r4", "model": "acme-z", "rates": {"web_search_requests": {"price": 1}}},
                {
                    "ref": "r5",
                    "model": "gateway-4o",
                    "same_as": {"model": "gpt-4o"},
                    "rates": {"web_search_requests": {"price": 1, "per": 1}},
                },
            ]
        },
    )

    code, out = run("preview", sheet)

    assert code == 2, out
    assert "no field reads mystery_requests" in out
    assert "web_search_requests must be above 0" in out
    assert "per is how many units the price is for" in out
    assert "a row priced like another model can't have custom rates" in out
    assert not opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")


def test_a_file_field_opik_cant_take_is_an_error(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    many = [{**SEARCHES, "field_key": f"key_{index}"} for index in range(49)]
    opik.answer(method="GET", path=PRICES, status=200, body={**RATED, "fields": [SEARCHES, *many]})
    sheet = _sheet(
        tmp_path,
        {
            "fields": [
                {"key": "web_search_requests", "label": "Searches", "unit": "request", "per": 1},
                {"key": "audio_input_tokens", "label": "Audio", "unit": "token", "per": 1},
                {"key": "unused_calls", "label": "Unused", "unit": "request", "per": 1},
                {"key": "image_count", "label": "Images", "unit": "image", "per": 1},
            ],
            "rows": [
                {
                    "model": "acme-x",
                    "provider": "acme",
                    "rates": {"image_count": {"price": 1, "per": 1}},
                }
            ],
        },
    )

    code, out = run("preview", sheet)

    assert code == 2, out
    assert "web_search_requests is already a field quoted per 1K requests" in out
    assert "audio_input_tokens is a built-in field" in out
    assert "an organization has at most 50 fields of its own: it has 50, and the file adds 2" in out
    assert "no row rates unused_calls" in out
    assert not opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")


def test_a_save_reads_the_rates_back_and_says_what_they_charge(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    after = {**RATED_GPT_4O, "custom_rates": [{"field_key": "web_search_requests", "rate": "12"}]}
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    opik.answer(
        method="GET", path=PRICES, status=200, body={**RATED, "version": 7, "rows": [after, ACME_X]}
    )
    opik.answer(
        method="PUT",
        path=PRICES,
        status=200,
        body={
            **NOTHING_CHANGED,
            "version": 7,
            "saved": True,
            "updated": [{"before": RATED_GPT_4O, "after": after}],
            "unchanged": 1,
        },
    )
    opik.answer(
        method="POST",
        path=f"{PRICES}/resolve",
        status=200,
        body={"lines": [{"name": "input", "rate_per_million": "2", "source": "organization"}]},
    )
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "model": "gpt-4o",
                    "provider": "openai",
                    "rates": {"web_search_requests": {"price": 12, "per": 1000}},
                }
            ]
        },
    )

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", _sha256(sheet))

    assert code == 0, out
    assert "Checked: all 1 rows read back as sent." in out
    assert (
        "gpt-4o · openai: input 2 (yours) · custom rates: web_search_requests $12 per 1K requests"
        in out
    )


def test_a_rate_that_reads_back_different_fails_the_check(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    stored = {**RATED_GPT_4O, "custom_rates": [{"field_key": "web_search_requests", "rate": "9"}]}
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    opik.answer(
        method="GET",
        path=PRICES,
        status=200,
        body={**RATED, "version": 7, "rows": [stored, ACME_X]},
    )
    opik.answer(
        method="PUT",
        path=PRICES,
        status=200,
        body={**NOTHING_CHANGED, "version": 7, "saved": True, "updated": [], "unchanged": 2},
    )
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "model": "gpt-4o",
                    "provider": "openai",
                    "rates": {"web_search_requests": {"price": 12, "per": 1000}},
                }
            ]
        },
    )

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", _sha256(sheet))

    assert code == 1, out
    assert "rate web_search_requests: saved 9, sent 12" in out


def test_show_lists_the_fields_and_each_rows_rates(opik: StubOpik, run: RunScript) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)

    code, out = run("show")

    assert code == 0, out
    assert "Your fields: Web searches (web_search_requests) per 1K requests" in out
    assert "Built-in fields: Audio input tokens (audio_input_tokens) per 1M tokens" in out
    assert (
        "gpt-4o · openai: input 2 · output 8 · rates: web_search_requests $8 per 1K requests" in out
    )


def test_check_names_the_custom_rates_of_the_row_that_prices_a_span(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    opik.answer(
        method="POST",
        path=f"{PRICES}/resolve",
        status=200,
        body={
            "match": {"provider": "openai", "name_form": "exact", "row": RATED_GPT_4O},
            "lines": [],
        },
    )

    code, out = run("check", _names(tmp_path, [{"model": "gpt-4o", "provider": "openai"}]))

    assert code == 0, out
    assert "custom rates: web_search_requests $8 per 1K requests" in out


def test_a_rate_with_no_exact_quote_is_rounded_and_the_preview_says_so(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    opik.answer(method="PUT", path=f"{PRICES}?dry_run=true", status=200, body=NOTHING_CHANGED)
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "ref": "Video!A2",
                    "model": "acme-video",
                    "rates": {"web_search_requests": {"price": "0.5", "per": 60}},
                }
            ]
        },
    )

    code, out = run("preview", sheet)

    assert code == 0, out
    rows = _put_rows(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    assert rows[-1]["custom_rates"] == [
        {"field_key": "web_search_requests", "rate": "8.3333333333"}
    ]
    assert (
        "[Video!A2] acme-video · any provider: web_search_requests $0.5 per 60 requests is "
        "rounded to $8.3333333333 per 1K requests"
    ) in out


def test_a_price_far_out_of_range_is_refused_without_crashing(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "ref": "huge",
                    "model": "acme-a",
                    "rates": {"web_search_requests": {"price": "1e999999", "per": 1}},
                },
                {
                    "ref": "tiny",
                    "model": "acme-b",
                    "rates": {"web_search_requests": {"price": "1e-999999", "per": 1}},
                },
            ]
        },
    )

    code, out = run("preview", sheet)

    assert code == 2, out
    assert "web_search_requests is over $1,000,000 per 1K requests" in out
    assert "is under $0.0000000001 per 1K requests" in out


def test_a_price_with_more_digits_than_decimal_keeps_is_still_rounded_with_a_note(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    opik.answer(method="PUT", path=f"{PRICES}?dry_run=true", status=200, body=NOTHING_CHANGED)
    price = "1.000000000000000000000000000001"
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "ref": "long",
                    "model": "acme-c",
                    "rates": {"web_search_requests": {"price": price, "per": 1000}},
                }
            ]
        },
    )

    code, out = run("preview", sheet)

    assert code == 0, out
    rows = _put_rows(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    assert rows[-1]["custom_rates"] == [{"field_key": "web_search_requests", "rate": "1"}]
    assert f"web_search_requests ${price} per 1K requests is rounded to $1 per 1K requests" in out


def test_a_row_for_a_dated_name_warns_that_it_takes_those_spans_from_the_plain_names_row(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    mini = {
        "id": "3",
        "model": "gpt-4o-mini",
        "provider": "openai",
        "kind": "fixed",
        "input_price": "0.3",
        "output_price": "1.2",
        "custom_rates": [{"field_key": "web_search_requests", "rate": "20"}],
    }
    dated = {
        "model": "gpt-4o-mini-2024-07-18",
        "provider": "openai",
        "kind": "fixed",
        "custom_rates": [{"field_key": "web_search_requests", "rate": "25"}],
    }
    nano = {"model": "gpt-4.1-nano", "provider": "openai", "kind": "fixed", "input_price": "0.05"}
    opik.answer(
        method="GET", path=PRICES, status=200, body={**RATED, "rows": [RATED_GPT_4O, ACME_X, mini]}
    )
    opik.answer(
        method="PUT",
        path=f"{PRICES}?dry_run=true",
        status=200,
        body={**NOTHING_CHANGED, "created": [dated, nano], "unchanged": 3},
    )
    opik.answer(
        method="POST",
        path=f"{PRICES}/resolve",
        status=200,
        body={
            "match": {"provider": "openai", "name_form": "date_stripped", "row": mini},
            "lines": [{"name": "input", "rate_per_million": "0.3", "source": "organization"}],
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
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "ref": "B9",
                    "model": "gpt-4o-mini-2024-07-18",
                    "provider": "openai",
                    "rates": {"web_search_requests": {"price": 25, "per": 1000}},
                },
                {"ref": "B10", "model": "gpt-4.1-nano", "provider": "openai", "input": "0.05"},
            ]
        },
    )

    code, out = run("preview", sheet)

    assert code == 0, out
    assert [call.body for call in opik.sent(method="POST", path=f"{PRICES}/resolve")] == [
        {"model": "gpt-4o-mini-2024-07-18", "provider": "openai"},
        {"model": "gpt-4.1-nano", "provider": "openai"},
    ], "each new row is looked up once, before the save"
    warnings = out.split("Warnings")[1]
    assert (
        "[B9] gpt-4o-mini-2024-07-18 · openai: spans with this name are priced now by your row "
        "gpt-4o-mini · openai, matched by its name without the date: input 0.3 · output 1.2 · "
        "rates: web_search_requests $20 per 1K requests. After the save they use this row, plus "
        "the built-in prices for anything it leaves out."
    ) in warnings
    assert "[B10]" not in warnings
    assert (
        "gpt-4.1-nano · openai (replaces the built-in price)   [B10]\n         input 0.1 → 0.05"
        in out
    )


def test_an_alias_turned_into_a_fixed_row_says_what_it_stops_inheriting(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    target = {
        "model": "acme-plus",
        "provider": "acme",
        "kind": "fixed",
        "input_price": "2.5",
        "output_price": "10",
        "custom_rates": [{"field_key": "web_search_requests", "rate": "10"}],
    }
    alias = {
        "model": "acme-alias",
        "provider": "acme",
        "kind": "alias",
        "alias_of": {"model": "acme-plus", "provider": "acme"},
    }
    fixed = {"model": "acme-alias", "provider": "acme", "kind": "fixed", "input_price": "3"}
    opik.answer(method="GET", path=PRICES, status=200, body={**RATED, "rows": [target, alias]})
    opik.answer(
        method="PUT",
        path=f"{PRICES}?dry_run=true",
        status=200,
        body={**NOTHING_CHANGED, "updated": [{"before": alias, "after": fixed}], "unchanged": 1},
    )
    opik.answer(
        method="POST",
        path=f"{PRICES}/resolve",
        status=200,
        body={
            "match": {"provider": "acme", "name_form": "exact", "row": alias, "target_row": target},
            "lines": [
                {"name": "input", "rate_per_million": "2.5", "source": "organization"},
                {"name": "output", "rate_per_million": "10", "source": "organization"},
                {"name": "cache_read", "rate_per_million": "0", "source": "none"},
            ],
        },
    )
    sheet = _sheet(
        tmp_path, {"rows": [{"ref": "C2", "model": "acme-alias", "provider": "acme", "input": 3}]}
    )

    code, out = run("preview", sheet)

    assert code == 0, out
    assert (
        "UPDATE   acme-alias · acme   [C2]\n         input — → 3 · kind alias → fixed · no longer "
        "priced like acme-plus · acme, so it stops inheriting output 10 and the rates "
        "web_search_requests $10 per 1K requests\n"
    ) in out


def test_the_read_back_of_an_alias_lists_the_custom_rates_it_bills_through_its_target(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    gateway = {
        "model": "gw-4o",
        "provider": "bifrost",
        "kind": "alias",
        "alias_of": {"model": "gpt-4o", "provider": "openai"},
    }
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    opik.answer(
        method="GET",
        path=PRICES,
        status=200,
        body={**RATED, "version": 7, "rows": [RATED_GPT_4O, ACME_X, gateway]},
    )
    opik.answer(
        method="PUT",
        path=PRICES,
        status=200,
        body={**NOTHING_CHANGED, "version": 7, "saved": True, "created": [gateway]},
    )
    opik.answer(
        method="POST",
        path=f"{PRICES}/resolve",
        status=200,
        body={
            "match": {
                "provider": "bifrost",
                "name_form": "exact",
                "row": gateway,
                "target_row": RATED_GPT_4O,
            },
            "lines": [{"name": "input", "rate_per_million": "2", "source": "organization"}],
        },
    )
    sheet = _sheet(
        tmp_path,
        {
            "rows": [
                {
                    "model": "gw-4o",
                    "provider": "bifrost",
                    "same_as": {"model": "gpt-4o", "provider": "openai"},
                }
            ]
        },
    )

    code, out = run("save", sheet, "--expected-version", "6", "--rows-sha256", _sha256(sheet))

    assert code == 0, out
    assert (
        "gw-4o · bifrost: input 2 (yours) · custom rates: web_search_requests $8 per 1K requests"
        in out
    )


def test_a_failing_row_or_field_reports_its_own_error_and_not_the_others(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    sheet = _sheet(
        tmp_path,
        {
            "fields": [
                {"key": "image_count", "label": "Images", "unit": "image", "per": 1},
                {"key": "clip_seconds", "label": "", "unit": "second", "per": 1},
            ],
            "rows": [
                {
                    "ref": "r1",
                    "model": "acme-x",
                    "provider": "acme",
                    "rates": {
                        "image_count": {"price": 1, "per": 1},
                        "web_search_requests": {"price": "2000000", "per": 1},
                    },
                },
                {
                    "ref": "r2",
                    "model": "acme-y",
                    "provider": "acme",
                    "rates": {"clip_seconds": {"price": 1, "per": 1}},
                },
            ],
        },
    )

    code, out = run("preview", sheet)

    assert code == 2, out
    assert "web_search_requests is over $1,000,000 per 1K requests" in out
    assert "ERROR    [field clip_seconds]\n         no label" in out
    assert "no row rates image_count" not in out, "r1 rates it, and r1's own error is shown"
    assert "no field reads clip_seconds" not in out, "the field's own error is shown"
    assert "(no model)" not in out
    assert "Token prices are dollars per 1M tokens." in out


def test_the_preview_says_when_a_fields_label_or_key_prefix_is_not_saved_as_written(
    opik: StubOpik, run: RunScript, tmp_path: Path
) -> None:
    images = {"field_key": "image_count", "label": "Images", "unit": "image", "rate_per": 1}
    after = {**ACME_X, "custom_rates": [{"field_key": "image_count", "rate": "0.04"}]}
    opik.answer(method="GET", path=PRICES, status=200, body=RATED)
    opik.answer(
        method="PUT",
        path=f"{PRICES}?dry_run=true",
        status=200,
        body={
            **NOTHING_CHANGED,
            "updated": [{"before": ACME_X, "after": after}],
            "unchanged": 1,
            "fields_created": [{**images, "category": "image"}],
        },
    )
    sheet = _sheet(
        tmp_path,
        {
            "fields": [
                {"key": "web_search_requests", "label": "Searches", "unit": "request", "per": 1000},
                {"key": "original_usage.image_count", "label": "Images", "unit": "image", "per": 1},
            ],
            "rows": [
                {
                    "ref": "B3",
                    "model": "acme-x",
                    "provider": "acme",
                    "rates": {"image_count": {"price": "0.04", "per": 1}},
                }
            ],
        },
    )

    code, out = run("preview", sheet)

    assert code == 0, out
    body = _put_body(opik.sent(method="PUT", path=f"{PRICES}?dry_run=true")[0])
    fields = body["fields"]
    assert isinstance(fields, list)
    assert [(item["field_key"], item["label"]) for item in fields] == [
        ("web_search_requests", "Web searches"),
        ("image_count", "Images"),
    ]
    warnings = out.split("Warnings")[1]
    assert (
        '[field web_search_requests] web_search_requests is already a field, labelled "Web '
        'searches". The label "Searches" is ignored: change it in the Cost center.'
    ) in warnings
    assert "[field image_count] original_usage.image_count is saved as image_count" in warnings
