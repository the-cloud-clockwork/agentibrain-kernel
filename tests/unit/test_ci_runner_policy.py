import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
SELECTOR = (
    "${{ (github.event_name != 'pull_request_target' && "
    "(github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) && "
    'contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.actor) && '
    'contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.triggering_actor) || '
    "(github.event_name == 'merge_group' || github.event_name == 'push' && github.ref == 'refs/heads/dev') && "
    "github.actor == 'github-merge-queue[bot]' && github.triggering_actor == 'github-merge-queue[bot]') && "
    "'anton-oss' || 'ubuntu-latest' }}"
)


HOME_LAB_CONSUMERS = [
    ("ci.yml", "lint", "anton-oss-light"),
    ("ci.yml", "lint-test", "anton-oss"),
    ("docker-build.yml", "build", "anton-oss"),
    ("deploy-assets.yml", "validate", "anton-oss-light"),
    ("ci.yml", "gate-required", "anton-oss-light"),
    ("runner-security.yml", "settings-audit", "anton-oss-light"),
]
HOSTED_JOBS = [
    ("ci.yml", "macos-smoke", "macos-latest"),
    ("pages.yml", "build", "ubuntu-latest"),
    ("pages.yml", "deploy", "ubuntu-latest"),
    ("publish-pypi.yml", "publish", "ubuntu-latest"),
    ("release.yml", "release", "ubuntu-latest"),
]
PRIVILEGED_EVENTS = {"pull_request_target", "workflow_run", "workflow_call"}


def _workflows() -> dict[str, dict]:
    return {
        path.name: yaml.safe_load(path.read_text()) or {}
        for path in sorted(WORKFLOWS.iterdir())
        if path.suffix in {".yml", ".yaml"}
    }


def _jobs() -> list[tuple[str, str, dict]]:
    return [
        (file, name, job)
        for file, workflow in _workflows().items()
        for name, job in (workflow.get("jobs") or {}).items()
    ]


def _home_lab(job: dict) -> bool:
    return "uses" not in job and "anton" in json.dumps(job.get("runs-on", "")).lower()


def _events(workflow: dict) -> set[str]:
    trigger = workflow.get("on", workflow.get(True)) or {}
    return {trigger} if isinstance(trigger, str) else set(trigger)


def test_every_home_lab_consumer_is_discovered_from_the_workflow_folder() -> None:
    discovered = {(file, name) for file, name, job in _jobs() if _home_lab(job)}
    assert discovered == {(file, name) for file, name, _ in HOME_LAB_CONSUMERS}


def test_every_other_inline_job_runs_on_its_declared_hosted_label() -> None:
    hosted = {
        (file, name, job.get("runs-on"))
        for file, name, job in _jobs()
        if "uses" not in job and not _home_lab(job)
    }
    assert hosted == set(HOSTED_JOBS)


def test_no_reusable_workflow_call_receives_a_home_lab_label_or_runs_remote_code() -> None:
    calls = [(file, name, job) for file, name, job in _jobs() if "uses" in job]
    assert [(file, name) for file, name, job in calls if "anton" in json.dumps(job).lower()] == []
    assert [(file, name) for file, name, job in calls if not job["uses"].startswith("./")] == []


def test_no_workflow_with_a_home_lab_consumer_takes_a_privileged_or_foreign_trigger() -> None:
    consumers = {file for file, _, _ in HOME_LAB_CONSUMERS}
    assert {
        file: sorted(_events(workflow) & PRIVILEGED_EVENTS)
        for file, workflow in _workflows().items()
        if file in consumers and _events(workflow) & PRIVILEGED_EVENTS
    } == {}


def test_home_lab_checkouts_never_persist_the_job_token() -> None:
    persisted = [
        (file, name, index)
        for file, name, job in _jobs()
        if _home_lab(job)
        for index, step in enumerate(job.get("steps") or [])
        if str(step.get("uses", "")).startswith("actions/checkout@")
        and (step.get("with") or {}).get("persist-credentials") is not False
    ]
    assert persisted == []


def test_synthetic_violations_are_caught_by_the_discovery_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "broken.yml").write_text(
        yaml.safe_dump(
            {
                "on": {"pull_request": {}, "workflow_call": {}},
                "jobs": {
                    "call": {
                        "uses": "org/repo/.github/workflows/x.yml@v1",
                        "with": {"runner": "anton-oss"},
                    },
                    "build": {
                        "runs-on": "anton-oss",
                        "steps": [{"uses": "actions/checkout@v4"}],
                    },
                },
            }
        )
    )
    monkeypatch.setattr(sys.modules[__name__], "WORKFLOWS", tmp_path)

    calls = [(file, name, job) for file, name, job in _jobs() if "uses" in job]
    assert [(file, name) for file, name, job in calls if "anton" in json.dumps(job).lower()] == [
        ("broken.yml", "call")
    ]
    assert [(file, name) for file, name, job in calls if not job["uses"].startswith("./")] == [
        ("broken.yml", "call")
    ]
    assert {
        file: sorted(_events(workflow) & PRIVILEGED_EVENTS)
        for file, workflow in _workflows().items()
        if _events(workflow) & PRIVILEGED_EVENTS
    } == {"broken.yml": ["workflow_call"]}
    assert [
        (file, name, index)
        for file, name, job in _jobs()
        if _home_lab(job)
        for index, step in enumerate(job.get("steps") or [])
        if str(step.get("uses", "")).startswith("actions/checkout@")
        and (step.get("with") or {}).get("persist-credentials") is not False
    ] == [("broken.yml", "build", 0)]


@pytest.mark.parametrize(("workflow", "job", "pool"), HOME_LAB_CONSUMERS)
def test_linux_checks_use_the_protected_trusted_selector(workflow, job, pool):
    data = yaml.safe_load((WORKFLOWS / workflow).read_text())
    assert data["jobs"][job]["runs-on"] == SELECTOR.replace("'anton-oss'", f"'{pool}'")


@pytest.mark.parametrize(("workflow", "job", "runner"), HOSTED_JOBS)
def test_hosted_exemptions_remain_hosted(workflow, job, runner):
    data = yaml.safe_load((WORKFLOWS / workflow).read_text())
    assert data["jobs"][job]["runs-on"] == runner


def test_trusted_actor_policy_matches_the_shared_approvals():
    assert json.loads((WORKFLOWS / "trusted-actors.json").read_text()) == {
        "actors": ["nestorcolt", "agenticore-app[bot]", "tcc-main-ci[bot]"],
        "queue_actor": "github-merge-queue[bot]",
    }
