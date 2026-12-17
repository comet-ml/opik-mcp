"""``dashboard`` through read and list: either kind by id, URI or link; the
structure only; the workspace listing or one project's."""

from __future__ import annotations

import json
import pathlib
from dataclasses import dataclass, field
from typing import cast

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from opik_mcp.client.errors import OpikNotFoundError
from opik_mcp.client.protocols import DashboardKind, OpikListClient, OpikReadClient
from opik_mcp.config import Settings
from opik_mcp.read_list.list_tool import run_list
from opik_mcp.read_list.read_tool import run_read
from tests.factories import make_settings

WORKSPACE_ID = "0193a400-0000-7000-8000-00000000d001"
PROJECT_DASHBOARD_ID = "0193a400-0000-7000-8000-00000000d002"
PROJECT_ID = "0193a400-0000-7000-8000-00000000b001"
UI = "https://opik.test"

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def _settings() -> Settings:
    return make_settings(opik_api_key="k", comet_workspace="demo-ws", opik_url=f"{UI}/api/")


def _config(version: int = 4) -> dict[str, object]:
    data = json.loads((FIXTURES / "dashboard_config.json").read_text())
    data["version"] = version
    return cast("dict[str, object]", data)


def _dashboard(dashboard_id: str, *, project_id: str | None = None) -> dict[str, object]:
    record: dict[str, object] = {
        "id": dashboard_id,
        "name": "Support quality",
        "description": "Weekly view",
        "project_id": project_id,
        "config": _config(),
        "created_at": "2026-12-01T00:00:00Z",
        "last_updated_at": "2026-12-02T00:00:00Z",
    }
    return record


@dataclass
class FakeDashboards:
    stored: dict[DashboardKind, dict[str, dict[str, object]]] = field(
        default_factory=lambda: {
            "workspace": {WORKSPACE_ID: _dashboard(WORKSPACE_ID)},
            "project": {
                PROJECT_DASHBOARD_ID: _dashboard(PROJECT_DASHBOARD_ID, project_id=PROJECT_ID)
            },
        }
    )
    gets: list[tuple[str, DashboardKind]] = field(default_factory=list)
    list_calls: list[dict[str, object]] = field(default_factory=list)
    project_reads: int = 0
    other_projects: int = 0

    async def get_dashboard(self, dashboard_id: str, *, kind: DashboardKind) -> dict[str, object]:
        self.gets.append((dashboard_id, kind))
        if dashboard_id not in self.stored[kind]:
            raise OpikNotFoundError(f"dashboard {dashboard_id!r} not found (404).")
        return self.stored[kind][dashboard_id]

    async def list_dashboards(self, **kwargs: object) -> dict[str, object]:
        """As the backend answers: newest id first, one page of ``size`` rows, the total of
        every match."""
        self.list_calls.append(kwargs)
        rows = list(self.stored[cast(DashboardKind, kwargs["kind"])].values())
        name = kwargs.get("name")
        if isinstance(name, str):
            rows = [row for row in rows if name.lower() in str(row["name"]).lower()]
        project_id = kwargs.get("project_id")
        if project_id is not None:
            rows = [row for row in rows if row.get("project_id") in (project_id, None)]
        rows.sort(key=lambda row: str(row["id"]), reverse=True)
        page = kwargs.get("page", 1)
        size = kwargs.get("size", 10)
        assert isinstance(page, int)
        assert isinstance(size, int)
        shown = rows[(page - 1) * size : page * size]
        return {"content": shown, "total": len(rows), "page": page}

    async def get_project(self, project_id: str) -> dict[str, object]:
        self.project_reads += 1
        return {"id": project_id, "name": "support-bot"}

    async def list_projects(self, **_: object) -> dict[str, object]:
        rows = [{"id": PROJECT_ID, "name": "support-bot"}]
        rows += [
            {"id": f"0193a400-0000-7000-8000-0000000000b{n + 2}", "name": f"other-{n}"}
            for n in range(self.other_projects)
        ]
        return {"content": rows, "total": len(rows)}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _read(
    dashboard_id: str,
    fake: FakeDashboards | None = None,
    *,
    fields: list[str] | None = None,
    project_id: str | None = None,
    project_name: str | None = None,
) -> str:
    return await run_read(
        "dashboard",
        dashboard_id,
        fields=fields,
        project_id=project_id,
        project_name=project_name,
        settings=_settings(),
        client=cast("OpikReadClient", fake or FakeDashboards()),
    )


def _body(out: str) -> dict[str, object]:
    lines = out.split("\n")
    return cast("dict[str, object]", json.loads(lines[-1]))


@pytest.mark.anyio
async def test_a_workspace_dashboard_reads_as_sections_of_placed_widgets_with_their_link() -> None:
    fake = FakeDashboards()
    body = _body(await _read(WORKSPACE_ID, fake))

    assert fake.gets == [(WORKSPACE_ID, "workspace")]
    assert body["kind"] == "workspace"
    assert body["url"] == f"{UI}/demo-ws/dashboards/{WORKSPACE_ID}"
    sections = cast("list[dict[str, object]]", body["sections"])
    assert [(s["id"], s["title"]) for s in sections] == [("s-1", "Overview"), ("s-2", "Empty")]
    first = cast("list[dict[str, object]]", sections[0]["widgets"])[0]
    assert first == {
        "id": "w-1",
        "type": "project_metrics",
        "title": "Daily cost",
        "config": {"metricType": "COST", "chartType": "line"},
        "layout": {"x": 0, "y": 0, "w": 3, "h": 4},
    }
    assert "configNote" not in body


@pytest.mark.anyio
async def test_a_project_dashboard_is_found_on_the_second_path_and_links_under_its_project() -> (
    None
):
    fake = FakeDashboards()
    body = _body(await _read(PROJECT_DASHBOARD_ID, fake))

    assert fake.gets == [
        (PROJECT_DASHBOARD_ID, "workspace"),
        (PROJECT_DASHBOARD_ID, "project"),
    ]
    assert body["kind"] == "project"
    assert body["project_name"] == "support-bot"
    assert body["url"] == (f"{UI}/demo-ws/projects/{PROJECT_ID}/dashboards/{PROJECT_DASHBOARD_ID}")


@pytest.mark.anyio
async def test_a_project_dashboard_with_no_project_says_why_it_has_no_link() -> None:
    fake = FakeDashboards()
    fake.stored["project"][PROJECT_DASHBOARD_ID]["project_id"] = None
    body = _body(await _read(PROJECT_DASHBOARD_ID, fake))

    assert "url" not in body
    assert "every project" in cast(str, body["url_absent"])
    assert fake.project_reads == 0


@pytest.mark.parametrize(
    "address",
    [
        f"opik://dashboards/{PROJECT_DASHBOARD_ID}",
        f"{UI}/demo-ws/dashboards/{PROJECT_DASHBOARD_ID}",
        f"{UI}/demo-ws/projects/{PROJECT_ID}/dashboards/{PROJECT_DASHBOARD_ID}?range=7d",
    ],
)
@pytest.mark.anyio
async def test_a_uri_or_a_pasted_link_of_either_kind_reads_the_dashboard(address: str) -> None:
    body = _body(await _read(address))

    assert body["id"] == PROJECT_DASHBOARD_ID


@pytest.mark.anyio
async def test_an_id_on_neither_path_is_one_refusal_naming_the_list_call() -> None:
    missing = "0193a400-0000-7000-8000-00000000dfff"
    with pytest.raises(ToolError) as refusal:
        await _read(missing)

    assert f"Not found: dashboard with id '{missing}'" in str(refusal.value)
    assert "list('dashboard'" in str(refusal.value)


@pytest.mark.anyio
async def test_a_name_reads_the_one_workspace_dashboard_it_matches() -> None:
    fake = FakeDashboards()
    _only_in_the_project(fake)
    body = _body(await _read("Support quality", fake))

    assert body["id"] == WORKSPACE_ID
    assert fake.list_calls[0]["kind"] == "workspace"


@pytest.mark.anyio
async def test_a_name_with_a_project_reads_that_projects_dashboard() -> None:
    fake = FakeDashboards()
    body = _body(await _read("Support quality", fake, project_name="support-bot"))

    assert body["id"] == PROJECT_DASHBOARD_ID
    assert fake.list_calls[0]["kind"] == "project"
    assert fake.list_calls[0]["project_id"] == PROJECT_ID


@pytest.mark.anyio
async def test_a_name_several_dashboards_share_returns_them_as_candidates() -> None:
    fake = FakeDashboards()
    fake.stored["workspace"]["0193a400-0000-7000-8000-00000000d003"] = _dashboard(
        "0193a400-0000-7000-8000-00000000d003"
    )
    with pytest.raises(ToolError) as refusal:
        await _read("Support quality", fake)

    assert "Multiple dashboards match" in str(refusal.value)
    assert fake.gets == []


@pytest.mark.anyio
async def test_a_name_neither_the_workspace_nor_any_project_has_says_both_were_searched() -> None:
    fake = FakeDashboards()
    with pytest.raises(ToolError) as refusal:
        await _read("Nothing like it", fake)

    message = str(refusal.value)
    assert "workspace" in message
    assert "project" in message
    assert fake.gets == []
    assert [call["kind"] for call in fake.list_calls] == ["workspace", "project"]


@pytest.mark.anyio
async def test_a_project_miss_echoes_the_project_argument_the_caller_used() -> None:
    fake = FakeDashboards()
    with pytest.raises(ToolError) as refusal:
        await _read("Nothing like it", fake, project_id=PROJECT_ID)

    assert f"project_id='{PROJECT_ID}'" in str(refusal.value)
    assert "project_name" not in str(refusal.value)


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({"sections": []}, "older format"),
        ({"version": 3.0, "sections": []}, "older format"),
        ({"version": 5, "sections": []}, "not a format this server knows"),
        ({"version": True, "sections": []}, "not a format this server knows"),
        (None, "not an object"),
        ("not an object", "not an object"),
    ],
)
@pytest.mark.anyio
async def test_a_config_note_says_what_the_ui_does_with_that_config(
    config: object, expected: str
) -> None:
    fake = FakeDashboards()
    fake.stored["workspace"][WORKSPACE_ID]["config"] = config
    body = _body(await _read(WORKSPACE_ID, fake))

    assert expected in str(body["configNote"])


@pytest.mark.anyio
async def test_an_older_config_comes_back_as_stored_with_a_note() -> None:
    fake = FakeDashboards()
    fake.stored["workspace"][WORKSPACE_ID]["config"] = _config(version=3)
    body = _body(await _read(WORKSPACE_ID, fake))

    assert body["config_version"] == 3
    assert "Opik upgrades it" in cast(str, body["configNote"])
    assert len(cast("list[object]", body["sections"])) == 2


@pytest.mark.anyio
async def test_a_view_widget_shows_its_stored_config_and_costs_no_extra_call() -> None:
    fake = FakeDashboards()
    body = _body(await _read(WORKSPACE_ID, fake))

    sections = cast("list[dict[str, object]]", body["sections"])
    view = cast("list[dict[str, object]]", sections[0]["widgets"])[1]
    assert view["config"] == {"view_id": "v-1", "version": 3}
    assert fake.gets == [(WORKSPACE_ID, "workspace")]


@pytest.mark.anyio
async def test_fields_narrow_the_read_to_the_paths_named() -> None:
    out = await _read(WORKSPACE_ID, fields=["name", "sections"])

    body = _body(out)
    assert set(body) == {"id", "name", "sections"}
    assert "projected" in out.split("\n", 1)[0]


async def _list(
    fake: FakeDashboards,
    *,
    name: str | None = None,
    project_id: str | None = None,
    project_name: str | None = None,
) -> str:
    return await run_list(
        "dashboard",
        name=name,
        project_id=project_id,
        project_name=project_name,
        settings=_settings(),
        client=cast("OpikListClient", fake),
    )


@pytest.mark.anyio
async def test_a_list_without_a_project_is_the_workspace_dashboards_with_counts() -> None:
    fake = FakeDashboards()
    out = await _list(fake)

    assert fake.list_calls == [
        {"kind": "workspace", "page": 1, "size": 25, "name": None, "project_id": None}
    ]
    assert WORKSPACE_ID in out
    assert PROJECT_DASHBOARD_ID not in out
    header = next(line for line in out.splitlines() if line.startswith("id"))
    assert [c.strip() for c in header.split("|")][-4:] == [
        "project_id",
        "section_count",
        "widget_count",
        "last_updated_at",
    ]
    row = next(line for line in out.splitlines() if line.startswith(WORKSPACE_ID))
    assert "| 2 | 2 |" in row
    assert f"{UI}/demo-ws/dashboards/{{id}}" in out


@pytest.mark.parametrize(
    ("project_id", "project_name"), [(PROJECT_ID, None), (None, "support-bot")]
)
@pytest.mark.anyio
async def test_a_project_lists_that_projects_dashboards(
    project_id: str | None, project_name: str | None
) -> None:
    fake = FakeDashboards()
    out = await _list(fake, project_id=project_id, project_name=project_name)

    assert fake.list_calls[-1]["kind"] == "project"
    assert fake.list_calls[-1]["project_id"] == PROJECT_ID
    assert PROJECT_DASHBOARD_ID in out
    assert WORKSPACE_ID not in out
    assert f"{UI}/demo-ws/projects/{PROJECT_ID}/dashboards/{{id}}" in out


@pytest.mark.anyio
async def test_a_name_filter_reaches_the_backend() -> None:
    fake = FakeDashboards()
    await _list(fake, name="support")

    assert fake.list_calls[0]["name"] == "support"


@pytest.mark.anyio
async def test_a_workspace_dashboard_that_names_a_project_still_links_at_the_workspace() -> None:
    fake = FakeDashboards()
    fake.stored["workspace"][WORKSPACE_ID]["project_id"] = PROJECT_ID
    out = await _list(fake)

    assert f"{UI}/demo-ws/dashboards/{{id}}" in out
    assert "/projects/" not in out


def _only_in_the_project(fake: FakeDashboards) -> None:
    fake.stored["project"][PROJECT_DASHBOARD_ID]["name"] = "Latency watch"


@pytest.mark.parametrize("other_projects", [0, 2], ids=["one project", "three projects"])
@pytest.mark.anyio
async def test_a_name_no_workspace_dashboard_has_is_looked_up_across_every_project(
    other_projects: int,
) -> None:
    fake = FakeDashboards(other_projects=other_projects)
    _only_in_the_project(fake)
    body = _body(await _read("Latency watch", fake))

    assert body["id"] == PROJECT_DASHBOARD_ID
    assert body["project_name"] == "support-bot"
    assert [call["kind"] for call in fake.list_calls] == ["workspace", "project"]
    assert fake.list_calls[1].get("project_id") is None


@pytest.mark.anyio
async def test_a_name_several_projects_share_returns_candidates_naming_their_project() -> None:
    fake = FakeDashboards(other_projects=1)
    _only_in_the_project(fake)
    other_project = "0193a400-0000-7000-8000-0000000000b2"
    twin = "0193a400-0000-7000-8000-00000000d004"
    fake.stored["project"][twin] = {
        **_dashboard(twin, project_id=other_project),
        "name": "Latency watch",
    }
    with pytest.raises(ToolError) as refusal:
        await _read("Latency watch", fake)

    assert f"project {PROJECT_ID}" in str(refusal.value)
    assert f"project {other_project}" in str(refusal.value)


_PROJECT_HINT = "project dashboards: list('dashboard', project_name=…)"


@pytest.mark.anyio
async def test_a_workspace_list_ends_by_saying_how_to_list_a_projects_dashboards() -> None:
    out = await _list(FakeDashboards())

    assert _PROJECT_HINT in out.rstrip().splitlines()[-1]


@pytest.mark.anyio
async def test_an_empty_workspace_page_still_says_where_project_dashboards_are() -> None:
    fake = FakeDashboards()
    fake.stored["workspace"].clear()
    out = await _list(fake)

    assert _PROJECT_HINT in out
    assert "workspace" in out.rstrip().splitlines()[-1]


@pytest.mark.anyio
async def test_an_exact_name_is_read_although_longer_names_contain_it() -> None:
    fake = FakeDashboards()
    _only_in_the_project(fake)
    longer = "0193a400-0000-7000-8000-00000000d005"
    fake.stored["workspace"][longer] = {**_dashboard(longer), "name": "Support quality v2"}
    body = _body(await _read("support QUALITY", fake))

    assert body["id"] == WORKSPACE_ID


@pytest.mark.anyio
async def test_a_project_list_has_no_hint_about_project_dashboards() -> None:
    out = await _list(FakeDashboards(), project_id=PROJECT_ID)

    assert _PROJECT_HINT not in out


@pytest.mark.parametrize("project_named", [True, False], ids=["project named", "across projects"])
@pytest.mark.anyio
async def test_a_name_several_project_dashboards_share_returns_them_as_candidates(
    project_named: bool,
) -> None:
    fake = FakeDashboards()
    _only_in_the_project(fake)
    twin = "0193a400-0000-7000-8000-00000000d004"
    fake.stored["project"][twin] = {
        **_dashboard(twin, project_id=PROJECT_ID),
        "name": "Latency watch",
    }
    with pytest.raises(ToolError) as refusal:
        await _read("Latency watch", fake, project_id=PROJECT_ID if project_named else None)

    assert PROJECT_DASHBOARD_ID in str(refusal.value)
    assert twin in str(refusal.value)
    assert "Weekly view" not in str(refusal.value)
    assert fake.gets == []


class _PagedDashboards(FakeDashboards):
    async def list_dashboards(self, **kwargs: object) -> dict[str, object]:
        self.list_calls.append(kwargs)
        rows = list(self.stored["workspace"].values())
        page, size = cast(int, kwargs["page"]), cast(int, kwargs["size"])
        return {"content": rows[(page - 1) * size : page * size], "total": len(rows), "page": page}


@pytest.mark.anyio
async def test_a_later_page_asks_the_backend_for_it_and_says_where_it_is() -> None:
    fake = _PagedDashboards()
    for n in range(29):
        dashboard_id = f"0193a400-0000-7000-8000-0000000{n:05d}"
        fake.stored["workspace"][dashboard_id] = _dashboard(dashboard_id)
    out = await run_list(
        "dashboard",
        page=2,
        size=10,
        settings=_settings(),
        client=cast("OpikListClient", fake),
    )

    assert [(c["page"], c["size"]) for c in fake.list_calls] == [(2, 10)]
    assert out.splitlines()[0].startswith("[list: dashboard | ")
    assert "page 2, showing 10 of 30" in out
    assert sum(line.startswith("0193a4") for line in out.splitlines()) == 10


@pytest.mark.parametrize(
    "project_name", ["support-bot", None], ids=["project named", "across projects"]
)
@pytest.mark.anyio
async def test_a_name_match_is_read_from_its_search_row(project_name: str | None) -> None:
    fake = FakeDashboards()
    _only_in_the_project(fake)
    body = _body(await _read("Latency watch", fake, project_name=project_name))

    assert body["id"] == PROJECT_DASHBOARD_ID
    assert body["kind"] == "project"
    assert body["project_name"] == "support-bot"
    assert fake.gets == []
    assert fake.project_reads == 1


@pytest.mark.anyio
async def test_a_workspace_name_match_is_read_without_a_get() -> None:
    fake = FakeDashboards()
    _only_in_the_project(fake)
    body = _body(await _read("Support quality", fake))

    assert body["id"] == WORKSPACE_ID
    assert body["kind"] == "workspace"
    assert fake.gets == []


@pytest.mark.anyio
async def test_a_list_narrows_to_the_count_columns_by_their_own_names() -> None:
    out = await run_list(
        "dashboard",
        fields=["name", "section_count", "widget_count"],
        settings=_settings(),
        client=cast("OpikListClient", FakeDashboards()),
    )

    header = next(line for line in out.splitlines() if line.startswith("id"))
    assert [c.strip() for c in header.split("|")] == ["id", "name", "section_count", "widget_count"]


@pytest.mark.parametrize(
    ("dashboard_id", "project_scope"),
    [
        (WORKSPACE_ID, {}),
        (PROJECT_DASHBOARD_ID, {"project_name": "support-bot"}),
        (PROJECT_DASHBOARD_ID, {"project_name": "SUPPORT-BOT"}),
        (PROJECT_DASHBOARD_ID, {"project_id": PROJECT_ID}),
        (PROJECT_DASHBOARD_ID, {}),
        ("0193a400-0000-7000-8000-00000000d009", {"project_name": "support-bot"}),
    ],
    ids=[
        "workspace",
        "project by name",
        "project name in other casing",
        "project by id",
        "across projects",
        "a project dashboard with no project",
    ],
)
@pytest.mark.anyio
async def test_a_name_read_answers_as_the_id_read_does(
    dashboard_id: str, project_scope: dict[str, str]
) -> None:
    fake = FakeDashboards()
    unowned = "0193a400-0000-7000-8000-00000000d009"
    fake.stored["project"][unowned] = {**_dashboard(unowned), "name": "Orphan board"}
    kind = "workspace" if dashboard_id == WORKSPACE_ID else "project"
    name = str(fake.stored[cast(DashboardKind, kind)][dashboard_id]["name"])
    if dashboard_id == WORKSPACE_ID:
        _only_in_the_project(fake)
    if dashboard_id == PROJECT_DASHBOARD_ID:
        _only_in_the_project(fake)
        name = "Latency watch"

    by_name = _body(
        await _read(
            name,
            fake,
            project_id=project_scope.get("project_id"),
            project_name=project_scope.get("project_name"),
        )
    )
    by_id = _body(await _read(dashboard_id, fake))

    assert by_name == by_id


def _named(fake: FakeDashboards, kind: DashboardKind, names: list[str], **row: object) -> list[str]:
    """Stores one dashboard per name, the first oldest, and returns their ids."""
    ids = []
    for index, name in enumerate(names):
        dashboard_id = f"0193a400-0000-7000-8000-0000000{index + 1:05d}"
        fake.stored[kind][dashboard_id] = {**_dashboard(dashboard_id), "name": name, **row}
        ids.append(dashboard_id)
    return ids


@pytest.mark.anyio
async def test_an_exact_name_is_read_however_many_newer_names_contain_it() -> None:
    fake = FakeDashboards()
    fake.stored["workspace"].clear()
    [costs, *_] = _named(fake, "workspace", ["Costs", *(f"Costs v{n}" for n in range(2, 11))])

    body = _body(await _read("Costs", fake))

    assert body["id"] == costs


@pytest.mark.anyio
async def test_a_candidate_list_cut_short_says_how_many_match() -> None:
    fake = FakeDashboards()
    fake.stored["workspace"].clear()
    _named(fake, "workspace", [f"Costs v{n}" for n in range(1, 131)])

    with pytest.raises(ToolError) as refusal:
        await _read("Costs", fake)

    assert "130 match" in str(refusal.value)


@pytest.mark.anyio
async def test_an_exact_project_name_wins_over_a_longer_workspace_name() -> None:
    fake = FakeDashboards()
    fake.stored["workspace"][WORKSPACE_ID]["name"] = "Costs v2"
    fake.stored["project"][PROJECT_DASHBOARD_ID]["name"] = "Costs"

    body = _body(await _read("Costs", fake))

    assert body["id"] == PROJECT_DASHBOARD_ID


@pytest.mark.anyio
async def test_one_name_in_the_workspace_and_a_project_comes_back_as_both_candidates() -> None:
    fake = FakeDashboards()

    with pytest.raises(ToolError) as refusal:
        await _read("Support quality", fake)

    message = str(refusal.value)
    assert WORKSPACE_ID in message
    assert PROJECT_DASHBOARD_ID in message
    assert "workspace" in message
    assert PROJECT_ID in message


@pytest.mark.anyio
async def test_a_project_dashboard_with_no_project_is_said_to_have_none() -> None:
    fake = FakeDashboards(other_projects=1)
    fake.stored["workspace"].clear()
    fake.stored["project"][PROJECT_DASHBOARD_ID]["project_id"] = None
    _named(fake, "project", ["Support quality"], project_id=PROJECT_ID)

    with pytest.raises(ToolError) as refusal:
        await _read("Support quality", fake)

    assert "None" not in str(refusal.value)
    assert "no project" in str(refusal.value)


@pytest.mark.anyio
async def test_only_the_names_that_match_exactly_are_candidates_when_several_do() -> None:
    fake = FakeDashboards()
    fake.stored["workspace"].clear()
    exact_one, exact_two, longer = _named(fake, "workspace", ["Costs", "costs", "Costs v2"])

    with pytest.raises(ToolError) as refusal:
        await _read("Costs", fake)

    assert exact_one in str(refusal.value)
    assert exact_two in str(refusal.value)
    assert longer not in str(refusal.value)
