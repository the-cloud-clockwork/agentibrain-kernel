import json
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
CARRIED = ROOT / ".github/jobs"
DISPATCHER = ROOT / ".github/actions/protected-job/action.yml"
EXECUTOR = "the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main"
EXECUTOR_SECRETS = {
    "TCC_CI_CLIENT_ID": "${{ secrets.TCC_CI_CLIENT_ID }}",
    "TCC_CI_APP_PRIVATE_KEY": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
}
READ = {"contents": "read"}
PACKAGES = {"contents": "read", "packages": "write"}
CLASS_POOLS = {"light", "standard", "batch", "queue"}
PROTECTED_CALLERS = [
    ("ci.yml", "lint", "light", "command", PACKAGES),
    ("ci.yml", "lint-test", "standard", "job", READ),
    ("deploy-assets.yml", "validate", "light", "command", PACKAGES),
    ("docker-build.yml", "build", "standard", "job", PACKAGES),
]
HOSTED_JOBS = [
    ("ci.yml", "macos-smoke", "macos-latest"),
    ("ci.yml", "gate-required", "ubuntu-latest"),
    ("runner-security.yml", "settings-audit", "ubuntu-latest"),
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


def _composites() -> dict[str, dict]:
    return {
        path.parent.relative_to(CARRIED).as_posix(): yaml.safe_load(path.read_text())
        for path in sorted(CARRIED.glob("*/*/action.yml"))
    }


def _events(workflow: dict) -> set[str]:
    trigger = workflow.get("on", workflow.get(True)) or {}
    return {trigger} if isinstance(trigger, str) else set(trigger)


def test_no_job_names_a_home_lab_label() -> None:
    assert [(file, name) for file, name, job in _jobs() if _home_lab(job)] == []


def test_every_protected_caller_is_discovered_from_the_workflow_folder() -> None:
    discovered = {(file, name) for file, name, job in _jobs() if job.get("uses") == EXECUTOR}
    assert discovered == {(file, name) for file, name, *_ in PROTECTED_CALLERS}


@pytest.mark.parametrize(("workflow", "job", "pool", "recipe", "grant"), PROTECTED_CALLERS)
def test_protected_callers_pass_a_class_pool_and_the_app_secrets_but_never_a_runner(
    workflow: str, job: str, pool: str, recipe: str, grant: dict[str, str]
) -> None:
    document = _workflows()[workflow]
    data = document["jobs"][job]
    assert set(data) - {"permissions", "strategy"} == {"uses", "with", "secrets"}
    assert data.get("permissions", document["permissions"]) == grant
    assert set(data["with"]) == {"pool", "recipe", "command"}
    assert (data["with"]["pool"], data["with"]["recipe"]) == (pool, recipe)
    assert pool in CLASS_POOLS
    assert data["secrets"] == EXECUTOR_SECRETS
    assert "anton" not in json.dumps(data).lower()


def test_every_carried_job_has_one_caller_and_one_composite() -> None:
    called = {}
    for file, name, job in _jobs():
        if job.get("uses") == EXECUTOR and job["with"]["recipe"] == "job":
            context = json.loads(re.sub(r"\$\{\{.*?\}\}", "null", job["with"]["command"]))
            called[context["job"]] = (f"{Path(file).stem}/{name}", "matrix" in context)
    assert called == {name: (name, True) for name in _composites()}


def test_the_dispatcher_takes_only_the_context_and_names_no_secret() -> None:
    text = DISPATCHER.read_text()
    document = yaml.safe_load(text)
    assert document["inputs"] == {"context": {"required": True}}
    assert set(document) == {"name", "description", "inputs", "runs"}
    assert re.findall(r"secrets|github\.token|[A-Z]+(?:_[A-Z]+)+", text) == []
    refusal, *steps = document["runs"]["steps"]
    assert json.dumps(sorted(_composites()), separators=(",", ":")) in refusal["if"]
    assert refusal["run"].endswith("exit 1")
    assert [step["uses"] for step in steps] == [
        f"./source/.github/jobs/{name}" for name in sorted(_composites())
    ]
    assert all(step["with"] == {"context": "${{ inputs.context }}"} for step in steps)


def test_carried_jobs_take_only_the_context_and_drop_the_checkout_token() -> None:
    for name, composite in _composites().items():
        assert composite["inputs"] == {"context": {"required": True}}, name
        checkouts = [
            step
            for step in composite["runs"]["steps"]
            if str(step.get("uses", "")).startswith("actions/checkout@")
        ]
        assert [step["with"] for step in checkouts] == [{"persist-credentials": False}], name
        assert re.findall(r"\$\{\{[^}]*\bsecrets\b", json.dumps(composite)) == [], name


def test_the_test_database_has_no_password_and_listens_on_loopback_only() -> None:
    steps = _composites()["ci/lint-test"]["runs"]["steps"]
    start = next(step for step in steps if "docker run" in step.get("run", ""))["run"]
    assert re.findall(r" (?:-p|-P|--publish)\b", start) == []
    assert "--network host" in start
    assert "pgvector/pgvector:pg16 -c listen_addresses=127.0.0.1\n" in start
    assert "POSTGRES_HOST_AUTH_METHOD=trust" in start
    assert "password" not in json.dumps(steps).lower()
    urls = {value for step in steps for value in step.get("env", {}).values() if "://" in value}
    assert urls == {"postgresql://brain@127.0.0.1:5432/brain"}
    assert steps[-1]["if"] == "always()"
    assert steps[-1]["run"].startswith('docker rm -f "$STORE"')


def test_a_merge_group_probes_the_queue_runner_and_a_container_on_it() -> None:
    steps = _composites()["ci/lint-test"]["runs"]["steps"]
    [probe] = [step for step in steps if "PROBE" in step.get("env", {})]
    assert "github.event_name == 'merge_group'" in probe["if"]
    assert re.fullmatch(
        r"https://raw\.githubusercontent\.com/the-cloud-clockwork/agentihooks/[0-9a-f]{40}/"
        r"scripts/ci_runner_reachability\.py",
        probe["env"]["PROBE"],
    )
    assert probe["run"].count("--pool anton-oss-queue") == 2
    assert "docker run --rm -i" in probe["run"]
    assert "--network host" not in probe["run"]


def test_lint_runs_the_admission_policy_tests_against_the_installed_gate() -> None:
    command = _workflows()["ci.yml"]["jobs"]["lint"]["with"]["command"]
    assert (
        'RUNNER_TRUST_GATE="$gate" python -m pytest -q --noconftest tests/policy'
        in command.splitlines()
    )


def test_every_other_inline_job_runs_on_its_declared_hosted_label() -> None:
    hosted = {
        (file, name, job.get("runs-on"))
        for file, name, job in _jobs()
        if "uses" not in job and not _home_lab(job)
    }
    assert hosted == set(HOSTED_JOBS)


def test_no_reusable_workflow_call_receives_a_home_lab_label_or_runs_foreign_code() -> None:
    calls = [(file, name, job) for file, name, job in _jobs() if "uses" in job]
    assert [(file, name) for file, name, job in calls if "anton" in json.dumps(job).lower()] == []
    assert [
        (file, name)
        for file, name, job in calls
        if not job["uses"].startswith("./") and job["uses"] != EXECUTOR
    ] == []


def test_no_workflow_with_a_protected_caller_takes_a_privileged_or_foreign_trigger() -> None:
    consumers = {file for file, *_ in PROTECTED_CALLERS}
    assert {
        file: sorted(_events(workflow) & PRIVILEGED_EVENTS)
        for file, workflow in _workflows().items()
        if file in consumers and _events(workflow) & PRIVILEGED_EVENTS
    } == {}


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
    assert [
        (file, name)
        for file, name, job in calls
        if not job["uses"].startswith("./") and job["uses"] != EXECUTOR
    ] == [("broken.yml", "call")]
    assert [(file, name) for file, name, job in _jobs() if _home_lab(job)] == [
        ("broken.yml", "build")
    ]
    assert {
        file: sorted(_events(workflow) & PRIVILEGED_EVENTS)
        for file, workflow in _workflows().items()
        if _events(workflow) & PRIVILEGED_EVENTS
    } == {"broken.yml": ["workflow_call"]}


@pytest.mark.parametrize(("workflow", "job", "runner"), HOSTED_JOBS)
def test_hosted_exemptions_remain_hosted(workflow, job, runner):
    data = yaml.safe_load((WORKFLOWS / workflow).read_text())
    assert data["jobs"][job]["runs-on"] == runner


def test_trusted_actor_policy_matches_the_shared_approvals():
    assert json.loads((WORKFLOWS / "trusted-actors.json").read_text()) == {
        "actors": ["nestorcolt", "agenticore-app[bot]", "tcc-main-ci[bot]"],
        "queue_actor": "github-merge-queue[bot]",
    }
