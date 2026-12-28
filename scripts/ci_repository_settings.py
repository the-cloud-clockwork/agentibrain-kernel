import argparse
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPOSITORY = "agentibrain-kernel"
RUNNER_GROUP = {
    "name": "anton-oss",
    "visibility": "selected",
    "allows_public_repositories": True,
    "restricted_to_workflows": False,
    "selected_workflows": [],
    "repositories": ["agentibrain-kernel", "agentihooks"],
}
WRITERS = ["nestorcolt"]
ACCESS: dict[str, tuple[str, list[str]]] = {
    "deploy_keys": ("deploy keys", []),
    "invitations": ("pending invitations", []),
    "repository_runners": ("repository runners", []),
}
DENIED = "Resource not accessible by integration"


def _admits(group: dict[str, Any]) -> bool:
    return group.get("allows_public_repositories") is not False and (
        group.get("visibility") == "all" or REPOSITORY in group.get("repositories", [])
    )


def _access_problems(snapshot: dict[str, Any]) -> list[str]:
    problems = []
    for key, (label, approved) in ACCESS.items():
        entries = snapshot.get(key)
        if entries is None:
            problems.append(f"the audit could not read the {label}")
        elif entries != approved:
            problems.append(f"{label} {entries} differ from the approved {label} {approved}")
    return problems


def _names(
    pages: Callable[[str], list[Any]],
    endpoint: str,
    name: Callable[[dict[str, Any]], str | None],
) -> list[str] | None:
    try:
        listing = pages(endpoint)
    except subprocess.CalledProcessError as error:
        if DENIED in (error.stderr or ""):
            return None
        raise
    entries = [
        entry for page in listing for entry in (page["runners"] if "runners" in page else page)
    ]
    return sorted(name(entry) or f"id {entry['id']}" for entry in entries)


def check(snapshot: dict[str, Any]) -> list[str]:
    problems = []
    if snapshot.get("contributors", {}).get("approval_policy") != "all_external_contributors":
        problems.append("all external contributors must require approval")
    workflow = snapshot.get("workflow", {})
    if workflow.get("default_workflow_permissions") != "read":
        problems.append("workflow tokens must be read only")
    if workflow.get("can_approve_pull_request_reviews") is not False:
        problems.append("workflow tokens must not approve reviews")
    admitting = [group for group in snapshot.get("runner_groups") or [] if _admits(group)]
    if admitting != [RUNNER_GROUP]:
        problems.append("only the approved anton-oss runner group may admit this public repository")
    writers = snapshot.get("writers")
    if writers != WRITERS:
        problems.append(f"repository writers {writers} differ from the approved writers {WRITERS}")
    problems.extend(_access_problems(snapshot))
    required = {
        "dev-no-delete": (
            "refs/heads/dev",
            {
                "deletion",
                "non_fast_forward",
                "required_linear_history",
                "pull_request",
                "required_status_checks",
                "merge_queue",
            },
        ),
        "main-prod-lockdown": (
            "~DEFAULT_BRANCH",
            {"deletion", "non_fast_forward", "required_linear_history", "pull_request"},
        ),
    }
    for name, (branch, controls) in required.items():
        matches = [rule for rule in snapshot.get("rulesets", []) if rule.get("name") == name]
        if len(matches) != 1:
            problems.append(f"{name} must exist exactly once")
            continue
        rule = matches[0]
        refs = rule.get("conditions", {}).get("ref_name", {})
        if (
            rule.get("enforcement") != "active"
            or rule.get("bypass_actors", []) != []
            or refs.get("include") != [branch]
            or refs.get("exclude") != []
            or not controls <= {control.get("type") for control in rule.get("rules", [])}
        ):
            problems.append(f"{name} protection differs from the approved settings")
        if name == "dev-no-delete":
            parameters = {
                "pull_request": {
                    "allowed_merge_methods": ["squash"],
                    "required_approving_review_count": 0,
                    "dismiss_stale_reviews_on_push": False,
                    "require_code_owner_review": False,
                    "require_last_push_approval": False,
                    "required_review_thread_resolution": False,
                },
                "required_status_checks": {
                    "required_status_checks": [
                        {"context": "Gate — Required", "integration_id": 15368}
                    ],
                    "strict_required_status_checks_policy": False,
                    "do_not_enforce_on_create": False,
                },
                "merge_queue": {
                    "check_response_timeout_minutes": 60,
                    "grouping_strategy": "ALLGREEN",
                    "max_entries_to_build": 5,
                    "max_entries_to_merge": 5,
                    "merge_method": "SQUASH",
                    "min_entries_to_merge": 1,
                    "min_entries_to_merge_wait_minutes": 0,
                },
            }
            for control in rule.get("rules", []):
                expected = parameters.get(control.get("type"), {})
                actual = control.get("parameters", {})
                if any(actual.get(key) != value for key, value in expected.items()):
                    problems.append(
                        f"{name} {control['type']} parameters differ from the approved settings"
                    )
    return problems


def read_repository(repository: str) -> dict[str, Any]:
    def gh(*arguments: str) -> Any:
        result = subprocess.run(
            ["gh", "api", *arguments],
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(result.stdout)

    def api(endpoint: str) -> Any:
        return gh(f"repos/{repository}/{endpoint}")

    def pages(endpoint: str) -> list[Any]:
        return gh("--paginate", "--slurp", endpoint)

    def names(endpoint: str, name: Callable[[dict[str, Any]], str | None]) -> list[str] | None:
        return _names(pages, f"repos/{repository}/{endpoint}?per_page=100", name)

    owner = repository.split("/")[0]
    rules = [rule for page in pages(f"repos/{repository}/rulesets?per_page=100") for rule in page]
    groups = []
    for page in pages(f"orgs/{owner}/actions/runner-groups?per_page=100"):
        for group in page["runner_groups"]:
            entry = {
                key: (group.get(key, []) if key == "selected_workflows" else group.get(key))
                for key in RUNNER_GROUP
                if key != "repositories"
            }
            if group.get("visibility") == "selected":
                members = pages(
                    f"orgs/{owner}/actions/runner-groups/{group['id']}/repositories?per_page=100"
                )
                entry["repositories"] = sorted(
                    repo["name"] for listing in members for repo in listing["repositories"]
                )
            groups.append(entry)
    collaborators = pages(f"repos/{repository}/collaborators?affiliation=all&per_page=100")
    return {
        "contributors": api("actions/permissions/fork-pr-contributor-approval"),
        "workflow": api("actions/permissions/workflow"),
        "rulesets": [api(f"rulesets/{rule['id']}") for rule in rules],
        "runner_groups": groups,
        "writers": sorted(
            user["login"]
            for page in collaborators
            for user in page
            if user.get("permissions", {}).get("push", True)
        ),
        "deploy_keys": names("keys", lambda key: key["title"]),
        "invitations": names("invitations", lambda entry: (entry["invitee"] or {}).get("login")),
        "repository_runners": names("actions/runners", lambda runner: runner["name"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--repository")
    source.add_argument("--snapshot", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    snapshot = (
        json.loads(args.snapshot.read_text()) if args.snapshot else read_repository(args.repository)
    )
    if args.report:
        args.report.write_text(json.dumps(snapshot, indent=2) + "\n")
    problems = check(snapshot)
    print(f"Repository security: {len(problems)} problems")
    if any("bypass_actors" not in rule for rule in snapshot.get("rulesets", [])):
        print("::notice::Bypass actor inventory is unproven with read only credentials")
    for problem in problems:
        print(f"::error::{problem}")
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
