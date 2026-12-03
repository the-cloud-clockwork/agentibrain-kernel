from __future__ import annotations

import time

import markers

PROVENANCE_ATTRS = (
    'marker_id="mk-20a66c60eed872e2e574a57dca6e2d01" brain="swarm" '
    'project_id="github.com/the-cloud-clockwork/agentihooks" project="agentihooks" '
    'repo="agentihooks" cwd="/home/iamroot/dev/tcc-ecosystem/agentihooks" '
    'remote="the-cloud-clockwork/agentihooks" branch="dev" '
    'session_id="3d9718a7-6e5c-43e1-8620-8d0527832c7f" swarm="rig-grade-swarm" '
    'task="master" lane="master" attribution="scoped"'
)


def _lesson_log_body(entries: int) -> str:
    lesson = "The CI lab sources are the November report in the workbench folder. " * 10
    return "\n".join(
        f"## 2026-12-02T02:{i:02d}:24+00:00 — agent — `3d9718a7` "
        f"<!-- @provenance {PROVENANCE_ATTRS} -->\n\n{lesson}\n"
        for i in range(entries)
    )


def _shape(found: list[markers.Marker]) -> list[tuple[str, dict, str, int, int, bool]]:
    return [(m.type, m.attrs, m.content, m.line_start, m.line_end, m.is_block) for m in found]


def test_lesson_log_provenance_comments_parse_in_linear_time() -> None:
    body = _lesson_log_body(20)
    started = time.process_time()
    found = markers.find_markers(body)
    elapsed = time.process_time() - started
    assert [m.type for m in found] == ["provenance"] * 20
    assert elapsed < 1.0, f"find_markers took {elapsed:.2f}s on a 20 entry lesson log"


def test_provenance_comment_parses_every_attribute() -> None:
    found = markers.find_markers(_lesson_log_body(1))
    assert len(found) == 1
    assert found[0].is_block is False
    assert found[0].attrs["cwd"] == "/home/iamroot/dev/tcc-ecosystem/agentihooks"
    assert found[0].attrs["attribution"] == "scoped"
    assert len(found[0].attrs) == 13


def test_malformed_quoted_value_is_not_a_marker() -> None:
    for text in (
        '<!-- @x k="abc -->',
        '<!-- @x k="abc -->\nbody line\n<!-- @/x -->\nnote\n"  -->',
        '<!-- @x k="abc def -->\nbody line\nnote\n"  -->',
        '<!-- @x k="a-->b" -->',
        '<!-- @x k="a"b -->',
    ):
        assert markers.find_markers(text) == []


def test_block_and_inline_markers_keep_their_shape() -> None:
    text = "\n".join(
        [
            "<!-- @lesson -->",
            "body one",
            "<!-- @/lesson -->",
            "<!-- @signal severity=warning source=deploy -->restart loop<!-- @/signal -->",
            '<!-- @signal verify="kubectl get x | jq -e .a" severity=critical -->'
            "claim<!-- @/signal -->",
            "<!-- @hot heat=9 -->",
            "<!-- @hot heat=8-->",
            "<!-- @edge type=related target=`arc-1` -->",
            '<!-- @lesson a=1 b="two words" c=3 -->q<!-- @/lesson -->',
            '<!-- @x k=a"b -->',
            "<!-- @y -->text<!-- @/z -->",
        ]
    )
    assert _shape(markers.find_markers(text)) == [
        ("lesson", {}, "body one", 0, 2, True),
        ("signal", {"severity": "warning", "source": "deploy"}, "restart loop", 3, 3, True),
        (
            "signal",
            {"verify": "kubectl get x | jq -e .a", "severity": "critical"},
            "claim",
            4,
            4,
            True,
        ),
        ("hot", {"heat": "9"}, "", 5, 5, False),
        ("hot", {"heat": "8"}, "", 6, 6, False),
        ("edge", {"type": "related", "target": "`arc-1`"}, "", 7, 7, False),
        ("lesson", {"a": "1", "b": "two words", "c": "3"}, "q", 8, 8, True),
        ("x", {"k": 'a"b'}, "", 9, 9, False),
        ("y", {}, "", 10, 10, False),
    ]
