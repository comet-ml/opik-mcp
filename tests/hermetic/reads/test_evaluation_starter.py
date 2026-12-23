"""read('starter'): the guide a caller picks a starter's traces with."""

from __future__ import annotations

import pytest

from tests.hermetic.reads.answers import (
    Call,
    Http,
    assert_refusals_hide_the_backend,
    assert_sized_envelopes,
    call,
    payload,
)
from tests.hermetic.servers import stdio_session
from tests.hermetic.stub_backend import StubBackend
from tests.hermetic.stub_records import PROJECT_ID, PROJECT_NAME

pytestmark = [pytest.mark.hermetic, pytest.mark.anyio]

CALLS: list[Call] = [("read", {"id": "follows_prompt", "project_id": PROJECT_ID})]


async def test_each_answer_is_a_sized_header_over_its_envelope(http: Http) -> None:
    await assert_sized_envelopes(http, "starter", CALLS)


async def test_a_failing_backend_is_refused_without_its_body_or_path(http: Http) -> None:
    await assert_refusals_hide_the_backend(http, "starter", CALLS)


async def test_a_project_name_is_resolved_to_the_id_the_guide_takes(backend: StubBackend) -> None:
    async with stdio_session(backend) as session:
        guide = payload(
            await call(
                session,
                "read",
                entity_type="starter",
                id="follows_prompt",
                project_name=PROJECT_NAME,
            )
        )

    assert guide["type"] == "test_suite"
    assert backend.one("/v1/private/evaluation-starters/guide").query == {
        "project_id": [PROJECT_ID],
        "starter_id": ["follows_prompt"],
    }
