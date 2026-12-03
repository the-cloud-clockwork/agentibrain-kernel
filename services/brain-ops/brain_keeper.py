#!/usr/bin/env python3
"""Deterministic brain-keeper — vault maintenance in <5 seconds.

Replaces the Sonnet agent approach ($2.16, 9.5 min, FAILED) with
pure Python: parse frontmatter, compute heat, promote/demote files,
generate brain-feed outputs.

Usage:
    python3 brain_keeper.py --vault /vault --brain-feed /vault/brain-feed
    python3 brain_keeper.py --vault /vault --brain-feed /tmp/test --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Import sibling module
sys.path.insert(0, str(Path(__file__).parent))
import brain_verifier
import lesson_reconcile
import markers
import project_feed
import signal_resolution

# ── Heat computation ──────────────────────────────────────────────────

HEAT_MAX = 10

# Promote/demote/graduate thresholds. Empirically the heat formula tops out
# at ~5-6 for healthy active arcs; the previous hardcoded promote=7 was
# mathematically unreachable, leaving conscious/ permanently empty.
BRAIN_PROMOTE_HEAT = int(os.getenv("BRAIN_PROMOTE_HEAT", "5"))
BRAIN_DEMOTE_HEAT = int(os.getenv("BRAIN_DEMOTE_HEAT", "3"))
BRAIN_GRADUATE_HEAT = int(os.getenv("BRAIN_GRADUATE_HEAT", "1"))
BRAIN_GRADUATE_AGE_DAYS = int(os.getenv("BRAIN_GRADUATE_AGE_DAYS", "14"))

# Decay: after BRAIN_DECAY_START_DAYS, heat drops -1 per BRAIN_DECAY_INTERVAL_DAYS.
# Prevents arcs from staying hot forever when no new activity references them.
# Defaults softened — previous 2/2 burned arcs in 4 days, faster than ticks
# could promote them. 7/4 keeps an active arc hot for ~2 weeks.
BRAIN_DECAY_START_DAYS = int(os.getenv("BRAIN_DECAY_START_DAYS", "7"))
BRAIN_DECAY_INTERVAL_DAYS = max(1, int(os.getenv("BRAIN_DECAY_INTERVAL_DAYS", "4")))

# Stale signal sweep: signals whose parent arc is older than this and are not
# nuclear/critical get filtered out of signals.md. Prevents broadcast pollution
# from old stress-test debris and orphan signals.
BRAIN_STALE_SIGNAL_DAYS = int(os.getenv("BRAIN_STALE_SIGNAL_DAYS", "3"))
# Nuclear/critical signals used to skip the age sweep entirely and broadcast
# forever. They now get a longer window instead of an exemption — long enough
# that a real credential event cannot quietly lapse, short enough that a
# cancelled CI run stops shouting days later. Five days is one working week: a
# nuclear signal nobody has acted on in that time has already failed as a
# signal, and repeating it only costs every agent's attention. A signal can
# override this with `ttl_days=`, the same knob @inject blocks already honour.
BRAIN_STALE_CRITICAL_DAYS = int(os.getenv("BRAIN_STALE_CRITICAL_DAYS", "5"))
# @inject blocks ride every session for their parent arc's lifetime. Without a
# cap an April note was still being injected in July. Longer than the signal
# window because injects are standing guidance, not incidents. 0 disables.
BRAIN_STALE_INJECT_DAYS = int(os.getenv("BRAIN_STALE_INJECT_DAYS", "30"))
# Recent lessons ride every session, so the feed is capped hard on both axes.
# Between the signal window (3d, incidents) and the inject window (30d,
# standing guidance): a lesson stays useful longer than an alarm but is not
# permanent advice.
BRAIN_STALE_LESSON_DAYS = int(os.getenv("BRAIN_STALE_LESSON_DAYS", "14"))
BRAIN_LESSON_FEED_MAX = int(os.getenv("BRAIN_LESSON_FEED_MAX", "6"))
# Floor on what earns one of the injected slots. Smoke-test debris ("content",
# "codex smoke test marker") is real in the vault and was taking two of six.
# This filters the FEED only — nothing is deleted, and every lesson stays in
# the vault and searchable. A lesson too short to clear this is also too short
# to meet the marker standard ("be specific — 'fixed the bug' teaches nobody").
BRAIN_LESSON_MIN_CHARS = int(os.getenv("BRAIN_LESSON_MIN_CHARS", "40"))
# Retention for resolved tick-request records. Failures outlive successes
# because they are the diagnostic record. 0 on either disables that sweep;
# KEEP_MIN is a floor that survives any age rule, so a quiet stretch cannot
# empty the queue history.
BRAIN_TICK_COMPLETED_RETAIN_DAYS = int(os.getenv("BRAIN_TICK_COMPLETED_RETAIN_DAYS", "7"))
BRAIN_TICK_FAILED_RETAIN_DAYS = int(os.getenv("BRAIN_TICK_FAILED_RETAIN_DAYS", "30"))
BRAIN_TICK_QUEUE_KEEP_MIN = int(os.getenv("BRAIN_TICK_QUEUE_KEEP_MIN", "20"))
# Retention for signal files in amygdala/, the last directory in the vault that
# only ever grew. Generous by default because a signal is content, not a
# machine record — 90 days keeps a quarter of incident history in place, while
# a closed incident becomes history sooner. Files are archived under _backups/,
# never deleted. 0 on either disables that half of the sweep.
BRAIN_SIGNAL_RETAIN_DAYS = int(os.getenv("BRAIN_SIGNAL_RETAIN_DAYS", "90"))
BRAIN_SIGNAL_RESOLVED_RETAIN_DAYS = int(os.getenv("BRAIN_SIGNAL_RESOLVED_RETAIN_DAYS", "14"))
BRAIN_SIGNAL_KEEP_MIN = int(os.getenv("BRAIN_SIGNAL_KEEP_MIN", "25"))
# Below signals (8) and inject (9): lessons are context, not an alarm.
LESSON_FEED_PRIORITY = 7
BRAIN_STALE_SIGNAL_KEEP_SEVERITIES = {"nuclear", "critical"}


_DATE_PREFIX_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def resolve_created(doc: markers.DocumentMeta) -> tuple[datetime | None, bool]:
    """Best-effort creation date for an arc. Returns (dt, derived).

    An arc with no `created` frontmatter used to be immortal: compute_heat
    granted it no recency AND applied no decay, so a `status: active` arc
    froze at heat 2 — above BRAIN_GRADUATE_HEAT — while graduation skipped it
    outright for lacking a date. Graduation is the only drain (demotion just
    moves files already inside conscious/), so the vault could only grow.

    Fall back to the date prefix every cluster_id/filename carries
    (`2026-07-10-vector-index-…`), then to file mtime. `derived` is True when the
    date did not come from frontmatter, so the caller can backfill it.
    """
    fm = doc.frontmatter

    raw = fm.get("created", "")
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)), False
        except (ValueError, TypeError):
            pass  # malformed — fall through to derivation

    for candidate in (str(fm.get("cluster_id", "")), doc.path.name if doc.path else ""):
        m = _DATE_PREFIX_RE.search(candidate)
        if m:
            try:
                return datetime.fromisoformat(m.group(1)).replace(tzinfo=timezone.utc), True
            except ValueError:
                pass

    if doc.path is not None:
        try:
            return datetime.fromtimestamp(doc.path.stat().st_mtime, tz=timezone.utc), True
        except OSError:
            pass

    return None, False


def is_arc(doc: markers.DocumentMeta) -> bool:
    """True when the document is a work arc, not a standing region document.

    `bridge/vision.md`, `bridge/connections.md`, `weekly-synthesis.md` and
    friends live in region dirs and get scanned, but they are hand-authored
    reference docs with no `cluster_id` and no date. They were being ranked
    as arcs — surfacing on the hot-arcs feed with `?` region and `?` status,
    which is precisely the "unknown region/status" debt the tick's reasoner
    penalises every cycle. They still contribute markers; they just don't
    compete for heat.
    """
    # A lesson log is never an arc. Checked before cluster_id, because a stray
    # cluster_id on one of these must not readmit it: the date in the filename
    # is the log's date, not an arc's, and treating it as one is what let the
    # graduation step move lesson logs out of left/reference and cool them to
    # heat 0 until nothing could find them.
    if doc.path and markers.LESSON_LOG_RE.match(doc.path.name):
        return False
    fm = doc.frontmatter
    if fm.get("cluster_id"):
        return True
    return bool(doc.path and _DATE_PREFIX_RE.search(doc.path.name))


def compute_heat(
    doc: markers.DocumentMeta,
    now: datetime,
    replay_boost: int = 0,
) -> int:
    """Recompute heat from frontmatter + signals. Pure arithmetic.

    replay_boost: +1 per recent (<14d) arc that references this arc via a
    `replayed_from` edge. Rewards reproducible arcs that get re-used.
    """
    fm = doc.frontmatter
    heat = replay_boost

    # Recency. Derived from cluster_id/filename/mtime when frontmatter has no
    # `created`, so an undated arc still ages instead of freezing forever.
    created, _ = resolve_created(doc)
    if created is not None:
        age_h = (now - created).total_seconds() / 3600.0
        if age_h <= 24:
            heat += 3
        elif age_h <= 72:
            heat += 1

    # Tool volume from signals field. If signals is missing (common on
    # merged arcs and arcs predating cluster.py's signals writer), fall back
    # to source_sessions count alone — better than treating signal-less arcs
    # as zero-volume work.
    signals_str = fm.get("signals", "")
    has_signals = isinstance(signals_str, str) and "tools:" in signals_str
    if has_signals:
        try:
            tools_val = int(signals_str.split("tools:")[1].split(",")[0].split("}")[0].strip())
            heat += min(4, (tools_val // 1000) * 2)
        except (ValueError, IndexError):
            pass

    # Session count — every active session worth +1 (was: -1, capped at 3).
    # Without rich signals data the per-session contribution was the only
    # signal we had to differentiate single-session noise from real work,
    # and it under-weighted single-session arcs that are fresh and active.
    sessions = fm.get("source_sessions", [])
    if isinstance(sessions, list):
        heat += min(3, len(sessions))
    elif isinstance(sessions, str):
        heat += 1

    # Joy markers from signals
    if has_signals and "joy:" in signals_str:
        try:
            joy_val = int(signals_str.split("joy:")[1].split(",")[0].split("}")[0].strip())
            if joy_val > 0:
                heat += 1
        except (ValueError, IndexError):
            pass

    # Status bonus
    status = fm.get("status", "")
    if status == "active":
        heat += 2

    # Decay penalty: after BRAIN_DECAY_START_DAYS of age, lose 1 heat per
    # BRAIN_DECAY_INTERVAL_DAYS. Floors at 0. Replay boost already counteracts
    # this for re-used arcs. Applies to derived dates too — an arc that cannot
    # cool is an arc that never graduates.
    if created is not None:
        age_days = (now - created).days
        if age_days > BRAIN_DECAY_START_DAYS:
            decay = (age_days - BRAIN_DECAY_START_DAYS) // BRAIN_DECAY_INTERVAL_DAYS
            heat -= decay

    return max(0, min(HEAT_MAX, heat))


# ── File operations ───────────────────────────────────────────────────

HOT_ARC_BLURB_CHARS = int(os.getenv("BRAIN_HOT_ARC_BLURB_CHARS", "220"))


def _clip(text: str, limit: int) -> str:
    """Clip to `limit` on a word boundary, with an ellipsis when truncated.

    A hard slice cut summaries mid-word ("…applies to actually-traded capital
    only, not th"), which reads as corruption rather than abbreviation.
    """
    flat = " ".join(str(text or "").split()).replace("|", "-")
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    space = cut.rfind(" ")
    if space > limit * 0.6:  # don't strand a tiny fragment on a long unbroken token
        cut = cut[:space]
    return cut.rstrip(" ,;:.—-") + "…"


def write_hot_arcs_md(path: Path, arcs: list[markers.DocumentMeta]) -> None:
    """Generate brain_adapter-compatible hot-arcs.md."""
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [
        "---",
        f"id: hot-arcs-{date_str}",
        "title: Active Hot Arcs",
        "priority: 10",
        "ttl: 3600",
        "severity: info",
        "---",
        "",
        f"## Hot Arcs — {date_str}",
        "",
        "| Arc ID | Heat | Region | Status | What it is |",
        "|---|---|---|---|---|",
    ]
    for arc in arcs:
        fm = arc.frontmatter
        cid = fm.get("cluster_id", arc.path.stem if arc.path else "?")
        # Prefer the synthesized summary; fall back to the scraped title.
        # Titles come from the operator's first message (cluster.py) and are
        # frequently meaningless ("hey", tool boilerplate) — the summary is the
        # field that makes this table worth its tokens.
        blurb = _clip(fm.get("summary") or fm.get("title") or cid, HOT_ARC_BLURB_CHARS)
        heat = fm.get("heat", "?")
        region = fm.get("region", "?")
        status = fm.get("status", "?")
        # Bare cluster_id, NOT an [[Obsidian wikilink]] — this cell is copied
        # verbatim into brain_get_arc(cluster_id) and brackets 404 against it.
        lines.append(f"| {cid} | {heat} | {region} | {status} | {blurb} |")
    lines.extend(
        [
            "",
            "These are the operator's active work threads, hottest first. To go deeper:",
            "`brain_get_arc(cluster_id)` for one arc in full · "
            "`brain_search_arcs(query)` to find related past work · "
            "`kb_search(query)` for the wider vault.",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def write_signals_feed(
    path: Path,
    signals_list: list[markers.Marker],
    now: datetime | None = None,
) -> dict:
    """Generate signals.md from collected @signal markers.

    Returns stats dict: {written, tombstoned_stale, tombstoned_cleared, tombstoned_mitigated}.
    Each signal may have attr `_parent_arc_created` set by the collector;
    if the parent arc is older than BRAIN_STALE_SIGNAL_DAYS and severity is
    not in {nuclear, critical}, the signal is tombstoned (filtered out).
    Signals with attr `_mitigated=true` are tombstoned regardless of severity
    (a mitigation arc declares `mitigates: <source>` and is resolved/graduated).
    """
    now = now or datetime.now(timezone.utc)
    stats = {
        "written": 0,
        "tombstoned_stale": 0,
        "tombstoned_cleared": 0,
        "tombstoned_mitigated": 0,
        "tombstoned_resolved": 0,
    }

    if not signals_list:
        path.write_text(
            "---\nid: signals\ntitle: Active Signals\npriority: 8\nttl: 3600\nseverity: warning\n---\n\nNo active signals.\n"
        )
        return stats

    date_str = now.strftime("%Y-%m-%d")
    lines = [
        "---",
        "id: signals",
        "title: Active Signals",
        "priority: 8",
        "ttl: 3600",
        "severity: warning",
        "---",
        "",
        f"## Signals — {date_str}",
        "",
    ]
    for sig in signals_list:
        # Case-folded: the severity is free text a marker author typed, and a
        # capitalised `Nuclear` silently fell into the short window because the
        # protected set is matched exactly. A credential alert quietly losing
        # two days of life to a shift key is not an acceptable failure mode.
        sev = sig.attr("severity", "info").strip().lower()
        src = sig.attr("source", "unknown")
        content_line = sig.content.splitlines()[0] if sig.content else "(empty)"

        # Tombstone: skip resolved signals that have been cleared
        if sev == "resolved" and "(CLEARED:" in content_line:
            stats["tombstoned_cleared"] += 1
            continue

        # Mitigation tombstone: any signal whose source has been mitigated by
        # a resolved/graduated arc (`mitigates: <source>`). Closes nuclear/critical
        # signals — the only way they exit the broadcast besides operator action.
        if sig.attr("_mitigated", "") == "true":
            stats["tombstoned_mitigated"] += 1
            continue

        # Resolution tombstone: something in the vault named this incident's
        # own identifier and declared it resolved. Evidence beats the timer —
        # a deploy failure fixed in one minute should not keep broadcasting
        # nuclear for five days because that is when its window happens to end.
        if sig.attr("_resolved", "") == "true":
            stats["tombstoned_resolved"] += 1
            continue

        # Stale sweep. Protected severities get a longer window, not an
        # exemption. Exempting them meant a nuclear signal broadcast forever
        # unless an agent performed one of two exact rituals, and in practice
        # that never happened: a cancelled CI run from 2026-08-05 was still
        # firing six days later, and forty vault files had accumulated
        # complaining about it — the brain raising alarm about its own
        # inability to clear alarm. An alert nobody has acted on in a week is
        # not made more actionable by broadcasting it in week two.
        max_age = (
            BRAIN_STALE_CRITICAL_DAYS
            if sev in BRAIN_STALE_SIGNAL_KEEP_SEVERITIES
            else BRAIN_STALE_SIGNAL_DAYS
        )
        # A signal whose verify command just re-confirmed the claim is a live
        # re-observation, not an old record. The age sweep exists to retire
        # claims nobody can confirm; this one was confirmed seconds ago.
        if sig.attr("_still_true", "") == "true":
            lines.append(f"- **[{sev}]** ({src}) {content_line}")
            stats["written"] += 1
            continue

        # Per-signal override, same knob @inject blocks already honour.
        raw_ttl = sig.attr("ttl_days", "")
        if raw_ttl:
            try:
                max_age = int(raw_ttl)
            except (ValueError, TypeError):
                # Silently reverting to the default hides a typo'd override,
                # and the operator only finds out when a signal expires early.
                print(
                    f"WARN: signal ({src}) has unparseable ttl_days={raw_ttl!r}; "
                    f"using the {sev} default of {max_age}d"
                )
        parent_created = sig.attr("_parent_arc_created", "")
        if parent_created:
            try:
                pc = datetime.fromisoformat(parent_created.replace("Z", "+00:00"))
                if pc.tzinfo is None:
                    pc = pc.replace(tzinfo=timezone.utc)
                if pc < now - timedelta(days=max_age):
                    stats["tombstoned_stale"] += 1
                    continue
            except (ValueError, TypeError):
                pass

        lines.append(f"- **[{sev}]** ({src}) {content_line}")
        stats["written"] += 1

    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return stats


_INJECT_DEAD_STATUSES = frozenset({"resolved", "graduated", "merged", "complete"})
# Statuses that already say the arc is finished. Graduation may move such an
# arc but must not relabel it — `resolved` in particular is load-bearing
# evidence that an incident was closed, and overwriting it throws that away.
_TERMINAL_ARC_STATUSES = frozenset({"resolved", "merged", "complete"})


def _inject_is_live(inj: markers.Marker, now: datetime) -> bool:
    """An @inject block is live while its parent arc is live.

    Two independent kill switches, mirroring the staleness sweep signals get:
    a dead parent status, or age beyond BRAIN_STALE_INJECT_DAYS. An explicit
    `ttl_days=` attribute on the marker overrides the global age cap.
    """
    if inj.attr("_parent_arc_status", "") in _INJECT_DEAD_STATUSES:
        return False

    try:
        max_age = int(inj.attr("ttl_days", "") or BRAIN_STALE_INJECT_DAYS)
    except (TypeError, ValueError):
        max_age = BRAIN_STALE_INJECT_DAYS
    if max_age <= 0:
        return True  # 0/negative disables the age cap

    created = (inj.attr("_parent_arc_created", "") or "").strip()
    if not created:
        return True  # undated standing docs are not aged out
    try:
        created_dt = datetime.strptime(created[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return (now - created_dt).days <= max_age


def write_lessons_feed(path: Path, vault_root: Path, now: datetime | None = None) -> dict:
    """Generate lessons.md from the most recent lesson-log entries.

    Returns stats dict: {scanned_files, entries_found, written, tombstoned_stale}.

    Source is the `left/reference/lessons-*.md` logs, not the @lesson markers
    collected from arc bodies. The two are disjoint populations: arc lessons
    are written by cluster synthesis and carry only their parent arc's
    `created`, while these logs carry a real per-entry ISO timestamp in every
    `##` header — and "most recent" is meaningless without one. Arc lessons
    stay reachable through their arcs.

    `id: lessons` contains neither "hot" nor "inject", so brain-api's
    feed_payload() buckets it as a generic entry and the agentihooks adapter
    picks it up with no change on its side.
    """
    now = now or datetime.now(timezone.utc)
    stats = {
        "scanned_files": 0,
        "entries_found": 0,
        "written": 0,
        "tombstoned_stale": 0,
        "skipped_thin": 0,
    }
    header = (
        "---\nid: lessons\ntitle: Recent Lessons\n"
        f"priority: {LESSON_FEED_PRIORITY}\nttl: 3600\nseverity: info\n---\n"
    )

    lessons_dir = vault_root / "left" / "reference"
    entries: list[tuple[str, str]] = []
    if lessons_dir.is_dir():
        for log_path in sorted(lessons_dir.glob("lessons-*.md")):
            if not markers.LESSON_LOG_RE.match(log_path.name):
                continue
            stats["scanned_files"] += 1
            try:
                text = log_path.read_text(encoding="utf-8")
            except OSError:
                continue
            for entry in lesson_reconcile.split_entries(text):
                stats["entries_found"] += 1
                if len(entry[1].strip()) < BRAIN_LESSON_MIN_CHARS:
                    stats["skipped_thin"] += 1
                    continue
                entries.append(entry)

    cutoff = now - timedelta(days=BRAIN_STALE_LESSON_DAYS)
    # Carry the parsed datetime so ordering is chronological. Sorting the raw
    # ISO strings only agrees with time while every header shares one offset —
    # true today because brain-api normalizes to UTC before writing, but a
    # hand-edited entry or a future producer in another zone would silently
    # reorder "most recent" with no error.
    fresh: list[tuple[datetime, str, str]] = []
    for entry_header, body in entries:
        ts = lesson_reconcile.entry_sort_key(entry_header)
        try:
            entry_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if entry_dt.tzinfo is None:
                entry_dt = entry_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            # An unparseable timestamp cannot be aged out, so keep it rather
            # than silently dropping a lesson on a formatting technicality.
            fresh.append((now, entry_header, body))
            continue
        if entry_dt < cutoff:
            stats["tombstoned_stale"] += 1
            continue
        fresh.append((entry_dt, entry_header, body))

    if not fresh:
        path.write_text(header + "\nNo recent lessons.\n", encoding="utf-8")
        return stats

    fresh.sort(key=lambda e: e[0], reverse=True)
    top = fresh[:BRAIN_LESSON_FEED_MAX]

    lines = [header]
    for entry_dt, _entry_header, body in top:
        lines.append(f"\n- **[{entry_dt.date().isoformat()}]** {body.strip()}\n")
    path.write_text("".join(lines), encoding="utf-8")
    stats["written"] = len(top)
    return stats


def write_knowledge_feeds(
    brain_feed_dir: Path, vault_root: Path, arcs: list[markers.DocumentMeta], now: datetime
) -> dict:
    """Write lessons.md and every project's own feed snapshot; return the lesson stats."""
    lesson_stats = write_lessons_feed(brain_feed_dir / "lessons.md", vault_root, now=now)
    project_feed.write_snapshots(
        brain_feed_dir,
        project_feed.build_snapshots(arcs, vault_root, now),
        project_feed.fleet_warnings(arcs, now, vault_root),
    )
    return lesson_stats


def write_inject_feed(path: Path, injects: list[markers.Marker]) -> None:
    """Generate inject.md from collected @inject markers. Deduplicates by content hash."""
    now = datetime.now(timezone.utc)
    injects = [i for i in injects if _inject_is_live(i, now)]
    if not injects:
        path.write_text(
            "---\nid: inject\ntitle: Brain Inject\npriority: 9\nttl: 3600\nseverity: info\n---\n\nNo inject blocks.\n"
        )
        return
    lines = [
        "---",
        "id: inject",
        "title: Brain Inject",
        "priority: 9",
        "ttl: 3600",
        "severity: info",
        "---",
        "",
    ]
    seen: set[str] = set()
    for inj in injects:
        content_hash = hashlib.sha256(inj.content.strip().encode("utf-8")).hexdigest()[:16]
        if content_hash in seen:
            continue
        seen.add(content_hash)
        target = inj.attr("target", "all")
        lines.append(f"**[{target}]** {inj.content.strip()}")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def update_dashboard(date_dir: Path, arcs: list[markers.DocumentMeta]) -> None:
    """Update _dashboard.md in a date directory."""
    date_str = date_dir.name
    hot = sorted(arcs, key=lambda a: int(a.frontmatter.get("heat", 0)), reverse=True)
    lines = [
        f"# Cluster Dashboard — {date_str}",
        "",
        "| Arc | Heat | Region | Status | Title |",
        "|---|---|---|---|---|",
    ]
    for arc in hot:
        fm = arc.frontmatter
        cid = fm.get("cluster_id", arc.path.stem if arc.path else "?")
        lines.append(
            f"| [[{cid}]] | {fm.get('heat', '?')} | {fm.get('region', '?')} "
            f"| {fm.get('status', '?')} | {fm.get('title', cid)} |"
        )
    lines.append("")
    (date_dir / "_dashboard.md").write_text("\n".join(lines), encoding="utf-8")


# ── Main tick ─────────────────────────────────────────────────────────

REGION_DIRS = ("bridge", "left", "right", "frontal-lobe", "pineal", "amygdala")

TAG_REGION_MAP = {
    "architecture": "left",
    "infrastructure": "left",
    "deployment": "left",
    "code": "left",
    "bug": "left",
    "fix": "left",
    "ci": "left",
    "database": "left",
    "api": "left",
    "security": "left",
    "research": "left/research",
    "incident": "left/incidents",
    "decision": "left/decisions",
    "reference": "left/reference",
    "idea": "right/ideas",
    "strategy": "right/strategy",
    "creative": "right/creative",
    "vision": "right",
    "risk": "right/risk",
    "life": "right/life",
    "brain-system": "bridge",
    "cross-cutting": "bridge",
}
INBOX_DEFAULT_REGION = "left"


# A day count large enough to overflow timedelta aborts the sweep, and the
# sweep runs before every other phase of the tick. Clamped rather than trusted.
_MAX_RETAIN_DAYS = 36500


def _resolution_time(path: Path) -> float:
    """When a queue record reached its terminal state, as an epoch float.

    Not mtime alone. The drain resolves a request by `mv`-ing it out of
    `requested/`, and rename(2) on one filesystem preserves mtime — so a job
    that sat in the queue for weeks before completing inherits its *enqueue*
    time and is swept seconds after it finally resolves. That deletes exactly
    the records worth keeping: the ones that took long enough to be
    interesting. rename does update ctime, so the later of the two is the
    moment the record stopped changing.

    A restored vault (`cp -a` preserves mtime, sets a fresh ctime) reads as
    recent under this rule and is retained rather than purged — the safe
    direction for a function that deletes.
    """
    st = path.stat()
    return max(st.st_mtime, st.st_ctime)


def sweep_tick_queue(brain_feed_dir: Path, dry_run: bool = False) -> dict:
    """Age out resolved tick-request records.

    `requested/` drains itself; `completed/` and `failed/` only ever grow. That
    costs three ways: GET /tick/{job_id} linearly scans all three directories on
    every status poll, the failed pile reads as an active fault to anyone who
    looks (the 59 sitting here were all queued and abandoned on one day three
    months ago), and nothing ever reclaims the space.

    Failures are kept far longer than successes — they are the diagnostic
    record, and their value is exactly that they outlive the incident. A
    floor of the most recent few is kept in both regardless of age, so a quiet
    fortnight cannot erase the queue's history entirely.

    `requested/` is never touched: a pending request is live state, and its
    age means the drain is behind, not that the record is stale.
    """
    stats = {"completed_removed": 0, "failed_removed": 0, "errors": 0}
    now = datetime.now(timezone.utc)
    keep_min = max(0, BRAIN_TICK_QUEUE_KEEP_MIN)
    targets = (
        ("completed", BRAIN_TICK_COMPLETED_RETAIN_DAYS, "completed_removed"),
        ("failed", BRAIN_TICK_FAILED_RETAIN_DAYS, "failed_removed"),
    )
    for name, retain_days, stat_key in targets:
        d = brain_feed_dir / "ticks" / name
        if not d.is_dir() or retain_days <= 0:
            continue
        # Clamped because timedelta overflows on a large enough day count, and
        # this runs before every other phase — a single fat-fingered env value
        # (days confused for seconds) would otherwise abort every tick forever.
        retain_days = min(retain_days, _MAX_RETAIN_DAYS)
        try:
            records = sorted(d.glob("*.json"), key=_resolution_time, reverse=True)
            cutoff = now - timedelta(days=retain_days)
        except (OSError, ValueError, OverflowError):
            stats["errors"] += 1
            continue
        # Newest BRAIN_TICK_QUEUE_KEEP_MIN are exempt from the age rule.
        for path in records[keep_min:]:
            try:
                if datetime.fromtimestamp(_resolution_time(path), tz=timezone.utc) >= cutoff:
                    continue
                if not dry_run:
                    path.unlink()
                stats[stat_key] += 1
            except (OSError, ValueError, OverflowError):
                stats["errors"] += 1
    return stats


def sweep_signal_files(
    vault_root: Path,
    closed_incidents: set[str] | None = None,
    dry_run: bool = False,
) -> dict:
    """Archive signal files that have outlived their usefulness.

    `amygdala/` was the last unbounded directory in the vault: 85 files, the
    oldest 125 days, nothing ever removing one. It grows at the rate alarms are
    *emitted*, which is faster than the rate incidents happen — one CI failure
    left seven files behind. Every one of them is re-read on every tick and
    walked by every region scan.

    Archived, never deleted. A signal is content: it records that something
    caught fire and, often, what was done about it. The tick queue holds
    machine records and can be purged outright; this cannot, so files move to
    `_backups/amygdala/<YYYY-MM>/` where the scan does not reach them and an
    operator still can.

    A closed signal ages out faster than an open one, on the same reasoning the
    feed uses: once an incident has an answer, the file is history rather than
    an alarm. `README.md` and dot-files are left alone — they are the
    directory's own furniture, not signals.
    """
    stats = {"archived_resolved": 0, "archived_stale": 0, "errors": 0}
    amygdala = vault_root / "amygdala"
    if not amygdala.is_dir():
        return stats
    if BRAIN_SIGNAL_RETAIN_DAYS <= 0 and BRAIN_SIGNAL_RESOLVED_RETAIN_DAYS <= 0:
        return stats

    closed = closed_incidents or set()
    now = datetime.now(timezone.utc)
    keep_min = max(0, BRAIN_SIGNAL_KEEP_MIN)
    open_days = min(max(0, BRAIN_SIGNAL_RETAIN_DAYS), _MAX_RETAIN_DAYS)
    resolved_days = min(max(0, BRAIN_SIGNAL_RESOLVED_RETAIN_DAYS), _MAX_RETAIN_DAYS)

    try:
        files = [
            p
            for p in amygdala.glob("*.md")
            if p.is_file() and p.name != "README.md" and not p.name.startswith(".")
        ]
        files.sort(key=lambda p: (_resolution_time(p), p.name), reverse=True)
    except (OSError, ValueError, OverflowError):
        stats["errors"] += 1
        return stats

    # The newest few survive any age rule, so a quiet stretch cannot empty the
    # directory and leave an operator with no recent alarm history at all.
    for path in files[keep_min:]:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            stats["errors"] += 1
            continue
        fm, body = markers.parse_frontmatter(text)
        severity = str(fm.get("severity", "")).strip().lower()

        # The shorter window belongs to the ANSWERED ALARM, never to the answer.
        #
        # A closing document is the vault's only record that an incident was
        # resolved, and `closed_incidents` is rebuilt from scratch on every tick
        # from whatever is still scanned. Archive the closer and that key is
        # simply gone — so a late or duplicate emission of the same alarm, which
        # this directory's own history shows is routine (one CI failure left
        # seven files), arrives to find nothing that closes it and broadcasts
        # nuclear for a condition the vault had already answered. The age sweep
        # does not catch it either: that measures the ALARM's age, and the
        # late-arriving copy is brand new.
        #
        # An earlier guard floored the resolved window above the alarm window,
        # which only helped when alarm and answer were created close together —
        # the case that was never the problem. Closers are cheap: one per
        # incident, against one per re-emission. They keep the long window.
        is_closer = severity == "resolved"
        is_answered_alarm = not is_closer and signal_resolution.is_resolved(body, closed)
        retain = resolved_days if is_answered_alarm else open_days
        if retain <= 0:
            continue

        created = fm.get("created", "")
        try:
            if created:
                when = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
            else:
                when = datetime.fromtimestamp(_resolution_time(path), tz=timezone.utc)
            if when >= now - timedelta(days=retain):
                continue
        except (OSError, ValueError, TypeError, OverflowError):
            stats["errors"] += 1
            continue

        stat_key = "archived_resolved" if is_answered_alarm else "archived_stale"
        if dry_run:
            stats[stat_key] += 1
            continue
        try:
            dest_dir = vault_root / "_backups" / "amygdala" / when.strftime("%Y-%m")
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / path.name
            # Two signals can share a name across archive runs only if one was
            # restored; never overwrite the earlier copy.
            n = 1
            while dest.exists():
                dest = dest_dir / f"{path.stem}.{n}{path.suffix}"
                n += 1
            shutil.move(str(path), str(dest))
            stats[stat_key] += 1
        except (OSError, shutil.Error):
            stats["errors"] += 1
    return stats


def drain_inbox(vault_root: Path, dry_run: bool = False) -> dict:
    """Move notes from raw/inbox/ to appropriate region dirs based on tags."""
    inbox = vault_root / "raw" / "inbox"
    if not inbox.is_dir():
        return {"drained": 0, "skipped": 0}

    stats = {"drained": 0, "skipped": 0, "errors": 0}
    for md in sorted(inbox.glob("*.md")):
        try:
            doc = markers.extract_all(md)
        except Exception as e:
            print(f"WARN: inbox parse failed {md.name}: {e}", file=sys.stderr)
            stats["errors"] += 1
            continue

        tags = doc.frontmatter.get("tags", [])
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]

        region = INBOX_DEFAULT_REGION
        for tag in tags:
            tag_lower = tag.lower().strip()
            if tag_lower in TAG_REGION_MAP:
                region = TAG_REGION_MAP[tag_lower]
                break

        region_label = {"left": "left-hemisphere", "right": "right-hemisphere"}.get(
            region.split("/")[0], region.split("/")[0]
        )
        target_dir = vault_root / region
        if not dry_run:
            target_dir.mkdir(parents=True, exist_ok=True)
            dest = target_dir / md.name
            if dest.exists():
                dest = (
                    target_dir
                    / f"{md.stem}-{datetime.now(timezone.utc).strftime('%H%M%S')}{md.suffix}"
                )
            _update_frontmatter_field(md, "region", region_label)
            if not doc.frontmatter.get("status"):
                _update_frontmatter_field(md, "status", "active")
            shutil.move(str(md), str(dest))
        stats["drained"] += 1
        print(f"INBOX: {md.name} → {region}/")
    return stats


def tick(
    vault_root: Path,
    brain_feed_dir: Path,
    dry_run: bool = False,
    quick_refresh: bool = False,
    marker_cache: dict[str, list[markers.Marker]] | None = None,
) -> dict:
    """One maintenance tick. Pure deterministic. Returns stats.

    quick_refresh=True skips heat recomputation, promote/demote, and dashboards.
    Only scans arcs and regenerates brain-feed files. Target: <5ms.
    marker_cache, when given, keeps the markers of every scanned body for later
    scans in the same run.
    """
    now = datetime.now(timezone.utc)
    clusters_dir = vault_root / "clusters"
    conscious = vault_root / "frontal-lobe" / "conscious"
    unconscious = vault_root / "frontal-lobe" / "unconscious"

    # Phase 0: drain raw/inbox/ → region dirs before scanning arcs
    inbox_stats = drain_inbox(vault_root, dry_run=dry_run)

    # Phase 0b: heal lesson logs the old is_arc() bug scattered across regions.
    # Must precede the scan below — it merges and removes files the scan is
    # about to read, and it is what lets write_lessons_feed assume one log per
    # date at one path. A clean vault makes this a no-op.
    lesson_stats = lesson_reconcile.reconcile_lessons(vault_root, dry_run=dry_run)

    # Phase 0c: age out resolved tick records so the queue dirs stay bounded.
    queue_stats = sweep_tick_queue(brain_feed_dir, dry_run=dry_run)

    # 1. Scan all arc files — region dirs first, then clusters/
    arcs: list[markers.DocumentMeta] = []
    arcs_by_date: dict[str, list[markers.DocumentMeta]] = {}
    seen_ids: set[str] = set()

    def _scan_and_collect(directory: Path, recurse: bool = False):
        """Scan .md files, parse, collect into arcs list. Deduplicates by stem.

        Dir-bucketed merged_stems so a `.merged.md` in subdir X only
        suppresses the raw counterpart in subdir X — never across
        siblings when recurse=True.
        """
        if not directory.is_dir():
            return
        pattern = "**/*.md" if recurse else "*.md"
        files = list(sorted(directory.glob(pattern)))
        merged_stems_by_dir: dict[Path, set[str]] = {}
        for f in files:
            if f.name.endswith(".merged.md"):
                merged_stems_by_dir.setdefault(f.parent, set()).add(
                    markers.canonical_arc_id(f.name)
                )
        for md_file in files:
            if md_file.name.startswith("_"):
                continue
            # canonical_arc_id folds the whole .merged.merged…md chain to one
            # id, so the raw counterpart is suppressed and a runaway chain
            # dedups to a single arc. str.replace stripped only one level.
            if not md_file.name.endswith(".merged.md") and markers.canonical_arc_id(
                md_file.name
            ) in merged_stems_by_dir.get(md_file.parent, set()):
                continue
            arc_id = markers.canonical_arc_id(md_file.name)
            if arc_id in seen_ids:
                continue
            seen_ids.add(arc_id)
            try:
                doc = markers.extract_all(md_file, marker_cache)
                arcs.append(doc)
            except Exception as e:
                print(f"WARN: failed to parse {md_file}: {e}", file=sys.stderr)

    # Region dirs (authoritative — promoted/graduated arcs)
    for region in REGION_DIRS:
        _scan_and_collect(vault_root / region, recurse=True)

    # Clusters dir (date-bucketed raw arcs — only if not already seen in a region)
    if clusters_dir.is_dir():
        for date_dir in sorted(clusters_dir.iterdir()):
            if not date_dir.is_dir():
                continue
            before = len(arcs)
            _scan_and_collect(date_dir)
            arcs_by_date[date_dir.name] = arcs[before:]

    # 2a. Build replay-edge boost map: count recent (<14d) arcs referencing
    #     each arc via `replayed_from`. Used by compute_heat below.
    replay_boost_map: dict[str, int] = {}
    if not quick_refresh:
        cutoff = now - timedelta(days=14)
        for arc in arcs:
            referenced = arc.frontmatter.get("replayed_from", "")
            if not referenced:
                continue
            created_str = arc.frontmatter.get("created", "")
            if created_str:
                try:
                    c = datetime.fromisoformat(created_str.replace("Z", "+00:00"))
                    if c.tzinfo is None:
                        c = c.replace(tzinfo=timezone.utc)
                    if c < cutoff:
                        continue
                except (ValueError, TypeError):
                    pass
            replay_boost_map[referenced] = replay_boost_map.get(referenced, 0) + 1

    # 1b. Build the resolved-incident index, BEFORE any phase mutates an arc.
    #     Where `mitigates:` closes signals by *source*, this closes them by the
    #     identifier the incident carries in its own text — a run id or a commit
    #     SHA. Two documents naming the same run id are talking about the same
    #     event, and if one declares it resolved, the alarm has an answer and
    #     should stop firing rather than wait out a five-day timer.
    #
    #     Position is load-bearing. Computed after graduation, this read
    #     `status` values graduation had already rewritten, so a resolution that
    #     happened to be old enough to graduate was discarded before it was ever
    #     applied. Graduation no longer clobbers a terminal status either; both
    #     guards, because the ordering is the kind of thing a later edit moves.
    closed_incidents = signal_resolution.resolved_keys(
        arcs, [sig for arc in arcs for sig in arc.signals]
    )

    # 2. Recompute heat (skipped in quick_refresh)
    heat_changes = 0
    created_backfilled = 0
    if not quick_refresh:
        for arc in arcs:
            # Persist a derived creation date once, so the arc carries real age
            # metadata from here on and every consumer (decay, graduation, the
            # reasoner's "unknown metadata" complaint) sees a dated arc.
            derived_dt, was_derived = resolve_created(arc)
            if was_derived and derived_dt is not None and is_arc(arc):
                stamp = derived_dt.strftime("%Y-%m-%d")
                arc.frontmatter["created"] = stamp
                created_backfilled += 1
                if not dry_run and arc.path:
                    _update_frontmatter_field(arc.path, "created", stamp)

            # A lesson log carries no heat. Stamping one would also fight the
            # reconcile pass, which rewrites these files to a fixed frontmatter
            # block: the tick would add `heat:`, the next reconcile would strip
            # it, and both would rewrite the file forever.
            if not is_arc(arc):
                continue

            cid = arc.frontmatter.get("cluster_id", "")
            boost = replay_boost_map.get(cid, 0)
            old_heat = arc.frontmatter.get("heat", "0")
            new_heat = compute_heat(arc, now, replay_boost=boost)
            if str(new_heat) != str(old_heat):
                arc.frontmatter["heat"] = str(new_heat)
                heat_changes += 1
                if not dry_run and arc.path:
                    _update_frontmatter_heat(arc.path, new_heat)

    # 3. Promote/demote (skipped in quick_refresh)
    promotions = 0
    demotions = 0
    if not quick_refresh:
        for arc in arcs:
            heat = int(arc.frontmatter.get("heat", 0))
            if arc.path is None:
                continue
            # Lesson logs are not arcs and must not ride the heat ladder. This
            # step copies rather than moves, so a promoted log left a second
            # copy in conscious/ that Phase 0b then reclaimed as a stray and
            # deleted — and promotion recreated it on the next tick. A ping-pong
            # that never converges, writing a backup every cycle.
            if not is_arc(arc):
                continue
            fname = arc.path.name

            if heat >= BRAIN_PROMOTE_HEAT:
                dest = conscious / fname
                if arc.path.resolve() != dest.resolve():
                    if not dry_run:
                        conscious.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(str(arc.path), str(dest))
                    promotions += 1
            # Demote on anything that no longer qualifies for promotion, not on
            # heat < BRAIN_DEMOTE_HEAT. With live thresholds (promote 3,
            # demote 2) an arc at exactly heat 2 satisfied neither branch and
            # was stranded in conscious/ permanently. DEMOTE_HEAT is retained
            # as the floor so a lower value still widens the hysteresis band.
            elif heat < max(BRAIN_DEMOTE_HEAT, BRAIN_PROMOTE_HEAT):
                conscious_file = conscious / fname
                if conscious_file.exists():
                    dest = unconscious / fname
                    if conscious_file.resolve() != dest.resolve():
                        if not dry_run:
                            unconscious.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(conscious_file), str(dest))
                        demotions += 1

    # 3a. Extract workflow templates for hot reproducible arcs (skipped in quick_refresh)
    templates_written = 0
    if not quick_refresh:
        try:
            from extract_workflow import extract_workflow, format_markdown
        except ImportError:
            extract_workflow = None  # type: ignore
        if extract_workflow is not None:
            for arc in arcs:
                # `arc.path` is where the scan found the file, and the demote
                # step above moves files out of conscious/. Reading the stale
                # path raised FileNotFoundError straight out of tick(), taking
                # the whole maintenance pass down — feeds, dashboards and all —
                # on any tick that demoted an arc.
                if arc.path is None or not arc.path.exists():
                    continue
                heat = int(arc.frontmatter.get("heat", 0))
                status = arc.frontmatter.get("status", "")
                if heat < 4 or status != "active":
                    continue
                if arc.frontmatter.get("workflow_template") == "false":
                    continue
                if "## Workflow Template" in arc.path.read_text(encoding="utf-8"):
                    continue
                source_sessions = arc.frontmatter.get("source_sessions") or []
                if isinstance(source_sessions, str):
                    source_sessions = [source_sessions]
                if not source_sessions:
                    continue
                try:
                    steps = extract_workflow(source_sessions[0], max_steps=30)
                except (FileNotFoundError, RuntimeError):
                    continue
                if len(steps) < 3:
                    continue
                if not dry_run:
                    body = arc.path.read_text(encoding="utf-8")
                    template_section = f"\n## Workflow Template\n\n{format_markdown(steps)}\n"
                    arc.path.write_text(body.rstrip() + "\n" + template_section, encoding="utf-8")
                    arc.frontmatter["workflow_template"] = "true"
                    _update_frontmatter_field(arc.path, "workflow_template", "true")
                templates_written += 1

    # 3b. Graduate cold arcs (heat <= BRAIN_GRADUATE_HEAT, age > BRAIN_GRADUATE_AGE_DAYS)
    # to hemisphere (skipped in quick_refresh).
    graduations = 0
    if not quick_refresh:
        for arc in arcs:
            heat = int(arc.frontmatter.get("heat", 0))
            if heat > BRAIN_GRADUATE_HEAT or arc.path is None:
                continue
            # Only work arcs graduate. Standing region docs (bridge/vision.md &
            # co) have no cluster_id and no region, so the region default would
            # relocate them into left/ — they were previously shielded only by
            # the missing-`created` skip this change removes.
            if not is_arc(arc):
                continue
            created_dt, _ = resolve_created(arc)
            if created_dt is None:
                continue
            age_days = (now - created_dt).days
            if age_days <= BRAIN_GRADUATE_AGE_DAYS:
                continue
            region = arc.frontmatter.get("region", "left-hemisphere")
            region_map = {
                "left-hemisphere": "left",
                "right-hemisphere": "right",
                "bridge": "bridge",
                "amygdala": "amygdala",
                "pineal": "pineal",
            }
            target_dir = vault_root / region_map.get(region, "left")
            dest = target_dir / arc.path.name
            if arc.path.resolve() != dest.resolve():
                # Graduation files an arc away; it must not erase what the arc
                # WAS. Overwriting a terminal status destroyed the record: a
                # postmortem marked `status: resolved`, still sitting in
                # clusters/ and old enough to graduate, had its status flipped
                # to `graduated` in memory before the resolution index was ever
                # built — so the alarm it closed kept broadcasting and the
                # closure was silently discarded, never applied even once.
                # The downstream consumers that care (mitigation map, @inject
                # filter) already accept `resolved` alongside `graduated`.
                terminal = str(arc.frontmatter.get("status", "")).strip().lower()
                new_status = terminal if terminal in _TERMINAL_ARC_STATUSES else "graduated"
                if not dry_run:
                    target_dir.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(arc.path), str(dest))
                    # Stamp the status. Graduation used to only MOVE the file,
                    # leaving `status: active` forever — so a 102-day-old arc at
                    # heat 0 still read as live to every downstream consumer
                    # (mitigation map, @inject filter, the tick prompt).
                    _update_frontmatter_field(dest, "status", new_status)
                arc.frontmatter["status"] = new_status
                graduations += 1

    # 4. Build mitigation map. Any arc with status in {resolved, graduated}
    #    AND a `mitigates` frontmatter field tombstones signals whose source
    #    matches. Format: `mitigates: auth-broker` or `mitigates: [a, b, c]`.
    mitigated_sources: set[str] = set()
    for arc in arcs:
        fm = arc.frontmatter
        status = str(fm.get("status", "")).lower()
        if status not in {"resolved", "graduated"}:
            continue
        mitigates = fm.get("mitigates")
        if not mitigates:
            continue
        if isinstance(mitigates, str):
            mitigated_sources.add(mitigates.strip())
        elif isinstance(mitigates, list):
            for m in mitigates:
                if isinstance(m, str):
                    mitigated_sources.add(m.strip())

    # 5. Collect markers across all arcs. Tag each signal with its parent arc's
    #    `created` timestamp so the stale sweep in write_signals_feed can filter.
    #    Also tag with mitigation status when source matches mitigated_sources.
    all_signals: list[markers.Marker] = []
    all_injects: list[markers.Marker] = []
    all_lessons: list[markers.Marker] = []
    # Dedup by (source, content-hash). Two arcs carrying the same @signal marker
    # (same source, same claim) collapse to one bullet in signals.md.
    seen_signals: set[tuple[str, str]] = set()
    signals_deduped = 0
    for arc in arcs:
        arc_created = arc.frontmatter.get("created", "")
        if not arc_created:
            # `created` is only backfilled onto real arcs, so a standing doc
            # (bridge/vision.md and friends — no cluster_id, no date) left this
            # empty, and an empty value skips the age check entirely: every
            # signal in such a document broadcast forever, at any severity.
            # resolve_created falls back to the filename date and then mtime,
            # so there is always a clock to age against.
            derived, _ = resolve_created(arc)
            if derived is not None:
                arc_created = derived.strftime("%Y-%m-%d")
        for sig in arc.signals:
            sig.attrs["_parent_arc_created"] = arc_created
            sig_source = sig.attr("source", "")
            if sig_source and sig_source in mitigated_sources:
                sig.attrs["_mitigated"] = "true"
            # A resolved signal is the assertion itself, never its own subject —
            # without this guard the closing marker matches its own keys and
            # tombstones itself, so the resolution never reaches the feed and
            # the operator has no record that the alarm was answered.
            if sig.attr("severity", "").strip().lower() != "resolved" and (
                signal_resolution.is_resolved(sig.content, closed_incidents)
            ):
                sig.attrs["_resolved"] = "true"
            content_hash = hashlib.sha256(sig.content.strip().encode("utf-8")).hexdigest()[:16]
            dedup_key = (sig_source, content_hash)
            if dedup_key in seen_signals:
                signals_deduped += 1
                continue
            seen_signals.add(dedup_key)
            all_signals.append(sig)
        # @inject blocks were collected unconditionally from every arc forever —
        # no age, status or heat filter, only content-hash dedup. A April 2026
        # block (heat 0, 102 days old) was still being injected into every
        # session in July. Tag with the parent arc's state so write_inject_feed
        # can apply the same staleness sweep signals already get.
        arc_status = str(arc.frontmatter.get("status", "")).strip().lower()
        for inj in arc.inject_blocks:
            inj.attrs["_parent_arc_created"] = arc_created
            inj.attrs["_parent_arc_status"] = arc_status
            all_injects.append(inj)
        all_lessons.extend(arc.lessons)

    # 5. Generate brain-feed outputs
    # Standing region docs (no cluster_id, no date) still contribute markers but
    # must not occupy hot-arc slots — that is what put `?` region / `?` status
    # rows on the feed and drove the reasoner's under-classification complaint.
    hot = sorted(
        (a for a in arcs if is_arc(a)),
        key=lambda a: int(a.frontmatter.get("heat", 0)),
        reverse=True,
    )[:10]
    signal_stats = {
        "written": 0,
        "tombstoned_stale": 0,
        "tombstoned_cleared": 0,
        "tombstoned_mitigated": 0,
        "tombstoned_resolved": 0,
    }
    lesson_feed_stats = {
        "scanned_files": 0,
        "entries_found": 0,
        "written": 0,
        "tombstoned_stale": 0,
        "skipped_thin": 0,
    }
    # Auto-verifier: run each signal's verify= command, tag _mitigated=true on
    # signals whose underlying claim has been falsified. write_signals_feed
    # already honors _mitigated for tombstoning, so no further plumbing needed.
    verify_results = brain_verifier.verify_all(all_signals)
    verify_stats = brain_verifier.apply_verify_results(all_signals, verify_results)
    if not dry_run:
        brain_feed_dir.mkdir(parents=True, exist_ok=True)
        write_hot_arcs_md(brain_feed_dir / "hot-arcs.md", hot)
        signal_stats = write_signals_feed(brain_feed_dir / "signals.md", all_signals, now=now)
        write_inject_feed(brain_feed_dir / "inject.md", all_injects)
        lesson_feed_stats = write_knowledge_feeds(brain_feed_dir, vault_root, arcs, now=now)

    # 6. Update dashboards (skipped in quick_refresh)
    if not dry_run and not quick_refresh:
        for date_str, date_arcs in arcs_by_date.items():
            date_dir = clusters_dir / date_str
            try:
                os.chmod(str(date_dir), 0o777)
            except OSError:
                pass
            update_dashboard(date_dir, date_arcs)

    # 7. Archive aged-out signal files. Deliberately last: amygdala/ is inside
    #    REGION_DIRS, so its files were scanned as documents at the top of this
    #    tick and the phases above hold live paths into them. Moving one earlier
    #    would pull the ground out from under heat stamping and graduation.
    #    Skipped on quick_refresh, which exists to be cheap and never mutates
    #    the vault's shape.
    signal_sweep = {"archived_resolved": 0, "archived_stale": 0, "errors": 0}
    if not quick_refresh:
        signal_sweep = sweep_signal_files(vault_root, closed_incidents, dry_run=dry_run)

    stats = {
        "inbox_drained": inbox_stats.get("drained", 0),
        "inbox_errors": inbox_stats.get("errors", 0),
        "arcs_scanned": len(arcs),
        "created_backfilled": created_backfilled,
        "heat_changes": heat_changes,
        "promotions": promotions,
        "demotions": demotions,
        "templates_written": templates_written if not quick_refresh else 0,
        "graduations": graduations,
        "hot_arcs_written": len(hot),
        "signals_collected": len(all_signals),
        "signals_written": signal_stats["written"],
        "signals_tombstoned_stale": signal_stats["tombstoned_stale"],
        "signals_tombstoned_cleared": signal_stats["tombstoned_cleared"],
        "signals_tombstoned_mitigated": signal_stats["tombstoned_mitigated"],
        "signals_tombstoned_resolved": signal_stats["tombstoned_resolved"],
        "signals_resolved_incidents": len(closed_incidents),
        "signals_archived_resolved": signal_sweep["archived_resolved"],
        "signals_archived_stale": signal_sweep["archived_stale"],
        "signals_archive_errors": signal_sweep["errors"],
        "signals_deduped": signals_deduped,
        "signals_verified_pass": verify_stats.get("verified_pass", 0),
        "signals_verified_fail": verify_stats.get("verified_fail", 0),
        "signals_verified_skip": verify_stats.get("verified_skip", 0),
        "signals_verified_error": verify_stats.get("verified_error", 0),
        "inject_blocks_collected": len(all_injects),
        "lessons_collected": len(all_lessons),
        "lesson_logs_scanned": lesson_stats["scanned"],
        "lesson_logs_merged": lesson_stats["merged"],
        "lesson_entries_deduped": lesson_stats["entries_deduped"],
        "lesson_strays_removed": lesson_stats["strays_removed"],
        "lesson_feed_written": lesson_feed_stats["written"],
        "lesson_feed_stale": lesson_feed_stats["tombstoned_stale"],
        "tick_records_swept": queue_stats["completed_removed"] + queue_stats["failed_removed"],
        "dry_run": dry_run,
    }
    return stats


def _update_frontmatter_heat(filepath: Path, new_heat: int) -> None:
    """Update the heat field in a file's YAML frontmatter."""
    text = filepath.read_text(encoding="utf-8")
    import re as _re

    updated = _re.sub(
        r"^(heat:\s*).*$",
        f"heat: {new_heat}",
        text,
        count=1,
        flags=_re.MULTILINE,
    )
    if updated != text:
        filepath.write_text(updated, encoding="utf-8")


def _update_frontmatter_field(filepath: Path, key: str, value: str) -> None:
    """Set or insert a scalar field in a file's YAML frontmatter."""
    import re as _re

    text = filepath.read_text(encoding="utf-8")
    pat = _re.compile(rf"^({_re.escape(key)}:\s*).*$", _re.MULTILINE)
    if pat.search(text):
        updated = pat.sub(f"{key}: {value}", text, count=1)
    else:
        m = _re.match(r"^---\n(.*?)\n---\n", text, _re.DOTALL)
        if not m:
            return
        fm_body = m.group(1)
        new_fm = f"---\n{fm_body}\n{key}: {value}\n---\n"
        updated = new_fm + text[m.end() :]
    if updated != text:
        filepath.write_text(updated, encoding="utf-8")


# ── CLI ───────────────────────────────────────────────────────────────


def main() -> int:
    p = argparse.ArgumentParser(description="Deterministic brain-keeper maintenance tick")
    p.add_argument("--vault", required=True, help="Vault root path (e.g. /vault)")
    p.add_argument("--brain-feed", required=True, help="Brain feed output directory")
    p.add_argument("--dry-run", action="store_true", help="Print what would happen without writing")
    p.add_argument(
        "--quick-refresh",
        action="store_true",
        help="Skip heat/promote/demote. Only scan + write brain-feed outputs (<5ms)",
    )
    args = p.parse_args()

    vault = Path(args.vault)
    feed = Path(args.brain_feed)

    stats = tick(vault, feed, dry_run=args.dry_run, quick_refresh=args.quick_refresh)

    json.dump(stats, sys.stdout, indent=2)
    sys.stdout.write("\n")

    if "error" in stats:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
