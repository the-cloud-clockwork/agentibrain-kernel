import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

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
HOME_JOBS = [
    ("ci.yml", "gate-required", "anton-oss-light"),
    ("pages.yml", "build", "anton-oss"),
    ("pages.yml", "deploy", "anton-oss-light"),
    ("release.yml", "release", "anton-oss-light"),
    ("runner-security.yml", "settings-audit", "anton-oss-light"),
]
HOSTED_JOBS = [
    ("ci.yml", "macos-smoke", "macos-latest"),
    ("publish-pypi.yml", "publish", "ubuntu-latest"),
]
HOSTED_REASONS = ROOT / ".github/hosted-reasons.json"
CONTAINER_ACTIONS = ("actions/jekyll-build-pages@", "pypa/gh-action-pypi-publish@")
REPOSITORY = "the-cloud-clockwork/agentibrain-kernel"
QUEUE = "github-merge-queue[bot]"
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


def _evaluate(node: ast.expr, github: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id == "github":
        return github
    if isinstance(node, ast.Attribute):
        parent = _evaluate(node.value, github)
        return parent.get(node.attr) if isinstance(parent, dict) else None
    if isinstance(node, ast.BoolOp):
        result = None
        for operand in node.values:
            result = _evaluate(operand, github)
            if isinstance(node.op, ast.And) != bool(result):
                return result
        return result
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        left = _evaluate(node.left, github)
        right = _evaluate(node.comparators[0], github)
        return left == right if isinstance(node.ops[0], ast.Eq) else left != right
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        arguments = [_evaluate(argument, github) for argument in node.args]
        if node.func.id == "fromJSON":
            return json.loads(arguments[0])
        if node.func.id == "contains":
            return arguments[1] in arguments[0]
    raise ValueError(f"unsupported expression {ast.dump(node)}")


def _runner(expression: str, github: dict[str, Any]) -> Any:
    if not expression.startswith("${{"):
        return expression
    body = expression.removeprefix("${{").removesuffix("}}")
    body = body.replace("&&", " and ").replace("||", " or ")
    return _evaluate(ast.parse(body.strip(), mode="eval").body, github)


def _github(
    event: str, actor: str, head: str = REPOSITORY, ref: str = "refs/heads/dev", rerun: str = ""
) -> dict[str, Any]:
    pull = {"pull_request": {"head": {"repo": {"full_name": head}}}}
    return {
        "event_name": event,
        "event": pull if event.startswith("pull_request") else {},
        "repository": REPOSITORY,
        "actor": actor,
        "triggering_actor": rerun or actor,
        "ref": ref,
    }


OUTSIDE = {
    "outsider fork": _github("pull_request", "outsider", "outsider/agentibrain-kernel"),
    "outsider fork rerun by the operator": _github(
        "pull_request", "outsider", "outsider/agentibrain-kernel", rerun="nestorcolt"
    ),
    "outsider fork pushed to by the operator": _github(
        "pull_request", "nestorcolt", "outsider/agentibrain-kernel"
    ),
    "operator fork": _github("pull_request", "nestorcolt", "nestorcolt/agentibrain-kernel"),
    "outsider branch": _github("pull_request", "outsider"),
    "operator work rerun by an outsider": _github("pull_request", "nestorcolt", rerun="outsider"),
    "foreign App": _github("pull_request", "dependabot[bot]"),
    "target event": _github("pull_request_target", "nestorcolt"),
    "outsider merge group": _github("merge_group", "outsider"),
    "queue off dev": _github("push", QUEUE, ref="refs/heads/feature"),
    "queued push rerun by an outsider": _github("push", QUEUE, rerun="outsider"),
    "outsider push": _github("push", "outsider"),
    "outsider schedule": _github("schedule", "outsider"),
    "outsider dispatch": _github("workflow_dispatch", "outsider"),
}
TRUSTED = {
    "operator pull request": _github("pull_request", "nestorcolt"),
    "org App pull request": _github("pull_request", "tcc-main-ci[bot]"),
    "merge group": _github("merge_group", QUEUE, ref="refs/heads/gh-readonly-queue/dev/pr-1"),
    "queued push": _github("push", QUEUE),
    "queued push rerun by the operator": _github("push", QUEUE, rerun="nestorcolt"),
    "operator push to main": _github("push", "nestorcolt", ref="refs/heads/main"),
    "org App schedule": _github("schedule", "tcc-main-ci[bot]", ref="refs/heads/main"),
    "org App dispatch": _github("workflow_dispatch", "agenticore-app[bot]"),
}


def test_every_home_lab_job_is_discovered_from_the_workflow_folder() -> None:
    discovered = {(file, name) for file, name, job in _jobs() if _home_lab(job)}
    assert discovered == {(file, name) for file, name, _ in HOME_JOBS}


@pytest.mark.parametrize(("workflow", "job", "pool"), HOME_JOBS)
@pytest.mark.parametrize("case", OUTSIDE)
def test_an_outside_event_only_reaches_a_hosted_runner(
    workflow: str, job: str, pool: str, case: str
) -> None:
    runner = _workflows()[workflow]["jobs"][job]["runs-on"]
    assert _runner(runner, OUTSIDE[case]) == "ubuntu-latest"


@pytest.mark.parametrize(("workflow", "job", "pool"), HOME_JOBS)
@pytest.mark.parametrize("case", TRUSTED)
def test_the_operator_the_org_apps_and_the_queue_reach_the_home_lab(
    workflow: str, job: str, pool: str, case: str
) -> None:
    runner = _workflows()[workflow]["jobs"][job]["runs-on"]
    assert _runner(runner, TRUSTED[case]) == pool


def test_every_hosted_job_names_its_reason() -> None:
    reasons = json.loads(HOSTED_REASONS.read_text())
    assert set(reasons) == {f"{file}/{name}" for file, name, _ in HOSTED_JOBS}
    assert all(reason.strip() for reason in reasons.values())


def test_no_container_action_runs_on_the_set_without_docker() -> None:
    containers = {
        (file, name)
        for file, name, job in _jobs()
        for step in job.get("steps") or []
        if str(step.get("uses", "")).startswith(CONTAINER_ACTIONS)
    }
    light = {(file, name) for file, name, pool in HOME_JOBS if pool == "anton-oss-light"}
    assert containers
    assert containers & light == set()


def test_only_the_release_keeps_a_checkout_token_on_the_home_lab() -> None:
    persisted = {
        (file, name)
        for file, name, job in _jobs()
        if _home_lab(job)
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/checkout@")
        and (step.get("with") or {}).get("persist-credentials") is not False
    }
    assert persisted == {("release.yml", "release")}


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


@pytest.mark.parametrize("runner_set", ["anton-oss", "anton-oss-queue"])
def test_a_merge_group_probes_its_own_runner_and_a_container_on_it(runner_set: str) -> None:
    steps = _composites()["ci/lint-test"]["runs"]["steps"]
    [probe] = [step for step in steps if "PROBE_COMMIT" in step.get("env", {})]
    assert "github.event_name == 'merge_group'" in probe["if"]
    assert re.fullmatch(r"[0-9a-f]{40}", probe["env"]["PROBE_COMMIT"])
    assert probe["run"].count('--pool "$pool"') == 2
    [named] = [line for line in probe["run"].splitlines() if line.startswith("pool=")]
    read = subprocess.run(
        ["bash", "-euc", f'{named}\nprintf %s "$pool"'],
        env={"PATH": os.environ["PATH"], "RUNNER_NAME": f"{runner_set}-b7ppv-runner-vbbrf"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert read.stdout == runner_set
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


def test_no_workflow_that_reaches_the_home_lab_takes_a_privileged_or_foreign_trigger() -> None:
    consumers = {file for file, *_ in [*PROTECTED_CALLERS, *HOME_JOBS]}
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
