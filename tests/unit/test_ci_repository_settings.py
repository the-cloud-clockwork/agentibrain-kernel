import importlib.util
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci_repository_settings.py"
SPEC = importlib.util.spec_from_file_location("ci_repository_settings", SCRIPT)
settings = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(settings)


@pytest.fixture
def snapshot():
    return {
        "contributors": {"approval_policy": "all_external_contributors"},
        "workflow": {
            "default_workflow_permissions": "read",
            "can_approve_pull_request_reviews": False,
        },
        "rulesets": [
            json.loads((ROOT / ".github/rulesets/dev-no-delete.json").read_text()),
            {
                "name": "main-prod-lockdown",
                "enforcement": "active",
                "bypass_actors": [],
                "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
                "rules": [
                    {"type": "deletion"},
                    {"type": "non_fast_forward"},
                    {"type": "required_linear_history"},
                    {"type": "pull_request"},
                ],
            },
        ],
        "runner_groups": [
            {
                "name": "Default",
                "visibility": "all",
                "allows_public_repositories": False,
                "restricted_to_workflows": False,
                "selected_workflows": [],
            },
            {
                "name": "anton-oss",
                "visibility": "selected",
                "allows_public_repositories": True,
                "restricted_to_workflows": False,
                "selected_workflows": [],
                "repositories": ["agentibrain-kernel", "agentihooks"],
            },
        ],
        "writers": ["nestorcolt"],
        "deploy_keys": [],
        "invitations": [],
        "repository_runners": [],
    }


def test_current_security_settings_pass(snapshot):
    assert settings.check(snapshot) == []


def test_read_only_ruleset_responses_omit_bypass_inventory(snapshot):
    for rule in snapshot["rulesets"]:
        rule.pop("bypass_actors")
    assert settings.check(snapshot) == []


@pytest.mark.parametrize(
    ("section", "key", "value", "message"),
    [
        ("contributors", "approval_policy", "first_time_contributors", "external contributors"),
        ("workflow", "default_workflow_permissions", "write", "read only"),
        ("workflow", "can_approve_pull_request_reviews", True, "approve reviews"),
    ],
)
def test_security_setting_drift_fails(snapshot, section, key, value, message):
    snapshot[section][key] = value
    assert any(message in problem for problem in settings.check(snapshot))


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize(
    "change", ["disabled", "bypass", "missing_rule", "wrong_branch", "excluded"]
)
def test_branch_protection_drift_fails(snapshot, index, change):
    rule = snapshot["rulesets"][index]
    if change == "disabled":
        rule["enforcement"] = "disabled"
    elif change == "bypass":
        rule["bypass_actors"] = [{"actor_id": 1, "actor_type": "Integration"}]
    elif change == "missing_rule":
        rule["rules"].pop()
    elif change == "wrong_branch":
        rule["conditions"]["ref_name"]["include"] = ["refs/heads/other"]
    else:
        rule["conditions"]["ref_name"]["exclude"] = ["refs/heads/main"]
    assert settings.check(snapshot)


@pytest.mark.parametrize(
    "control",
    [
        "deletion",
        "non_fast_forward",
        "required_linear_history",
        "pull_request",
        "required_status_checks",
        "merge_queue",
    ],
)
def test_missing_dev_control_fails(snapshot, control):
    dev = snapshot["rulesets"][0]
    dev["rules"] = [rule for rule in dev["rules"] if rule["type"] != control]
    assert settings.check(snapshot)


@pytest.mark.parametrize(
    ("control", "parameter", "value"),
    [
        ("pull_request", "allowed_merge_methods", ["merge", "squash"]),
        ("pull_request", "required_approving_review_count", 1),
        ("required_status_checks", "required_status_checks", []),
        (
            "required_status_checks",
            "required_status_checks",
            [{"context": "Other check", "integration_id": 15368}],
        ),
        (
            "required_status_checks",
            "required_status_checks",
            [{"context": "Gate — Required", "integration_id": 1}],
        ),
        ("required_status_checks", "do_not_enforce_on_create", True),
        ("merge_queue", "merge_method", "MERGE"),
        ("merge_queue", "grouping_strategy", "HEADGREEN"),
    ],
)
def test_dev_rule_parameters_drift_fails(snapshot, control, parameter, value):
    rule = next(rule for rule in snapshot["rulesets"][0]["rules"] if rule["type"] == control)
    rule["parameters"][parameter] = value
    assert settings.check(snapshot)


def test_missing_readback_fails():
    assert settings.check({})


@pytest.mark.parametrize("key", ["runner_groups", "writers"])
def test_missing_runner_group_or_writer_readback_fails(snapshot: dict, key: str) -> None:
    snapshot.pop(key)
    assert settings.check(snapshot)


@pytest.mark.parametrize(
    "change",
    [
        "default_opened_to_public",
        "extra_group_selects_kernel",
        "group_visible_to_all",
        "group_removed",
        "group_restricted",
        "repository_added",
        "kernel_removed",
    ],
)
def test_runner_group_drift_fails(snapshot: dict, change: str) -> None:
    default, group = snapshot["runner_groups"]
    if change == "default_opened_to_public":
        default["allows_public_repositories"] = True
    elif change == "extra_group_selects_kernel":
        snapshot["runner_groups"].append({**group, "name": "anton-oss-batch"})
    elif change == "group_visible_to_all":
        group["visibility"] = "all"
    elif change == "group_removed":
        snapshot["runner_groups"].remove(group)
    elif change == "group_restricted":
        group["restricted_to_workflows"] = True
    elif change == "repository_added":
        group["repositories"].append("someone-else")
    else:
        group["repositories"].remove("agentibrain-kernel")
    problems = settings.check(snapshot)
    assert problems == ["only the approved anton-oss runner group may admit this public repository"]


def test_runner_group_without_public_access_never_admits_the_kernel(snapshot: dict) -> None:
    group = snapshot["runner_groups"][1]
    snapshot["runner_groups"].append(
        {**group, "name": "private-pool", "allows_public_repositories": False}
    )
    assert settings.check(snapshot) == []


@pytest.mark.parametrize(
    "writers", [["nestorcolt", "outside-writer"], [], ["outside-writer"], ["Nestorcolt"]]
)
def test_writer_drift_fails(snapshot: dict, writers: list[str]) -> None:
    snapshot["writers"] = writers
    problems = settings.check(snapshot)
    assert len(problems) == 1 and "repository writers" in problems[0]


ACCESS = {
    "deploy_keys": "deploy keys",
    "invitations": "pending invitations",
    "repository_runners": "repository runners",
}
KEY_BODY = "ssh-ed25519 AAAAplantedkeybody"


def access_responses(repository: str) -> dict[str, list]:
    return {
        f"repos/{repository}/keys?per_page=100": [[]],
        f"repos/{repository}/invitations?per_page=100": [[]],
        f"repos/{repository}/actions/runners?per_page=100": [{"total_count": 0, "runners": []}],
    }


def readback_responses(repository: str, snapshot: dict) -> dict[str, object]:
    owner = repository.split("/")[0]
    return {
        f"repos/{repository}/rulesets?per_page=100": [[]],
        f"orgs/{owner}/actions/runner-groups?per_page=100": [{"runner_groups": []}],
        f"repos/{repository}/collaborators?affiliation=all&per_page=100": [[]],
        f"repos/{repository}/actions/permissions/fork-pr-contributor-approval": snapshot[
            "contributors"
        ],
        f"repos/{repository}/actions/permissions/workflow": snapshot["workflow"],
        **access_responses(repository),
    }


@pytest.mark.parametrize(("key", "label"), ACCESS.items())
def test_an_unknown_access_entry_fails_with_its_name(snapshot: dict, key: str, label: str) -> None:
    snapshot[key] = ["planted-entry"]
    problems = settings.check(snapshot)
    assert len(problems) == 1
    assert label in problems[0] and "planted-entry" in problems[0]


@pytest.mark.parametrize(("key", "label"), ACCESS.items())
def test_unread_access_fails_by_name(snapshot: dict, key: str, label: str) -> None:
    snapshot.pop(key)
    assert settings.check(snapshot) == [f"the audit could not read the {label}"]


def test_readback_names_access_entries_from_every_page_without_key_or_email(
    monkeypatch: pytest.MonkeyPatch, snapshot: dict
) -> None:
    repository = "the-cloud-clockwork/agentibrain-kernel"
    responses = {
        **readback_responses(repository, snapshot),
        f"repos/{repository}/keys?per_page=100": [
            [{"id": 1, "title": "planted-key", "key": KEY_BODY}],
            [{"id": 2, "title": "", "key": KEY_BODY}],
        ],
        f"repos/{repository}/invitations?per_page=100": [
            [{"id": 3, "invitee": {"login": "stranger"}}],
            [{"id": 4, "invitee": None, "email": "stranger@example.com"}],
        ],
        f"repos/{repository}/actions/runners?per_page=100": [
            {"total_count": 2, "runners": [{"id": 5, "name": "planted-runner"}]},
            {"total_count": 2, "runners": [{"id": 6, "name": "second-runner"}]},
        ],
    }

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, json.dumps(responses[command[-1]]), "")

    monkeypatch.setattr(settings.subprocess, "run", run)
    readback = settings.read_repository(repository)
    assert readback["deploy_keys"] == ["id 2", "planted-key"]
    assert readback["invitations"] == ["id 4", "stranger"]
    assert readback["repository_runners"] == ["planted-runner", "second-runner"]
    assert KEY_BODY not in json.dumps(readback)
    assert "stranger@example.com" not in json.dumps(readback)


@pytest.mark.parametrize(
    ("key", "endpoint"),
    [
        ("deploy_keys", "keys"),
        ("invitations", "invitations"),
        ("repository_runners", "actions/runners"),
    ],
)
def test_a_right_the_token_lacks_is_reported_and_other_failures_raise(
    monkeypatch: pytest.MonkeyPatch, snapshot: dict, key: str, endpoint: str
) -> None:
    repository = "the-cloud-clockwork/agentibrain-kernel"
    responses = readback_responses(repository, snapshot)
    refused = f"repos/{repository}/{endpoint}?per_page=100"
    stderr = "gh: Resource not accessible by integration (HTTP 403)\n"

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[-1] == refused:
            raise subprocess.CalledProcessError(1, command, output="", stderr=stderr)
        return subprocess.CompletedProcess(command, 0, json.dumps(responses[command[-1]]), "")

    monkeypatch.setattr(settings.subprocess, "run", run)
    readback = settings.read_repository(repository)
    assert readback[key] is None
    assert [other for other in ACCESS if readback[other] is None] == [key]
    assert f"the audit could not read the {ACCESS[key]}" in settings.check(readback)
    stderr = "gh: API rate limit exceeded (HTTP 403)\n"
    with pytest.raises(subprocess.CalledProcessError):
        settings.read_repository(repository)


@pytest.mark.parametrize(
    ("plant", "label"),
    [
        ("deploy-key-drift", "deploy keys"),
        ("invitation-drift", "pending invitations"),
        ("repository-runner-drift", "repository runners"),
    ],
)
def test_the_access_plants_turn_the_audit_red(
    snapshot: dict, tmp_path: Path, plant: str, label: str
) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/runner-security.yml").read_text())
    options = workflow[True]["workflow_dispatch"]["inputs"]["plant"]["options"]
    assert plant in options
    step = next(
        step
        for step in workflow["jobs"]["settings-audit"]["steps"]
        if "PLANT" in step.get("env", {})
    )
    source = step["run"].split("<<'PY'\n", 1)[1].rsplit("PY", 1)[0]
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/__init__.py").touch()
    (tmp_path / "scripts/ci_repository_settings.py").write_text(SCRIPT.read_text())
    (tmp_path / "repository-security.json").write_text(json.dumps(snapshot))
    result = subprocess.run(
        [sys.executable, "-c", source],
        cwd=tmp_path,
        env={"PLANT": plant},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1, result.stderr
    assert result.stdout.count("::error::") == 1
    assert label in result.stdout and "planted-" in result.stdout


def test_readback_collects_runner_groups_and_push_writers(
    monkeypatch: pytest.MonkeyPatch, snapshot: dict
) -> None:
    owner = "the-cloud-clockwork"
    repository = f"{owner}/agentibrain-kernel"
    groups = [
        {**group, "id": number, "default": number == 1, "inherited": False}
        for number, group in enumerate(snapshot["runner_groups"], start=1)
    ]
    for group in groups:
        group.pop("repositories", None)
    responses = {
        **access_responses(repository),
        f"repos/{repository}/rulesets?per_page=100": [[]],
        f"orgs/{owner}/actions/runner-groups?per_page=100": [
            {"total_count": 2, "runner_groups": groups}
        ],
        f"orgs/{owner}/actions/runner-groups/2/repositories?per_page=100": [
            {"repositories": [{"name": "agentihooks"}]},
            {"repositories": [{"name": "agentibrain-kernel"}]},
        ],
        f"repos/{repository}/collaborators?affiliation=all&per_page=100": [
            [
                {"login": "nestorcolt", "permissions": {"push": True, "admin": True}},
                {"login": "reader", "permissions": {"push": False, "pull": True}},
            ]
        ],
        f"repos/{repository}/actions/permissions/fork-pr-contributor-approval": snapshot[
            "contributors"
        ],
        f"repos/{repository}/actions/permissions/workflow": snapshot["workflow"],
    }
    calls = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, json.dumps(responses[command[-1]]), "")

    monkeypatch.setattr(settings.subprocess, "run", run)
    readback = settings.read_repository(repository)
    assert readback["runner_groups"] == snapshot["runner_groups"]
    assert readback["writers"] == ["nestorcolt"]
    assert readback["contributors"] == {"approval_policy": "all_external_contributors"}
    assert all(command[:2] == ["gh", "api"] for command in calls)
    assert [command for command in calls if "--paginate" in command] == [
        ["gh", "api", "--paginate", "--slurp", endpoint]
        for endpoint in [
            f"repos/{repository}/rulesets?per_page=100",
            f"orgs/{owner}/actions/runner-groups?per_page=100",
            f"orgs/{owner}/actions/runner-groups/2/repositories?per_page=100",
            f"repos/{repository}/collaborators?affiliation=all&per_page=100",
            f"repos/{repository}/keys?per_page=100",
            f"repos/{repository}/invitations?per_page=100",
            f"repos/{repository}/actions/runners?per_page=100",
        ]
    ]


def test_readback_fails_closed_on_a_collaborator_without_permissions_data(
    monkeypatch: pytest.MonkeyPatch, snapshot: dict
) -> None:
    owner = "the-cloud-clockwork"
    repository = f"{owner}/agentibrain-kernel"
    groups = [
        {**group, "id": number, "default": number == 1, "inherited": False}
        for number, group in enumerate(snapshot["runner_groups"], start=1)
    ]
    for group in groups:
        group.pop("repositories", None)
    responses = {
        **access_responses(repository),
        f"repos/{repository}/rulesets?per_page=100": [[]],
        f"orgs/{owner}/actions/runner-groups?per_page=100": [
            {"total_count": 2, "runner_groups": groups}
        ],
        f"orgs/{owner}/actions/runner-groups/2/repositories?per_page=100": [
            {"repositories": [{"name": "agentihooks"}]},
            {"repositories": [{"name": "agentibrain-kernel"}]},
        ],
        f"repos/{repository}/collaborators?affiliation=all&per_page=100": [
            [
                {"login": "nestorcolt", "permissions": {"push": True, "admin": True}},
                {"login": "unseen-writer"},
            ]
        ],
        f"repos/{repository}/actions/permissions/fork-pr-contributor-approval": snapshot[
            "contributors"
        ],
        f"repos/{repository}/actions/permissions/workflow": snapshot["workflow"],
    }

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, json.dumps(responses[command[-1]]), "")

    monkeypatch.setattr(settings.subprocess, "run", run)
    readback = settings.read_repository(repository)
    assert readback["writers"] == ["nestorcolt", "unseen-writer"]
    merged = {
        **snapshot,
        "runner_groups": readback["runner_groups"],
        "writers": readback["writers"],
    }
    assert settings.check(merged) == [
        "repository writers ['nestorcolt', 'unseen-writer'] differ from the approved writers ['nestorcolt']"
    ]


def test_readback_defaults_a_missing_selected_workflows_field_to_empty(
    monkeypatch: pytest.MonkeyPatch, snapshot: dict
) -> None:
    owner = "the-cloud-clockwork"
    repository = f"{owner}/agentibrain-kernel"
    groups = [
        {**group, "id": number, "default": number == 1, "inherited": False}
        for number, group in enumerate(snapshot["runner_groups"], start=1)
    ]
    for group in groups:
        group.pop("repositories", None)
        group.pop("selected_workflows", None)
    responses = {
        **access_responses(repository),
        f"repos/{repository}/rulesets?per_page=100": [[]],
        f"orgs/{owner}/actions/runner-groups?per_page=100": [
            {"total_count": 2, "runner_groups": groups}
        ],
        f"orgs/{owner}/actions/runner-groups/2/repositories?per_page=100": [
            {"repositories": [{"name": "agentihooks"}]},
            {"repositories": [{"name": "agentibrain-kernel"}]},
        ],
        f"repos/{repository}/collaborators?affiliation=all&per_page=100": [
            [{"login": "nestorcolt", "permissions": {"push": True, "admin": True}}]
        ],
        f"repos/{repository}/actions/permissions/fork-pr-contributor-approval": snapshot[
            "contributors"
        ],
        f"repos/{repository}/actions/permissions/workflow": snapshot["workflow"],
    }

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, json.dumps(responses[command[-1]]), "")

    monkeypatch.setattr(settings.subprocess, "run", run)
    readback = settings.read_repository(repository)
    assert readback["runner_groups"] == snapshot["runner_groups"]
    merged = {**snapshot, "runner_groups": readback["runner_groups"]}
    assert settings.check(merged) == []


def test_owner_push_rule_is_an_explicit_operator_exception(snapshot):
    snapshot["rulesets"].append({"name": "owner-and-apps-only-push", "enforcement": "disabled"})
    assert settings.check(snapshot) == []


def test_the_audit_token_reads_settings_runner_groups_and_private_members_only() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/runner-security.yml").read_text())
    token = next(
        step["with"]
        for step in workflow["jobs"]["settings-audit"]["steps"]
        if step.get("uses", "").startswith("actions/create-github-app-token@")
    )
    assert {key: value for key, value in token.items() if key.startswith("permission-")} == {
        "permission-administration": "read",
        "permission-organization-self-hosted-runners": "read",
        "permission-members": "read",
    }


def test_cli_reports_all_drift_and_exits_red(snapshot, tmp_path):
    drift = deepcopy(snapshot)
    drift["contributors"]["approval_policy"] = "first_time_contributors"
    drift["workflow"]["can_approve_pull_request_reviews"] = True
    source = tmp_path / "settings.json"
    source.write_text(json.dumps(drift))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--snapshot", str(source)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "2 problems" in result.stdout
    assert "external contributors" in result.stdout
    assert "approve reviews" in result.stdout
