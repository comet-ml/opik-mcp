"""The Slack alert for a failed live run, and the test summary it is built from.

Most people only ever see the alert, not the run, so it has to answer what
they ask when it arrives: what failed and where, which tests and why, the
likely cause, and what to do next, with a link for each step. The message is
built by a pure function (``build_message``) that ``tests/repo/test_live_alert.py``
checks case by case; ``main`` only reads the environment and posts.

Standard library only: the notify job runs it with the runner's ``python3``
and installs nothing.

Commands:

- ``report <junit.xml>``: one line of JSON summing up a test run, for a job
  output. Prints ``null`` when the file is missing: the job never reached the
  tests.
- ``notify``: build the message from the environment and post it to
  ``SLACK_WEBHOOK_URL``. Without a webhook it prints a notice and succeeds,
  so a fork or a fresh repo never goes red over Slack.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path

#: The Live workflow's page, where a run can be started by hand.
WORKFLOW = "live.yaml"
#: How many failing tests the message names before it points at the run.
MAX_NAMED = 10
#: Slack refuses a section text above 3,000 characters.
_SECTION_LIMIT = 2_900

_LABELS = {"live-local": "Open source Opik", "live-prod": "Opik cloud"}
_SHORT = {"live-local": "open source", "live-prod": "cloud"}
_IN_SENTENCE = {"live-local": "open source Opik", "live-prod": "Opik cloud"}
_TRIGGERS = {
    "schedule": "Nightly run",
    "workflow_dispatch": "Manual run",
    "push": "Push",
    "pull_request": "Pull request",
}


# --- the test summary -----------------------------------------------------------


#: What a failure's whole text shows about its cause, checked in this order.
#: Anything else is an assertion: opik-mcp, or Opik, answered something wrong.
_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rate_limit", re.compile(r"\bstatus 429\b|\(429\)|Too Many Requests")),
    (
        "network",
        re.compile(
            r"did not reach|timed out|Timeout|ConnectError|Connection (?:reset|refused)"
            r"|RemoteProtocolError|Temporary failure in name resolution"
        ),
    ),
    ("server_error", re.compile(r"\bstatus 5\d\d\b|\(5\d\d\)")),
)


def _kind(text: str) -> str:
    return next((kind for kind, pattern in _KINDS if pattern.search(text)), "assertion")


@dataclass(frozen=True)
class Failure:
    module: str
    test: str
    message: str
    #: ``rate_limit``, ``network``, ``server_error`` or ``assertion``.
    kind: str = "assertion"


@dataclass(frozen=True)
class Report:
    passed: int
    failed: int
    skipped: int
    failures: tuple[Failure, ...]

    def to_json(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> Report | None:
        data: object = json.loads(raw) if raw.strip() else None
        if not isinstance(data, dict):
            return None
        failures = data.get("failures")
        return cls(
            passed=int(data.get("passed", 0)),
            failed=int(data.get("failed", 0)),
            skipped=int(data.get("skipped", 0)),
            failures=tuple(
                Failure(
                    str(f.get("module", "")),
                    str(f.get("test", "")),
                    str(f.get("message", "")),
                    str(f.get("kind", "assertion")),
                )
                for f in (failures if isinstance(failures, list) else [])
                if isinstance(f, dict)
            ),
        )


def _plain(message: str) -> str:
    """An assertion message without the exception class pytest puts in front."""
    return re.sub(r"^(AssertionError|Failed): ", "", message)


def _error_lines(traceback: str) -> list[str]:
    return [line for line in traceback.splitlines() if line.startswith("E ")]


def read_report(path: Path) -> Report | None:
    """What a pytest junit file says, or None when the job never wrote one."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    failures: list[Failure] = []
    total = skipped = known = 0
    for case in root.iter("testcase"):
        total += 1
        problem = case.find("failure")
        if problem is None:
            problem = case.find("error")
        if problem is not None:
            whole = (problem.get("message") or "").strip()
            first = whole.splitlines()
            failures.append(
                Failure(
                    module=case.get("classname") or "",
                    test=case.get("name") or "",
                    message=_plain(first[0] if first else "")[:200],
                    # From the whole message and the traceback's error lines: the
                    # status sits past the 200 characters kept above when the call
                    # it names is long. Not the traceback's source lines, which can
                    # quote any error text the code around them handles.
                    kind=_kind("\n".join([whole, *_error_lines(problem.text or "")])),
                )
            )
        elif (skip := case.find("skipped")) is not None and skip.get("type") != "pytest.xfail":
            # An expected failure (strict xfail) is a known state, not a skip.
            skipped += 1
        elif skip is not None:
            known += 1
    return Report(
        passed=total - len(failures) - skipped - known,
        failed=len(failures),
        skipped=skipped,
        failures=tuple(failures),
    )


# --- the message ------------------------------------------------------------------


@dataclass(frozen=True)
class Run:
    repo: str
    sha: str
    ref: str
    event: str
    run_url: str
    commit_title: str
    #: The commit of the last successful nightly Live run on this branch, when known.
    last_green_sha: str | None = None
    #: How many commits landed after it, when known.
    commits_since_green: int | None = None


@dataclass(frozen=True)
class Job:
    #: ``live-local`` or ``live-prod``.
    key: str
    #: The job's result as GitHub reports it: success, failure, cancelled, skipped.
    result: str
    #: The Opik version the job ran against.
    version: str
    report: Report | None
    log_url: str | None


#: What usually stops a job before its tests, by job.
_SETUP_CAUSES = {
    "live-local": "Usually the Opik backend did not start, or a dependency did not install.",
    "live-prod": "Usually the cloud key is missing or expired, or cloud did not answer.",
}

_LOCAL_RERUN = "OPIK_URL=http://localhost:8080 make live"
_CLOUD_RERUN = (
    "OPIK_URL=https://www.comet.com/opik/api OPIK_API_KEY=<key> "
    "OPIK_WORKSPACE=<workspace> make live"
)


def _esc(text: str) -> str:
    """Slack mrkdwn treats these three as markup."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _link(url: str, text: str) -> str:
    return f"<{url}|{_esc(text)}>"


def _is_broken(job: Job) -> bool:
    return job.result in ("failure", "cancelled")


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _outcome(job: Job) -> str:
    """How one job went, in a few words."""
    if job.result == "skipped":
        return "Did not run."
    if job.result == "cancelled":
        return "Timed out or was cancelled."
    if job.report is None:
        return "Failed before any test ran." if job.result == "failure" else job.result
    r = job.report
    text = f"{r.failed} failed, {r.passed} passed" if r.failed else f"All {r.passed} passed"
    return f"{text}, {r.skipped} skipped." if r.skipped else f"{text}."


def _failing(jobs: list[Job], key: str, kind: str | None = None) -> set[tuple[str, str]]:
    job = next((j for j in jobs if j.key == key), None)
    if job is None or job.report is None:
        return set()
    return {(f.module, f.test) for f in job.report.failures if kind is None or f.kind == kind}


def _compare_url(run: Run) -> str | None:
    if not run.last_green_sha or run.last_green_sha == run.sha:
        return None
    return f"https://github.com/{run.repo}/compare/{run.last_green_sha}...{run.sha}"


def _since_green(run: Run) -> str:
    """The commits since the last green run, as a link, or an empty string."""
    url = _compare_url(run)
    if url is None or not run.commits_since_green:
        return ""
    return _link(url, f"{_plural(run.commits_since_green, 'commit')} since the last green nightly")


def _kinds(jobs: list[Job], key: str | None = None) -> dict[str, int]:
    """How many failures of each kind, in one job or in all of them."""
    counts: dict[str, int] = {}
    for job in jobs:
        if job.report is None or (key is not None and job.key != key):
            continue
        for failure in job.report.failures:
            counts[failure.kind] = counts.get(failure.kind, 0) + 1
    return counts


def _is_fix_now(jobs: list[Job]) -> bool:
    """Whether a failure points at opik-mcp: an assertion, or a 429 under the open source limit.

    Open source runs with cloud's read limit on, so a 429 there is the suite's
    own reads. A 429 on cloud alone is the shared workspace's budget, spent by
    whatever else used it that minute. Network errors, timeouts, 5xx and a job
    that never reached its tests are infrastructure: rerun first.

    The local job's success is the test of "the suite fits the limit", so it
    is also what clears wrong answers on a rate-limited cloud run.
    """
    if "rate_limit" in _kinds(jobs, "live-local"):
        return True
    local = next((job for job in jobs if job.key == "live-local"), None)
    if local is not None and local.result == "success" and "rate_limit" in _kinds(jobs):
        # Wrong answers on cloud next to its 429s are most likely their side
        # effect; a rerun without the 429s says whether they stay.
        return False
    return "assertion" in _kinds(jobs)


def _verdict(jobs: list[Job]) -> str:
    """The first line: what to do, before what happened."""
    if _is_fix_now(jobs):
        return "Fix now"
    return "Infra or flaky, rerun"


_KIND_NAMES = {
    "rate_limit": "rate limited (429)",
    "network": "could not reach Opik",
    "server_error": "Opik server error (5xx)",
}


def _breakdown(jobs: list[Job]) -> str:
    """Each broken job's failures by kind, as one sentence."""
    parts: list[str] = []
    for job in jobs:
        counts = _kinds(jobs, job.key)
        if counts:
            kinds = ", ".join(
                f"{counts[k]} {_KIND_NAMES[k]}"
                if k in _KIND_NAMES
                else _plural(counts[k], "wrong answer")
                for k in (*_KIND_NAMES, "assertion")
                if k in counts
            )
            parts.append(f"{_SHORT.get(job.key, job.key).capitalize()}: {kinds}.")
    return " ".join(parts)


def _causes(run: Run, jobs: list[Job]) -> list[str]:
    """What the kinds and the pattern of failures say, on top of what the summary states."""
    causes = [
        _SETUP_CAUSES[job.key]
        for job in jobs
        if job.result == "failure" and job.report is None and job.key in _SETUP_CAUSES
    ]
    kinds, local_kinds = _kinds(jobs), _kinds(jobs, "live-local")
    if "rate_limit" in local_kinds:
        causes.append(
            "Open source runs with cloud's read limit (30 trace and 30 span lists a minute per "
            "workspace), so a test or a tool makes more reads than that."
        )
    elif "rate_limit" in kinds:
        local_job = next((job for job in jobs if job.key == "live-local"), None)
        causes.append(
            "Cloud's read limit for the workspace was spent. Open source passed under the same "
            "limit, so something else used the workspace that minute."
            if local_job is not None and local_job.result == "success"
            else "Cloud's read limit for the workspace was spent (30 trace and 30 span lists a "
            "minute)."
        )
    if "rate_limit" in kinds and "assertion" in kinds:
        causes.append(
            "Wrong answers in a rate-limited run can be its side effect: a read whose "
            "sub-request got a 429 comes back without that part. Recheck them once the 429s stop."
        )
    if "network" in kinds:
        causes.append("Opik did not answer in time or at all, which is the network or the host.")
    if "server_error" in kinds:
        causes.append("Opik answered with a server error. If it repeats, take it to the backend.")
    if "assertion" not in kinds or not _is_fix_now(jobs):
        return causes
    local = _failing(jobs, "live-local", "assertion")
    cloud = _failing(jobs, "live-prod", "assertion")
    if run.last_green_sha == run.sha:
        causes.append(
            "The last green nightly ran this same commit, so nothing in opik-mcp changed and "
            "the cause is on the Opik side, either a new release or a change on cloud."
        )
    elif local & cloud:
        causes.append("The same tests fail on both, so the cause is probably a change in opik-mcp.")
    elif local:
        causes.append(
            "Either a change in opik-mcp broke them, or a new Opik release changed the behaviour."
        )
    elif cloud:
        causes.append(
            "Cloud alone fails, which points at cloud-only behaviour or a difference between "
            "cloud and the open source release."
        )
    return causes


def _failures(jobs: list[Job]) -> list[tuple[Failure, list[str]]]:
    """Each failing test once, with the jobs it failed in."""
    seen: dict[tuple[str, str], tuple[Failure, list[str]]] = {}
    for job in jobs:
        for failure in job.report.failures if job.report else ():
            entry = seen.setdefault((failure.module, failure.test), (failure, []))
            entry[1].append(job.key)
    return list(seen.values())


def _where(keys: list[str]) -> str:
    if len(keys) > 1:
        return "Fails on both backends."
    return f"Fails only on {_SHORT.get(keys[0], keys[0])}."


def _failure_lines(failures: list[tuple[Failure, list[str]]], run: Run) -> str:
    lines: list[str] = []
    for failure, keys in failures[:MAX_NAMED]:
        path = f"{failure.module.replace('.', '/')}.py"
        url = f"https://github.com/{run.repo}/blob/{run.sha}/{path}"
        line = f"• {_link(url, failure.test)} {_where(keys)[0].lower()}{_where(keys)[1:]}"
        if failure.message:
            message = failure.message.rstrip(".")
            line += f"\n   {_esc(message[:1].upper() + message[1:])}."
        lines.append(line)
    if len(failures) > MAX_NAMED:
        lines.append(
            f"• {len(failures) - MAX_NAMED} more are listed in {_link(run.run_url, 'the run')}."
        )
    text = "\n".join(lines)
    return text if len(text) <= _SECTION_LIMIT else f"{text[:_SECTION_LIMIT]}…"


def _steps(run: Run, jobs: list[Job], failures: list[tuple[Failure, list[str]]]) -> list[str]:
    """What to do next, for this kind of failure."""
    steps: list[str] = []
    broken = [job for job in jobs if _is_broken(job)]
    stopped = next((job for job in broken if job.report is None), None)
    if stopped is not None:
        # No test ran, so the log is the only evidence: it goes first.
        where = (
            _link(stopped.log_url, "the job log")
            if stopped.log_url
            else _link(run.run_url, "the run")
        )
        verb = "stopped in" if stopped.result == "cancelled" else "failed at"
        steps.append(f"Open {where} and find the step it {verb}.")
    if not _is_fix_now(jobs):
        steps.append(
            f"Re-run the failed jobs from {_link(run.run_url, 'the run')}. If they fail again "
            "the same way, it is not a flake."
        )
    since = _since_green(run)
    if since:
        steps.append(f"Look through the {since}.")
    local, cloud = _failing(jobs, "live-local"), _failing(jobs, "live-prod")
    if failures:
        names = " or ".join(dict.fromkeys(f.test for f, _ in failures[:MAX_NAMED]))
        if cloud and not local:
            lead = "Run the failing tests against Opik cloud, with the workspace's key:"
            command = _CLOUD_RERUN
        else:
            design_doc = f"https://github.com/{run.repo}/blob/main/docs/live-e2e/design-doc.md"
            lead = (
                "Run the failing tests against a local Opik. The "
                f"{_link(design_doc, 'design doc')} shows how to start one."
            )
            command = _LOCAL_RERUN
        steps.append(f"{lead}\n```{command} PYTEST_ARGS=\"-k '{names}'\"```")
    if any(job.key == "live-local" and job.result == "failure" for job in broken):
        artifacts = _link(f"{run.run_url}#artifacts", "the run")
        steps.append(f"The Opik backend logs are attached to {artifacts}.")
    if local and not cloud:
        dispatch = f"https://github.com/{run.repo}/actions/workflows/{WORKFLOW}"
        steps.append(
            f"{_link(dispatch, 'Run Live by hand')} with `opik_version` set to the release "
            "before this one. If it passes there, the new Opik release changed the behaviour."
        )
    return steps


def _summary(jobs: list[Job]) -> str:
    """How each job went, as one sentence."""
    parts: list[str] = []
    for job in jobs:
        where = f"{_IN_SENTENCE.get(job.key, job.key)} {job.version}".strip()
        if job.result == "cancelled":
            parts.append(f"the {where} job timed out")
        elif job.report is None:
            if job.result == "failure":
                parts.append(f"the {where} job failed before any test ran")
        elif job.report.failed:
            ran = job.report.failed + job.report.passed
            parts.append(f"{job.report.failed} of {ran} tests failed on {where}")
        else:
            parts.append(f"all {job.report.passed} tests passed on {where}")
    if not parts:
        return ""
    text = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])}, and {parts[-1]}"
    return f"{text[:1].upper()}{text[1:]}."


def build_message(run: Run, jobs: list[Job]) -> dict[str, object]:
    """The Slack Block Kit message for a run with at least one broken job.

    Ordered for a reader who stops early: what happened and the likely cause,
    then the buttons, then the detail below a divider. Top-level blocks, since
    Slack folds an attachment behind "Show more".
    """
    trigger = _TRIGGERS.get(run.event, run.event)
    timed_out = all(job.result == "cancelled" for job in jobs if _is_broken(job))
    verb = "timed out" if timed_out else "failed"
    mark = "🔴" if _is_fix_now(jobs) else "🟡"
    headline = f"{mark} {_verdict(jobs)}: live tests {verb} on {run.ref}"
    commit_url = f"https://github.com/{run.repo}/commit/{run.sha}"
    title = run.commit_title if len(run.commit_title) <= 80 else f"{run.commit_title[:79]}…"
    origin = f"{trigger} of {_link(commit_url, run.sha[:7])}"
    if title:
        origin += f": {_esc(title)}"
    lead = " ".join(
        part for part in (_summary(jobs), _breakdown(jobs), *_causes(run, jobs)) if part
    )

    buttons: list[dict[str, object]] = [
        {"type": "button", "text": {"type": "plain_text", "text": "View run"}, "url": run.run_url}
    ]
    buttons += [
        {
            "type": "button",
            "text": {
                "type": "plain_text",
                "text": f"{_SHORT.get(job.key, job.key).capitalize()} log",
            },
            "url": job.log_url,
        }
        for job in jobs
        if _is_broken(job) and job.log_url
    ]
    compare = _compare_url(run)
    if compare and run.commits_since_green:
        label = f"{_plural(run.commits_since_green, 'commit')} since green"
        buttons.append(
            {"type": "button", "text": {"type": "plain_text", "text": label}, "url": compare}
        )

    blocks: list[dict[str, object]] = [
        {"type": "header", "text": {"type": "plain_text", "text": headline}},
        {"type": "section", "text": {"type": "mrkdwn", "text": lead}},
        {"type": "actions", "elements": buttons},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": origin}]},
        {"type": "divider"},
    ]
    failures = _failures(jobs)
    if failures:
        heading = f"*{_plural(len(failures), 'failing test')}*"
        text = f"{heading}\n{_failure_lines(failures, run)}"
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text}})
    steps = _steps(run, jobs, failures)
    if steps:
        numbered = "\n".join(f"{n}. {step}" for n, step in enumerate(steps, start=1))
        blocks.append(
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*Next steps*\n{numbered}"}}
        )
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": "The Live check is advisory, so this does not block merges.",
                }
            ],
        }
    )
    return {"text": f"Live tests {verb} on {run.ref}", "blocks": blocks}


# --- the command line -----------------------------------------------------------


def _github(path: str) -> object:
    """A GitHub API read with the job's token; None when it is not available."""
    token = os.environ.get("GH_TOKEN")
    if not token:
        return None
    request = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            parsed: object = json.load(response)
    except (OSError, ValueError):
        return None
    return parsed


def _job_logs(repo: str, run_id: str) -> dict[str, str]:
    found = _github(f"/repos/{repo}/actions/runs/{run_id}/jobs")
    jobs = found.get("jobs") if isinstance(found, dict) else None
    return {
        str(job["name"]): str(job["html_url"])
        for job in (jobs if isinstance(jobs, list) else [])
        if isinstance(job, dict) and "name" in job and "html_url" in job
    }


def _last_green(repo: str, ref: str, sha: str) -> tuple[str | None, int | None]:
    """The last successful nightly's commit on this branch, and commits since.

    Nightly only: cloud runs only then, and a push run is green with the cloud
    job skipped, which once made a broken cloud read as "green on this commit".
    """
    found = _github(
        f"/repos/{repo}/actions/workflows/{WORKFLOW}/runs"
        f"?branch={ref}&event=schedule&status=success&per_page=1"
    )
    runs = found.get("workflow_runs") if isinstance(found, dict) else None
    first = runs[0] if isinstance(runs, list) and runs else None
    green = (
        str(first.get("head_sha")) if isinstance(first, dict) and first.get("head_sha") else None
    )
    if green is None or green == sha:
        return green, 0 if green else None
    compared = _github(f"/repos/{repo}/compare/{green}...{sha}")
    ahead = compared.get("ahead_by") if isinstance(compared, dict) else None
    return green, ahead if isinstance(ahead, int) else None


def _commit_title(repo: str, sha: str) -> str:
    found = _github(f"/repos/{repo}/commits/{sha}")
    commit = found.get("commit") if isinstance(found, dict) else None
    message = commit.get("message") if isinstance(commit, dict) else None
    return str(message).splitlines()[0] if message else ""


def notify() -> int:
    webhook = os.environ.get("SLACK_WEBHOOK_URL")
    if not webhook:
        sys.stdout.write(
            "::notice::SLACK_WEBHOOK_URL not configured - Slack notification skipped\n"
        )
        return 0
    env = os.environ
    repo, run_id, sha = env["GITHUB_REPOSITORY"], env["GITHUB_RUN_ID"], env["GITHUB_SHA"]
    green, since = _last_green(repo, env.get("GITHUB_REF_NAME", ""), sha)
    run = Run(
        repo=repo,
        sha=sha,
        ref=env.get("GITHUB_REF_NAME", ""),
        event=env.get("GITHUB_EVENT_NAME", ""),
        run_url=f"{env.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/{run_id}",
        commit_title=_commit_title(repo, sha),
        last_green_sha=green,
        commits_since_green=since,
    )
    logs = _job_logs(repo, run_id)
    jobs = [
        Job(
            key=key,
            result=env.get(f"{prefix}_RESULT", ""),
            version=env.get(f"{prefix}_VERSION", ""),
            report=Report.from_json(env.get(f"{prefix}_REPORT", "")),
            log_url=logs.get(key),
        )
        for key, prefix in (("live-local", "LOCAL"), ("live-prod", "PROD"))
    ]
    body = json.dumps(build_message(run, jobs)).encode()
    request = urllib.request.Request(
        webhook, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            status = response.status
    except OSError as err:
        sys.stdout.write(f"::warning::Slack did not take the message: {err}\n")
        return 1
    sys.stdout.write(
        "Slack notified\n" if status == 200 else f"::warning::Slack answered {status}\n"
    )
    return 0 if status == 200 else 1


def main(argv: list[str]) -> int:
    if argv[:1] == ["report"] and len(argv) == 2:
        report = read_report(Path(argv[1]))
        sys.stdout.write(f"{report.to_json() if report else 'null'}\n")
        return 0
    if argv == ["notify"]:
        return notify()
    sys.stderr.write("usage: live_alert.py report <junit.xml> | notify\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
