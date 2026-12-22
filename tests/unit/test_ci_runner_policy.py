import ast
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
    ("ci.yml", "lint-test", "anton-oss"),
    ("docker-build.yml", "build", "anton-oss"),
]
EXECUTOR = "the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main"
EXECUTOR_SECRETS = {
    "TCC_CI_CLIENT_ID": "${{ secrets.TCC_CI_CLIENT_ID }}",
    "TCC_CI_APP_PRIVATE_KEY": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
}
EXECUTOR_GRANT = {"contents": "read", "packages": "write"}
CLASS_POOLS = {"light", "standard", "batch", "queue"}
PROTECTED_CALLERS = [
    ("ci.yml", "lint", "light", "command"),
    ("deploy-assets.yml", "validate", "light", "command"),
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


def _evaluate(node: ast.expr, github: dict) -> object:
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


def _runner(expression: str, github: dict) -> object:
    body = expression.removeprefix("${{").removesuffix("}}")
    body = body.replace("&&", " and ").replace("||", " or ")
    return _evaluate(ast.parse(body.strip(), mode="eval").body, github)


def _github(event: str, actor: str, head: str = "", ref: str = "refs/heads/dev") -> dict:
    repository = "the-cloud-clockwork/agentibrain-kernel"
    payload = {"pull_request": {"head": {"repo": {"full_name": head or repository}}}}
    return {
        "event_name": event,
        "event": payload if event.startswith("pull_request") else {},
        "repository": repository,
        "actor": actor,
        "triggering_actor": actor,
        "ref": ref,
    }


OUTSIDE_CONTEXTS = [
    _github("pull_request", "outsider", "outsider/agentibrain-kernel", "refs/pull/1/merge"),
    _github("pull_request", "nestorcolt", "nestorcolt/agentibrain-kernel", "refs/pull/1/merge"),
    _github("pull_request", "outsider", ref="refs/pull/1/merge"),
    _github("pull_request_target", "nestorcolt", ref="refs/heads/dev"),
    _github("merge_group", "outsider", ref="refs/heads/gh-readonly-queue/dev/pr-1"),
    _github("push", "github-merge-queue[bot]", ref="refs/heads/feature"),
    _github("workflow_dispatch", "outsider"),
]
TRUSTED_CONTEXTS = [
    _github("pull_request", "nestorcolt", ref="refs/pull/1/merge"),
    _github("pull_request", "tcc-main-ci[bot]", ref="refs/pull/1/merge"),
    _github("merge_group", "github-merge-queue[bot]", ref="refs/heads/gh-readonly-queue/dev/pr-1"),
    _github("push", "github-merge-queue[bot]"),
    _github("push", "nestorcolt"),
]


def _events(workflow: dict) -> set[str]:
    trigger = workflow.get("on", workflow.get(True)) or {}
    return {trigger} if isinstance(trigger, str) else set(trigger)


def test_every_home_lab_consumer_is_discovered_from_the_workflow_folder() -> None:
    discovered = {(file, name) for file, name, job in _jobs() if _home_lab(job)}
    assert discovered == {(file, name) for file, name, _ in HOME_LAB_CONSUMERS}


def test_every_protected_caller_is_discovered_from_the_workflow_folder() -> None:
    discovered = {(file, name) for file, name, job in _jobs() if job.get("uses") == EXECUTOR}
    assert discovered == {(file, name) for file, name, _, _ in PROTECTED_CALLERS}


@pytest.mark.parametrize(("workflow", "job", "pool", "recipe"), PROTECTED_CALLERS)
def test_protected_callers_pass_a_class_pool_and_the_app_secrets_but_never_a_runner(
    workflow, job, pool, recipe
):
    data = yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"][job]
    assert set(data) == {"uses", "permissions", "with", "secrets"}
    assert data["uses"] == EXECUTOR
    assert data["permissions"] == EXECUTOR_GRANT
    assert set(data["with"]) == {"pool", "recipe", "command"}
    assert (data["with"]["pool"], data["with"]["recipe"]) == (pool, recipe)
    assert pool in CLASS_POOLS
    assert data["secrets"] == EXECUTOR_SECRETS
    assert "anton" not in json.dumps(data).lower()


@pytest.mark.parametrize(("workflow", "job", "pool"), HOME_LAB_CONSUMERS)
def test_forks_and_outsiders_never_get_a_self_hosted_label(workflow, job, pool):
    runner = yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"][job]["runs-on"]
    assert [_runner(runner, context) for context in OUTSIDE_CONTEXTS] == ["ubuntu-latest"] * len(
        OUTSIDE_CONTEXTS
    )
    assert [_runner(runner, context) for context in TRUSTED_CONTEXTS] == [pool] * len(
        TRUSTED_CONTEXTS
    )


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


def test_no_workflow_with_a_home_lab_consumer_takes_a_privileged_or_foreign_trigger() -> None:
    consumers = {file for file, _, _ in HOME_LAB_CONSUMERS} | {
        file for file, _, _, _ in PROTECTED_CALLERS
    }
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
    assert [
        (file, name)
        for file, name, job in calls
        if not job["uses"].startswith("./") and job["uses"] != EXECUTOR
    ] == [("broken.yml", "call")]
    unguarded = yaml.safe_load((tmp_path / "broken.yml").read_text())["jobs"]["build"]["runs-on"]
    assert _runner(f"${{{{ '{unguarded}' }}}}", OUTSIDE_CONTEXTS[0]) == "anton-oss"
    assert _runner(SELECTOR, OUTSIDE_CONTEXTS[0]) == "ubuntu-latest"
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
