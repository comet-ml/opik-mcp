"""read('evaluation_starter_build'): a build a caller reads again until it is done."""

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
from tests.hermetic.stub_records import STARTER_BUILD_ID, TRACE_ID

pytestmark = [pytest.mark.hermetic, pytest.mark.anyio]

CALLS: list[Call] = [("read", {"id": STARTER_BUILD_ID})]
BUILD_ROUTE = f"/v1/private/evaluation-starters/builds/{STARTER_BUILD_ID}"


async def test_each_answer_is_a_sized_header_over_its_envelope(http: Http) -> None:
    await assert_sized_envelopes(http, "evaluation_starter_build", CALLS)


async def test_a_failing_backend_is_refused_without_its_body_or_path(http: Http) -> None:
    await assert_refusals_hide_the_backend(http, "evaluation_starter_build", CALLS)


async def test_a_build_read_again_shows_the_status_it_reached_meanwhile(
    backend: StubBackend,
) -> None:
    """A repeat of any other read is answered from the session for a minute."""
    backend.starter_build_status = "building"
    async with stdio_session(backend) as session:
        waiting = payload(
            await call(session, "read", entity_type="evaluation_starter_build", id=STARTER_BUILD_ID)
        )
        backend.starter_build_status = "ready"
        done = payload(
            await call(session, "read", entity_type="evaluation_starter_build", id=STARTER_BUILD_ID)
        )
        await call(session, "read", entity_type="trace", id=TRACE_ID)
        trace_again = await call(session, "read", entity_type="trace", id=TRACE_ID)

    assert (waiting["status"], done["status"]) == ("building", "ready")
    assert "proposal" not in waiting
    assert done["proposal"]
    assert len(backend.sent(BUILD_ROUTE)) == 2
    assert trace_again.startswith("[repeat:"), "an ordinary repeat still comes from the session"


async def test_a_ready_build_is_typed_as_a_test_suite_and_says_what_to_call_next(
    backend: StubBackend,
) -> None:
    async with stdio_session(backend) as session:
        build = payload(
            await call(session, "read", entity_type="evaluation_starter_build", id=STARTER_BUILD_ID)
        )

    assert build["dataset_type"] == "test_suite"
    assert "write('evaluation_starter.create'" in str(build["next"])
