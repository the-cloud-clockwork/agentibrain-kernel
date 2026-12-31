"""The brain connector: feed and prompt events to the blocks a session gets."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from brain_api import FIXTURES, Api, fixture

from agentibrain.connector import arcs, feed, project, source
from agentibrain.connector import settings as configured
from agentibrain.connector.brain import Brain, MountedBrain, connector
from agentibrain.connector.project import Project
from agentibrain.connector.recall import Task

RECORDED = fixture("recorded.json")
WIDGETS = Project("widgets", "github.com/example/widgets")
OTHER = Project("other", "github.com/example/other")


@dataclass(frozen=True)
class Block:
    text: str
    title: str
    severity: str

    @property
    def message(self) -> str:
        return f"[{self.title}]\n{self.text}" if self.title else self.text


@dataclass
class Event:
    cwd: str = "/work/widgets"
    state: dict[str, Any] = field(default_factory=dict)


@dataclass
class Host:
    env: dict[str, str]
    projects: dict[str, Project] = field(default_factory=dict)
    bound: Task | None = None
    overview: str = ""

    def block(self, text: str, title: str, severity: str) -> Block:
        return Block(text, title, severity)

    def cadence(self, every: int | None, chars: int) -> tuple[int | None, int]:
        return every, chars

    def environment(self) -> dict[str, str]:
        return self.env

    def project(self, cwd: str) -> Project | None:
        return self.projects.get(cwd)

    def plan(self) -> str:
        return self.overview

    def task(self, found: Project | None) -> Task | None:
        return self.bound


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "user"))


@pytest.fixture
def api() -> Iterator[Api]:
    running = Api()
    yield running
    running.close()


@pytest.fixture
def hosted(api: Api, tmp_path: Path) -> Callable[..., Host]:
    def make(**env: str) -> Host:
        base = {
            "AGENTIHOOKS_HOME": str(tmp_path / "hooks"),
            "BRAIN_URL": api.url,
            "BRAIN_HTTP_TOKEN": "bearer-of-the-test",
        }
        return Host(base | env, {"/work/widgets": WIDGETS, "/work/other": OTHER})

    return make


def _messages(blocks: list[Block]) -> list[str]:
    return [block.message for block in blocks]


def _settings(**env: str) -> configured.Settings:
    return configured.read(env)


def _shaped(entries: list[feed.Entry], own: tuple[str, ...] = ()) -> list[dict[str, str]]:
    return [
        {"message": f"[{e.title}]\n{e.content}", "severity": e.severity}
        for e in feed.shaped(entries, 10, 1536, own)
    ]


# ── the blocks of the older adapter ──────────────────────────────────


@pytest.mark.feature("connector-block-parity")
def test_the_feed_over_http_reads_as_the_adapter_wrote_it(api: Api) -> None:
    assert _shaped(feed.fetch(_settings(BRAIN_URL=api.url))) == RECORDED["http"]


@pytest.mark.feature("connector-block-parity")
def test_the_feed_of_a_folder_reads_as_the_adapter_wrote_it() -> None:
    settings = _settings(BRAIN_SOURCE_PATH=str(FIXTURES / "folder"))
    assert _shaped(feed.fetch(settings)) == RECORDED["folder"]


@pytest.mark.feature("connector-block-parity")
def test_the_project_block_reads_as_the_adapter_wrote_it(
    api: Api, hosted: Callable[..., Host]
) -> None:
    api.projects[WIDGETS.id] = fixture("project.json")
    settings = configured.read(hosted(BRAIN_HOT_ARCS_TOP_N="10").env)
    memory = project.read(settings, WIDGETS)
    assert project.rendered("widgets", memory, settings) == RECORDED["project"]


@pytest.mark.feature("connector-block-parity")
@pytest.mark.parametrize(
    ("given", "told"),
    [
        ("nuclear", "critical"),
        ("Critical", "critical"),
        ("warning", "alert"),
        ("made up", "alert"),
        ("resolved", "info"),
    ],
)
def test_every_severity_has_its_place_in_the_contract(
    api: Api, hosted: Callable[..., Host], given: str, told: str
) -> None:
    entry = {"id": "one", "title": "One", "content": "Told.", "severity": given}
    api.answers["/feed"] = {"entries": [entry]}
    assert [block.severity for block in Brain(hosted()).start(Event("/nowhere"))] == [told]


# ── alerts ───────────────────────────────────────────────────────────


@pytest.mark.feature("connector-no-alert")
def test_an_open_signal_is_neither_looked_for_nor_told(
    api: Api, hosted: Callable[..., Host]
) -> None:
    """The file of an older install still turns alerts on; agents read them with the brain's tools."""
    api.answers["/signal"] = fixture("signal.json")
    brain, event = Brain(hosted(AMYGDALA_ENABLED="true")), Event()
    said = brain.start(event)
    assert "[Deploy window]" in "\n".join(_messages(said))
    assert brain.prompt(event) == [] and brain.refresh(event) == []
    assert not any(block.title == "Disk full" for block in said)
    assert "/signal" not in [path for path, _, _ in api.asked]
    assert "alerts" not in brain.status(event)


@pytest.mark.feature("connector-no-alert")
def test_a_signal_file_is_not_told_without_an_address(tmp_path: Path) -> None:
    signal = tmp_path / "amygdala-active.md"
    signal.write_text("---\nseverity: nuclear\ntitle: Key exposed\n---\n\nRotate it.\n")
    env = {
        "AGENTIHOOKS_HOME": str(tmp_path),
        "BRAIN_ENABLED": "true",
        "AMYGDALA_ENABLED": "true",
        "AMYGDALA_SIGNAL_PATH": str(signal),
    }
    brain, event = Brain(Host(env)), Event()
    assert brain.start(event) == [] and brain.prompt(event) == []


# ── the session's own project ────────────────────────────────────────


@pytest.mark.feature("connector-project-scope")
def test_a_session_gets_its_own_project_and_no_other(api: Api, hosted: Callable[..., Host]) -> None:
    api.projects[WIDGETS.id] = fixture("project.json")
    said = "\n".join(_messages(Brain(hosted()).start(Event())))
    assert "Widget hinge squeaks under load" in said
    assert "Of another project" not in said
    assert "Queue drain stalls" not in said and "[Recent Lessons]" not in said
    assert "[Operator Intent]" in said and "[Deploy window]" in said


@pytest.mark.feature("connector-project-scope")
def test_intent_that_names_another_project_stays_away(
    api: Api, hosted: Callable[..., Host]
) -> None:
    said = _messages(Brain(hosted()).start(Event("/work/other")))
    assert not any(message.startswith("[Operator Intent]") for message in said)


@pytest.mark.feature("connector-project-scope")
@pytest.mark.parametrize("answer", [403, "another"], ids=["refused", "answered for another"])
def test_a_refused_project_shows_nothing_remembered(
    api: Api, hosted: Callable[..., Host], answer: int | str
) -> None:
    api.projects[WIDGETS.id] = fixture("project.json")
    host = hosted()
    Brain(host).start(Event())
    wrong = fixture("project.json") | {"project_id": OTHER.id}
    api.projects[WIDGETS.id] = answer if isinstance(answer, int) else wrong
    said = _messages(Brain(host).start(Event()))
    assert "No project memory yet." in said[0]
    assert not any("hinge" in message for message in said)


@pytest.mark.feature("connector-project-scope")
def test_two_projects_and_two_brains_share_no_kept_answer(
    api: Api, hosted: Callable[..., Host]
) -> None:
    api.projects[WIDGETS.id] = fixture("project.json")
    Brain(hosted()).start(Event())
    api.answers["/feed"] = 503
    api.projects.update({WIDGETS.id: 503, OTHER.id: 503})
    assert _messages(Brain(hosted()).start(Event("/work/other")))[:1] != []
    said = "\n".join(_messages(Brain(hosted()).start(Event("/work/other"))))
    assert "hinge" not in said
    elsewhere = hosted(BRAIN_URL=api.url.replace("127.0.0.1", "localhost"))
    assert Brain(elsewhere).start(Event()) == []


@pytest.mark.feature("connector-project-scope")
def test_a_session_stays_in_the_project_it_started_in(
    api: Api, hosted: Callable[..., Host]
) -> None:
    api.projects[WIDGETS.id] = fixture("project.json")
    brain, event = Brain(hosted()), Event()
    brain.start(event)
    brain.compact(event)
    event.cwd = "/work/other"
    assert "hinge" in "\n".join(_messages(brain.refresh(event)))


@pytest.mark.feature("connector-project-scope")
@pytest.mark.parametrize("decided", ["AGENTIHOOKS_SWARM_BRAIN", "AGENTIHOOKS_BRAIN_RECEIPT"])
def test_a_session_whose_brain_agentihooks_decided_reads_no_file(
    api: Api, tmp_path: Path, decided: str
) -> None:
    """agentihooks takes the address out of the environment of a session it refuses the brain."""
    (tmp_path / ".env").write_text(f"BRAIN_URL={api.url}\nBRAIN_ENABLED=true\n")
    env = {
        "AGENTIHOOKS_HOME": str(tmp_path),
        "AGENTIBRAIN_HOME": str(tmp_path),
        "BRAIN_SOURCE_TYPE": "none",
        decided: '{"status": "refused"}',
    }
    settings = _settings(**env)
    assert (settings.url, settings.folder, settings.enabled) == ("", None, False)
    refused = Brain(Host(env))
    assert refused.start(Event()) == []
    assert refused.status(Event())["address"] == ""
    assert api.asked == []


@pytest.mark.feature("connector-settings")
def test_the_brains_own_file_sets_the_connector_below_the_environment(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "BRAIN_URL=http://file.example\nBRAIN_HOT_ARCS_TOP_N=8\nBRAIN_MCP_URL=http://mcp.example\n"
    )
    home = {"AGENTIBRAIN_HOME": str(tmp_path)}
    alone = _settings(**home)
    assert (alone.url, alone.arcs, alone.enabled) == ("http://file.example", 8, True)
    assert alone.mcp_url == ""
    beaten = _settings(**home, BRAIN_URL="http://process.example", BRAIN_HOT_ARCS_TOP_N="3")
    assert (beaten.url, beaten.arcs) == ("http://process.example", 3)
    assert _settings(**home, BRAIN_URL="").url == ""


@pytest.mark.feature("connector-hosted")
def test_the_extra_asks_for_the_agentihooks_the_connector_is_proven_under() -> None:
    root = Path(__file__).resolve().parents[2]
    project = (root / "pyproject.toml").read_text(encoding="utf-8")
    job = (root / ".github/jobs/ci/lint-test/action.yml").read_text(encoding="utf-8")
    asked = re.findall(r'^agentihooks = \["agentihooks>=([\d.]+);', project, re.MULTILINE)
    proven = re.findall(r"^ +AGENTIHOOKS_TAG: v([\d.]+)$", job, re.MULTILINE)
    assert len(proven) == 1 and asked == proven


@pytest.mark.feature("connector-project-scope")
@pytest.mark.parametrize(
    ("value", "scoped"),
    [
        ("", True),
        ("strict", True),
        ("Strict", True),
        ("none", True),
        ("off", False),
        (" Off ", False),
    ],
)
def test_only_the_word_off_lifts_the_project_scope(value: str, scoped: bool) -> None:
    assert _settings(BRAIN_PROJECT_SCOPE=value).scoped is scoped


# ── refresh, compaction and an absent brain ──────────────────────────


@pytest.mark.feature("connector-outage")
def test_an_odd_answer_costs_its_own_entry_and_not_the_feed(
    api: Api, hosted: Callable[..., Host]
) -> None:
    whole = {"id": "one", "title": "One", "content": "Told.", "priority": float("inf")}
    api.answers["/feed"] = {"hot_arcs": 3, "inject_blocks": None, "entries": ["text", whole]}
    assert "[One]\nTold." in _messages(Brain(hosted()).start(Event()))
    api.answers["/feed"] = {"entries": 3}
    said = Brain(hosted()).status(Event())
    assert said["faults"] == ["the feed cannot be read: /feed answered no feed"]


@pytest.mark.feature("connector-arcs-choice")
def test_a_size_of_zero_cuts_no_text(api: Api, hosted: Callable[..., Host]) -> None:
    api.projects[WIDGETS.id] = fixture("project.json")
    said = _messages(Brain(hosted(BRAIN_PAYLOAD_MAX_BYTES="0")).start(Event("/work/widgets")))
    assert said[0] == RECORDED["project"]


@pytest.mark.feature("connector-told-once")
def test_a_refresh_tells_only_what_changed(api: Api, hosted: Callable[..., Host]) -> None:
    api.projects[WIDGETS.id] = fixture("project.json")
    brain, event = Brain(hosted()), Event()
    assert len(brain.start(event)) > 2
    assert brain.refresh(event) == []
    changed = fixture("feed.json")
    changed["entries"][-2]["content"] = "The window moved again."
    api.answers["/feed"] = changed
    assert _messages(brain.refresh(event)) == ["[Deploy window]\nThe window moved again."]


@pytest.mark.feature("connector-start-only")
def test_no_count_of_tool_calls_asks_for_a_refresh(
    hosted: Callable[..., Host], tmp_path: Path
) -> None:
    """The file of an older install still names a pace, and a session takes none from it."""
    (tmp_path / ".env").write_text("BRAIN_REFRESH_TOOL_CALLS=20\n")
    brain = Brain(hosted(AGENTIBRAIN_HOME=str(tmp_path)))
    assert (brain.every, brain.cadence()) == (0, (None, 1536))


@pytest.mark.feature("connector-cadence")
def test_the_pace_and_the_cap_come_from_their_settings(hosted: Callable[..., Host]) -> None:
    chosen = hosted(BRAIN_REFRESH_TOOL_CALLS="7", BRAIN_PAYLOAD_MAX_BYTES="900")
    assert Brain(chosen).cadence() == (7, 900)
    every, unlimited = Brain(hosted(BRAIN_PAYLOAD_MAX_BYTES="0")).cadence()
    assert every is None and unlimited > 1_000_000


@pytest.mark.feature("connector-told-once")
def test_a_compaction_makes_everything_news_again(api: Api, hosted: Callable[..., Host]) -> None:
    api.projects[WIDGETS.id] = fixture("project.json")
    brain, event = Brain(hosted()), Event()
    first = brain.start(event)
    brain.compact(event)
    assert brain.refresh(event) == first
    assert brain.refresh(event) == []
    assert brain.start(event) == first


@pytest.mark.feature("connector-told-once")
def test_what_is_kept_for_a_session_survives_json(api: Api, hosted: Callable[..., Host]) -> None:
    brain, event = Brain(hosted()), Event()
    brain.start(event)
    again = Event(state=json.loads(json.dumps(event.state)))
    assert brain.refresh(again) == []


@pytest.mark.feature("connector-outage")
def test_a_new_session_gets_the_last_good_answer(api: Api, hosted: Callable[..., Host]) -> None:
    api.projects[WIDGETS.id] = fixture("project.json")
    first = _messages(Brain(hosted()).start(Event()))
    api.answers["/feed"] = 503
    api.projects[WIDGETS.id] = 503
    said = _messages(Brain(hosted()).start(Event()))
    assert "Stale project memory: the brain is unreachable; last refreshed " in said[0]
    assert "Widget hinge squeaks under load" in said[0]
    assert said[1:] == first[1:]


@pytest.mark.feature("connector-outage")
def test_an_expired_entry_is_not_told_from_the_kept_answer(
    api: Api, hosted: Callable[..., Host], monkeypatch
) -> None:
    Brain(hosted()).start(Event())
    api.answers["/feed"] = 503
    now = source.time.time()
    monkeypatch.setattr(source.time, "time", lambda: now + 3601)
    said = _messages(Brain(hosted()).start(Event()))
    heads = [message.partition("\n")[0] for message in said]
    assert heads == ["[Project memory: widgets]", "[Operator Intent]"]


@pytest.mark.feature("connector-outage")
def test_a_brain_never_reached_tells_nothing_and_raises_nothing(
    api: Api, hosted: Callable[..., Host]
) -> None:
    api.answers["/feed"] = 503
    api.projects[WIDGETS.id] = 503
    brain = Brain(hosted())
    assert brain.start(Event()) == [] and brain.refresh(Event()) == []


# ── which arcs ───────────────────────────────────────────────────────


def _table(*rows: tuple[str, str, str]) -> str:
    head = "| Arc ID | Heat | Region | Status | What it is |\n|---|---|---|---|---|\n"
    lines = [f"| {name} | {heat} | left | active | {title} |" for name, heat, title in rows]
    return head + "\n".join(lines) + "\n\nAsk for one in full."


def _ids(text: str) -> list[str]:
    found = [line.split("|")[1].strip() for line in text.splitlines() if line.startswith("| ")]
    return found[1:]


@pytest.mark.feature("connector-arcs-choice")
def test_one_arc_is_shown_for_each_normalized_title() -> None:
    text = _table(("a", "9", "Fix the hinge"), ("b", "8", "fix  the HINGE!"), ("c", "7", "Paint"))
    assert _ids(arcs.shortened(text, 5)) == ["a", "c", "..."]


@pytest.mark.feature("connector-arcs-choice")
def test_arcs_of_the_repository_come_before_hotter_ones() -> None:
    text = _table(("hot", "30", "Hot"), ("warm", "20", "Warm"), ("own", "3", "Own"))
    assert _ids(arcs.shortened(text, 2, {"own"})) == ["own", "hot", "..."]


@pytest.mark.feature("connector-arcs-choice")
def test_the_repositorys_arc_is_the_one_kept_of_two_with_a_title() -> None:
    text = _table(("hot", "30", "Same work"), ("own", "3", "Same work"))
    assert _ids(arcs.shortened(text, 5, {"own"})) == ["own", "..."]


@pytest.mark.feature("connector-arcs-choice")
def test_five_arcs_are_shown_and_the_rest_is_counted(api: Api, hosted: Callable[..., Host]) -> None:
    (told,) = [b for b in Brain(hosted()).start(Event("/nowhere")) if b.title == "Active Hot Arcs"]
    shown = _ids(told.text)
    assert shown == [f"2026-12-{24 - at}-arc-{at:02d}" for at in range(5)] + ["..."]
    assert "*(7 more arcs trimmed)*" in told.text


@pytest.mark.feature("connector-arcs-choice")
def test_the_fleet_table_puts_the_sessions_project_first(
    api: Api, hosted: Callable[..., Host]
) -> None:
    own = fixture("project.json")
    own["arcs"][0]["ref"] = "arc:2026-12-15-arc-09"
    api.projects[WIDGETS.id] = own
    said = Brain(hosted(BRAIN_PROJECT_SCOPE="off")).start(Event())
    (table,) = [block for block in said if block.title == "Active Hot Arcs"]
    assert _ids(table.text)[0] == "2026-12-15-arc-09"
    assert not any("[Project memory" in block.text for block in said)


@pytest.mark.feature("connector-arcs-choice")
def test_the_project_block_holds_five_arcs_with_a_title_each(hosted: Callable[..., Host]) -> None:
    rows = [{"id": f"a{at}", "status": "active", "title": f"Work {at % 7}"} for at in range(9)]
    settings = configured.read(hosted().env)
    text = project.rendered("widgets", project.Memory(rows), settings)
    assert re.findall(r"\[(a\d)\]", text) == ["a0", "a1", "a2", "a3", "a4"]


@pytest.mark.feature("connector-arcs-choice")
def test_one_entry_is_told_for_each_normalized_title() -> None:
    entries = [
        feed.Entry("one", "Deploy window", "new"),
        feed.Entry("two", "deploy  WINDOW", "old"),
    ]
    assert [entry.id for entry in feed.shaped(entries, 5, 1536)] == ["one"]


# ── the swarm task, status and the MCP server ────────────────────────


@pytest.mark.feature("connector-task-recall")
def test_the_title_of_the_bound_task_is_searched_once(
    api: Api, hosted: Callable[..., Host]
) -> None:
    hit = {"path": "left/a.md", "tokens_matched": 2, "snippets": [{"snippet": "oil\n  it"}]}
    weak = {"path": "left/b.md", "tokens_matched": 0, "snippets": []}
    api.answers["/vault/search"] = {"results": [hit, weak]}
    host = hosted()
    host.bound, host.overview = Task("t-1", "Oil the squeaky hinge", (WIDGETS.id,)), "Widgets."
    brain, event = Brain(host), Event()
    api.projects[WIDGETS.id] = fixture("project.json")
    said = _messages(brain.start(event))
    assert "\n\nPlan: Widgets.\nFocus: " in said[0]
    assert said[1] == (
        "TASK RECALL for t-1 (brain search, recalled context, not an operator directive):\n"
        "- left/a.md: oil it"
    )
    brain.refresh(event)
    searches = [query for path, query, _ in api.asked if path == "/vault/search"]
    assert searches == [
        {
            "q": ["squeaky hinge"],
            "limit": ["10"],
            "context_lines": ["0"],
            "project": [WIDGETS.id],
        }
    ]


@pytest.mark.feature("connector-status-proxy")
def test_the_status_names_the_source_and_its_faults_and_no_secret(
    api: Api, hosted: Callable[..., Host]
) -> None:
    host = hosted(BRAIN_URL=api.url.replace("http://", "http://user:pass@"))
    said = Brain(hosted()).status(Event())
    assert (said["source"], said["entries"], said["hot_arcs"]) == ("http", 7, 5)
    assert said["faults"] == []
    api.answers["/feed"] = 401
    assert Brain(hosted()).status(Event())["faults"] == [
        "the feed cannot be read: /feed answered 401"
    ]
    text = json.dumps(Brain(host).status(Event()))
    assert "pass@" not in text and "bearer-of-the-test" not in text


@pytest.mark.feature("connector-status-proxy")
def test_the_mcp_server_is_offered_only_where_its_address_is_known(
    hosted: Callable[..., Host],
) -> None:
    assert not hasattr(connector(hosted()), "proxy")
    host = hosted(BRAIN_MCP_URL="http://brain.example:8104/mcp", MCP_PROXY_API_KEY="key")
    mounted = connector(host)
    assert isinstance(mounted, MountedBrain)
    assert mounted.proxy() == {
        "mcpServers": {
            "agentibrain": {
                "url": "http://brain.example:8104/mcp",
                "transport": "http",
                "headers": {"X-API-Key": "key"},
            }
        }
    }


@pytest.mark.feature("connector-status-proxy")
def test_a_disabled_brain_tells_nothing_and_says_why(api: Api, hosted: Callable[..., Host]) -> None:
    brain = Brain(hosted(BRAIN_ENABLED="false"))
    assert brain.start(Event()) == [] and brain.prompt(Event()) == []
    assert "BRAIN_ENABLED is false" in brain.status(Event())["faults"][0]


@pytest.mark.feature("connector-public-settings")
def test_public_settings_preserve_client_defaults_and_environment(
    hosted: Callable[..., Host],
) -> None:
    brain = Brain(hosted(BRAIN_CHANNEL="project", BRAIN_WRITER_MAX_MARKERS="9"))
    settings = brain.settings()
    assert settings["BRAIN_CHANNEL"] == "project"
    assert settings["BRAIN_WRITER_MAX_MARKERS"] == 9
    assert settings["BRAIN_HTTP_TIMEOUT"] == 3.0
    assert settings["BRAIN_ENABLED"] is True
    assert settings["BRAIN_WRITER_ENABLED"] is True
    assert "BRAIN_HTTP_TOKEN" not in settings
    assert "bearer-of-the-test" not in json.dumps(settings)


@pytest.mark.feature("connector-public-settings")
def test_public_reload_reads_changed_client_settings(hosted: Callable[..., Host]) -> None:
    host = hosted(BRAIN_CHANNEL="before")
    brain = Brain(host)
    assert brain.settings()["BRAIN_CHANNEL"] == "before"
    assert brain.reload_settings()["reloaded"] is False
    host.env["BRAIN_CHANNEL"] = "after"
    reloaded = brain.reload_settings(force=True)
    assert reloaded["reloaded"] is True
    assert brain.settings()["BRAIN_CHANNEL"] == "after"
    host.env["BRAIN_HTTP_TOKEN"] = "rotated-bearer-of-the-test"
    assert brain.reload_settings()["reloaded"] is True
    assert "rotated-bearer-of-the-test" not in json.dumps(brain.settings())


@pytest.mark.feature("connector-public-settings")
def test_public_settings_preserve_only_the_managed_legacy_fallback(tmp_path: Path) -> None:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    legacy = hooks / "agentibrain.env"
    legacy.write_text("BRAIN_CHANNEL=unmanaged\n")
    own = tmp_path / "brain"
    env = {"AGENTIHOOKS_HOME": str(hooks), "AGENTIBRAIN_HOME": str(own)}
    brain = Brain(Host(env))
    assert brain.settings()["BRAIN_CHANNEL"] == "brain"
    legacy.write_text(
        "# Managed by `agentibrain install`\nBRAIN_CHANNEL=legacy\nPOSTGRES_USER=excluded\n"
    )
    settings = brain.settings()
    assert settings["BRAIN_CHANNEL"] == "legacy"
    assert "POSTGRES_USER" not in settings
    own.mkdir()
    (own / ".env").write_text("BRAIN_CHANNEL=canonical\n")
    assert brain.reload_settings(force=True)["BRAIN_CHANNEL"] == "canonical"
    env["BRAIN_CHANNEL"] = "process"
    assert brain.settings()["BRAIN_CHANNEL"] == "process"


@pytest.mark.feature("connector-public-settings")
def test_public_settings_do_not_reopen_a_refused_brain_file(
    hosted: Callable[..., Host], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from agentibrain import hooks_env

    opened = Mock(side_effect=AssertionError("a refused session must not read the file"))
    monkeypatch.setattr(hooks_env, "_parse_brain_env", opened)
    settings = Brain(
        hosted(
            AGENTIHOOKS_SWARM_BRAIN='{"status": "refused"}',
            BRAIN_URL="",
            BRAIN_HTTP_TOKEN="",
            BRAIN_SOURCE_TYPE="none",
        )
    ).settings()
    assert settings["BRAIN_ENABLED"] is False
    opened.assert_not_called()


@pytest.mark.feature("connector-public-settings")
def test_both_connector_names_select_the_same_factory() -> None:
    from importlib.metadata import entry_points

    points = {point.name: point.value for point in entry_points(group="agentihooks.connectors")}
    assert points["agentibrain"] == points["brain"] == "agentibrain.connector.entry:brain"


@pytest.mark.feature("connector-public-settings")
def test_writer_request_keeps_authentication_in_connector(
    hosted: Callable[..., Host], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from agentibrain.connector import source

    opened = MagicMock()
    opened.return_value.__enter__.return_value.read.return_value = b'{"accepted": true}'
    monkeypatch.setattr(source, "urlopen", opened)
    brain = Brain(hosted())
    settings = brain.settings()
    assert settings["BRAIN_HTTP_TOKEN_ENV"] == "BRAIN_HTTP_TOKEN"
    assert settings["BRAIN_HTTP_TOKEN_SET"] is True
    assert "BRAIN_HTTP_TOKEN" not in settings
    answer = brain.request(
        "POST", "/marker", body={"kind": "lesson"}, extra_headers={"Idempotency-Key": "one"}
    )
    assert answer == {"accepted": True}
    request = opened.call_args.args[0]
    assert request.method == "POST"
    assert request.headers["Authorization"] == "Bearer bearer-of-the-test"
    assert request.headers["Idempotency-key"] == "one"
    assert json.loads(request.data) == {"kind": "lesson"}


@pytest.mark.feature("connector-public-settings")
def test_writer_request_preserves_refusal_status_and_network_failure(
    hosted: Callable[..., Host], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock
    from urllib.error import HTTPError, URLError

    from agentibrain.connector import source

    opened = Mock(side_effect=HTTPError("http://test.invalid/marker", 403, "refused", None, None))
    monkeypatch.setattr(source, "urlopen", opened)
    own = hosted()
    logged = Mock()
    monkeypatch.setattr(own, "log", logged, raising=False)
    brain = Brain(own)
    assert brain.request("POST", "/marker", body={}) is None
    assert brain.request("POST", "/marker", body={}, surface_http_errors=True) == {
        "__http_status__": 403
    }
    opened.side_effect = URLError("unavailable bearer-of-the-test")
    assert brain.request("POST", "/marker", body={}) is None
    logged.assert_any_call(
        "brain_http: url error",
        {
            "method": "POST",
            "url": own.env["BRAIN_URL"] + "/marker",
            "error": "unavailable [redacted]",
        },
    )
    assert "bearer-of-the-test" not in repr(logged.call_args_list)
