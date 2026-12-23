"""read('dataset') and list('dataset'): a dataset, linked to its page."""

from __future__ import annotations

import pytest

from tests.hermetic.reads.answers import (
    Call,
    Http,
    assert_refusals_hide_the_backend,
    assert_sized_envelopes,
    payload,
    retired_addresses,
    text,
)
from tests.hermetic.servers import stdio_session
from tests.hermetic.stub_backend import StubBackend
from tests.hermetic.stub_records import PROJECT_ID, SUITE_ID
from tests.read_list.test_link_shape import live_project_url

pytestmark = [pytest.mark.hermetic, pytest.mark.anyio]

CALLS: list[Call] = [("read", {"id": SUITE_ID}), ("list", {})]


async def test_each_answer_is_a_sized_header_over_its_envelope(http: Http) -> None:
    await assert_sized_envelopes(http, "dataset", CALLS)


async def test_a_failing_backend_is_refused_without_its_body_or_path(http: Http) -> None:
    await assert_refusals_hide_the_backend(http, "dataset", CALLS)


async def test_no_answer_contains_a_retired_address(http: Http) -> None:
    async with http.session() as session:
        answers = [await text(session, "read", {"entity_type": "dataset", "id": SUITE_ID})]
    offenders = retired_addresses(answers)
    assert not offenders, "answers carried addresses the UI does not serve:\n  " + "\n  ".join(
        offenders
    )


async def test_a_project_scoped_record_links_to_its_page(backend: StubBackend) -> None:
    """A dataset may exist without a project. The stub's carries one, so it
    must link; if this fails because the stub's record has no project_id, the
    stub is what is wrong. The workspace-level record is unit-tested."""
    async with stdio_session(backend) as session:
        answer = await text(session, "read", {"entity_type": "dataset", "id": SUITE_ID})
    url = payload(answer).get("url")
    assert isinstance(url, str), "read('dataset') returned no url"
    assert f"/projects/{PROJECT_ID}/datasets/{SUITE_ID}" in url, url
    assert live_project_url(url), url


async def test_a_test_suite_read_shows_the_assertions_its_newest_version_stores(
    backend: StubBackend,
) -> None:
    async with stdio_session(backend) as session:
        answer = await text(session, "read", {"entity_type": "dataset", "id": SUITE_ID})

    assert payload(answer)["assertions"] == [
        "Does not promise a delivery date.",
        "Answers in the customer's language.",
    ]
    assert backend.one(f"/v1/private/datasets/{SUITE_ID}/versions").query == {
        "page": ["1"],
        "size": ["1"],
    }


async def test_assertions_that_fail_to_load_leave_the_suite_readable(backend: StubBackend) -> None:
    backend.failing.add("/versions")
    async with stdio_session(backend) as session:
        answer = await text(session, "read", {"entity_type": "dataset", "id": SUITE_ID})
    suite = payload(answer)

    assert suite["id"] == SUITE_ID
    failed = suite["assertions"]
    assert isinstance(failed, dict), "a list here would read as a suite that checks nothing"
    assert "stub failure" not in answer
