import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
REPOSITORY = "the-cloud-clockwork/agentibrain-kernel"
FORK = "outsider/agentibrain-kernel"
EXECUTOR = "the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml"
QUEUE = "github-merge-queue[bot]"
SHA = "a" * 40
BASE = "b" * 40
LABELS = {"light": "anton-oss-light", "standard": "anton-oss"}
QUEUE_LABELS = {"light": {"anton-oss-light"}, "standard": {"anton-oss", "anton-oss-queue"}}


def _pull(author: str, head: str = REPOSITORY) -> dict[str, object]:
    return {
        "number": 7,
        "head": {"repo": {"full_name": head}},
        "user": {"login": author},
        "merge_commit_sha": SHA,
        "merged_at": "2026-12-22T00:00:00Z",
    }


def _api(author: str) -> Callable[[str], tuple[int, object]]:
    commits = [{"sha": SHA, "parents": [{"sha": BASE}]}]
    queued = {"ref": f"refs/heads/gh-readonly-queue/dev/pr-7-{BASE}", "object": {"sha": SHA}}
    answers: dict[str, tuple[int, object]] = {
        "orgs/the-cloud-clockwork/members/nestorcolt": (204, None),
        "users/tcc-main-ci%5Bbot%5D": (200, {"id": 339839781, "type": "Bot"}),
        "users/agenticore-app%5Bbot%5D": (200, {"id": 265009420, "type": "Bot"}),
        f"repos/{REPOSITORY}/compare/{BASE}...{SHA}": (
            200,
            {"status": "ahead", "total_commits": 1, "commits": commits},
        ),
        f"repos/{REPOSITORY}/git/matching-refs/heads/gh-readonly-queue/dev/": (200, [queued]),
        f"repos/{REPOSITORY}/pulls/7": (200, _pull(author)),
        f"repos/{REPOSITORY}/commits/{SHA}/pulls?per_page=100": (200, [_pull(author)]),
    }
    return lambda path: answers.get(path, (404, None))


PUSHED = {"before": BASE, "after": SHA}
GROUPED = {"merge_group": {"head_sha": SHA, "base_sha": BASE, "base_ref": "refs/heads/dev"}}
ADMITTED = {
    "member pull request": ("pull_request", {"pull_request": _pull("nestorcolt")}, "nestorcolt"),
    "org App pull request": (
        "pull_request",
        {"pull_request": _pull("tcc-main-ci[bot]")},
        "tcc-main-ci[bot]",
    ),
    "second org App dispatch": ("workflow_dispatch", {}, "agenticore-app[bot]"),
    "member push": ("push", PUSHED, "nestorcolt"),
    "member dispatch": ("workflow_dispatch", {}, "nestorcolt"),
    "queued push of a member pull request": ("push", PUSHED, QUEUE),
}
REFUSED = {
    "outsider fork": ("pull_request", {"pull_request": _pull("outsider", FORK)}, "outsider"),
    "outsider fork run by a member": (
        "pull_request",
        {"pull_request": _pull("outsider", FORK)},
        "nestorcolt",
    ),
    "member fork": (
        "pull_request",
        {"pull_request": _pull("nestorcolt", "nestorcolt/agentibrain-kernel")},
        "nestorcolt",
    ),
    "outsider branch": ("pull_request", {"pull_request": _pull("outsider")}, "outsider"),
    "outsider branch run by a member": (
        "pull_request",
        {"pull_request": _pull("outsider")},
        "nestorcolt",
    ),
    "foreign App": (
        "pull_request",
        {"pull_request": _pull("dependabot[bot]")},
        "dependabot[bot]",
    ),
    "target event": ("pull_request_target", {"pull_request": _pull("nestorcolt")}, "nestorcolt"),
    "outsider push": ("push", PUSHED, "outsider"),
    "outsider dispatch": ("workflow_dispatch", {}, "outsider"),
}


def _pools() -> list[tuple[str, str]]:
    return [
        (f"{path.name}/{name}", job["with"]["pool"])
        for path in sorted(WORKFLOWS.glob("*.y*ml"))
        for name, job in yaml.safe_load(path.read_text())["jobs"].items()
        if job.get("uses") == f"{EXECUTOR}@main"
    ]


@pytest.fixture(scope="module")
def trust() -> ModuleType:
    gate = os.environ.get("RUNNER_TRUST_GATE")
    if not gate:
        pytest.fail("RUNNER_TRUST_GATE names no agentihooks checkout")
    spec = importlib.util.spec_from_file_location(
        "runner_trust", Path(gate) / "scripts/ci_runner_trust.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _runner(
    trust: ModuleType,
    pool: str,
    event: str,
    payload: dict[str, object],
    actor: str,
    author: str,
    triggering: str = "",
    ref: str = "refs/heads/main",
    api: Callable[[str], tuple[int, object]] | None = None,
) -> str:
    policy = Path(os.environ["RUNNER_TRUST_GATE"]) / ".github/workflows/trusted-actors.json"
    source = trust.Source(
        event=event,
        payload=payload,
        repository=REPOSITORY,
        sha=SHA,
        ref="refs/heads/dev",
        actor=actor,
        triggering_actor=triggering or actor,
        workflow_ref=f"{EXECUTOR}@{ref}",
    )
    actors = trust.validate_actors(json.loads(policy.read_text()))
    return trust.admit(source, pool, api or _api(author), actors).runner


@pytest.mark.parametrize(("job", "pool"), _pools())
@pytest.mark.parametrize("case", ADMITTED)
def test_the_operator_and_the_org_apps_reach_the_home_lab_pool(
    trust: ModuleType, job: str, pool: str, case: str
) -> None:
    assert _runner(trust, pool, *ADMITTED[case], author="nestorcolt") == LABELS[pool]


@pytest.mark.parametrize(("job", "pool"), _pools())
@pytest.mark.parametrize("case", REFUSED)
def test_outsiders_and_forks_only_reach_a_hosted_runner(
    trust: ModuleType, job: str, pool: str, case: str
) -> None:
    assert _runner(trust, pool, *REFUSED[case], author="outsider") == "ubuntu-latest"


@pytest.mark.parametrize(("job", "pool"), _pools())
def test_an_outsider_cannot_borrow_a_trusted_identity(
    trust: ModuleType, job: str, pool: str
) -> None:
    pull = {"pull_request": _pull("nestorcolt")}
    runners = [
        _runner(trust, pool, "pull_request", pull, "nestorcolt", "nestorcolt", "outsider"),
        _runner(trust, pool, "pull_request", pull, "outsider", "nestorcolt", "nestorcolt"),
        _runner(trust, pool, "push", PUSHED, QUEUE, "outsider"),
        _runner(trust, pool, "merge_group", GROUPED, QUEUE, "outsider"),
    ]
    assert runners == ["ubuntu-latest"] * 4


@pytest.mark.parametrize(("job", "pool"), _pools())
def test_a_queued_member_pull_request_reaches_the_home_lab(
    trust: ModuleType, job: str, pool: str
) -> None:
    runner = _runner(trust, pool, "merge_group", GROUPED, QUEUE, "nestorcolt")
    assert runner in QUEUE_LABELS[pool]


@pytest.mark.parametrize(("job", "pool"), _pools())
@pytest.mark.parametrize("identity", [{"id": 1, "type": "Bot"}, {"id": 339839781, "type": "User"}])
def test_an_account_posing_as_an_org_app_is_refused(
    trust: ModuleType, job: str, pool: str, identity: dict[str, object]
) -> None:
    runner = _runner(
        trust,
        pool,
        "workflow_dispatch",
        {},
        "tcc-main-ci[bot]",
        "nestorcolt",
        api=lambda path: (200, identity),
    )
    assert runner == "ubuntu-latest"


@pytest.mark.parametrize(("job", "pool"), _pools())
def test_an_executor_from_any_ref_but_main_is_refused(
    trust: ModuleType, job: str, pool: str
) -> None:
    runner = _runner(
        trust,
        pool,
        "push",
        PUSHED,
        "nestorcolt",
        "nestorcolt",
        ref="refs/heads/feature",
    )
    assert runner == "ubuntu-latest"


def test_the_kernel_calls_the_executor() -> None:
    assert _pools()


def test_every_home_lab_job_chooses_its_runner_as_the_shared_gate_renders_it(
    trust: ModuleType,
) -> None:
    runners = {
        f"{path.name}/{name}": job["runs-on"]
        for path in sorted(WORKFLOWS.glob("*.y*ml"))
        for name, job in yaml.safe_load(path.read_text())["jobs"].items()
        if "anton" in str(job.get("runs-on", ""))
    }
    assert runners
    assert set(runners.values()) <= {trust.home("light"), trust.home("standard")}


def test_the_dispatcher_runs_the_steps_the_executor_generator_renders() -> None:
    root = WORKFLOWS.parents[1]
    program = (
        "import json, sys; from pathlib import Path; "
        "from scripts.ci_executor import OUTPUTS; "
        "from scripts.ci_executor.carriers import discover, dispatcher; "
        "print(json.dumps(dispatcher(discover(Path(sys.argv[1])), OUTPUTS)))"
    )
    rendered = subprocess.run(
        [sys.executable, "-c", program, str(root)],
        cwd=os.environ["RUNNER_TRUST_GATE"],
        capture_output=True,
        text=True,
        check=True,
    )
    generated = json.loads(rendered.stdout)
    written = yaml.safe_load((root / ".github/actions/protected-job/action.yml").read_text())
    assert written["runs"] == generated["runs"]
    assert generated["outputs"] == {}
