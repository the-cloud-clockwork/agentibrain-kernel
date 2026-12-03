#!/usr/bin/env python3
"""Full hybrid agentibrain tick — the complete loop.

    brain_tick.py = brain_keeper.py + brain_tick_prompt.py + AI call + brain_apply.py

Runs the entire cycle:
  1. Deterministic: parse vault, compute heat, promote/demote, write brain-feed (47ms)
  2. Generate: build compressed AI prompt from pre-computed state
  3. Reason: call LLM via inference-gateway for edge discovery, signal escalation, intent
  4. Apply: write AI recommendations back to vault (edges, merges, signal updates)
  5. Verify: re-run deterministic pass to confirm changes persisted
  6. Report: write diff + health score to brain-etl tracking files

Usage:
    # Full tick against live vault
    python3 brain_tick.py --vault /vault --brain-feed /vault/brain-feed

    # Dry run (no writes, no LLM call)
    python3 brain_tick.py --vault /vault --brain-feed /vault/brain-feed --dry-run

    # Skip AI reasoning (deterministic only)
    python3 brain_tick.py --vault /vault --brain-feed /vault/brain-feed --no-ai

    # Custom inference endpoint
    python3 brain_tick.py --vault /vault --brain-feed /vault/brain-feed --inference-url http://inference-gateway:8080
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import brain_apply
import brain_keeper
import brain_tick_prompt
import instance_scope
import markers
import net_wait
import redact

# INFERENCE_URL is optional — when empty, the AI reasoning phase is skipped and
# the tick runs deterministic-only. Operators configure this via env.
INFERENCE_URL = os.getenv("INFERENCE_URL", "")
# Deadline for the synthesis call.
#
# A timeout is a ceiling, not a cost: this is only ever paid when the call
# would otherwise hang, so a generous value costs a fast model nothing. The two
# failure directions are wildly asymmetric — too long delays one tick; too
# short silently destroys the AI phase on every tick, indefinitely, and the
# only visible symptom is two feed files quietly going stale while everything
# else looks fresh. That ran for six days on a real deployment before anyone
# noticed.
#
# 600s is sized for the case the kernel actually ships for: a local model on a
# workstation, which needs several minutes for a full-vault prompt. 120s was
# sized for a hosted frontier model, and the gap is invisible to a health check
# — /health/deep proves the gateway serves a five-token ping, never that it can
# serve THIS workload.
#
# Anything that waits on a tick must allow more than this (see the CLI's
# TICK_WAIT_SECONDS) or a healthy slow tick reports as a timeout.
BRAIN_LLM_TIMEOUT_SECONDS = int(os.getenv("BRAIN_LLM_TIMEOUT_SECONDS", "600"))
# CLICKHOUSE_URL is optional. Empty by default so local Docker stacks
# (where ClickHouse is not running) skip the push entirely instead of
# burning 5s on a connection-refused timeout every tick. Set this to a
# real ClickHouse base URL in production to enable tick-health metrics.
CLICKHOUSE_URL = os.getenv("CLICKHOUSE_URL", "")
CLICKHOUSE_USER = os.getenv("CLICKHOUSE_USER", "default")
CLICKHOUSE_PASSWORD = os.getenv("CLICKHOUSE_PASSWORD", "")
CLICKHOUSE_DATABASE = os.getenv("CLICKHOUSE_DATABASE", "brain")
CLICKHOUSE_TICK_TABLE = os.getenv("CLICKHOUSE_TICK_TABLE", "tick_health")
# REDIS_URL + EVENT_BUS_DB + EVENT_BUS_STREAM + EVENT_BUS_TOPIC control where
# the tick announces itself. Empty REDIS_URL = no announce. EVENT_BUS_DB
# defaults to 11 (the canonical event-bus DB shared with the amygdala).
# EVENT_BUS_STREAM is the Redis stream key; downstream operators set their
# own prefix. EVENT_BUS_TOPIC is the routing label embedded in the payload.
EVENT_BUS_REDIS_URL = os.getenv("REDIS_URL", "")
EVENT_BUS_DB = os.getenv("EVENT_BUS_DB", "11")
EVENT_BUS_STREAM = os.getenv("EVENT_BUS_STREAM") or instance_scope.namespaced("events:brain")
EVENT_BUS_TOPIC = os.getenv("EVENT_BUS_TOPIC", "agentibrain-system")


_CLICKHOUSE_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _clickhouse_ident(value: str) -> str:
    if not _CLICKHOUSE_IDENT.fullmatch(value):
        raise ValueError(f"invalid ClickHouse identifier: {value!r}")
    return value


def _brain_schema_ddl(database: str, table: str) -> tuple[str, ...]:
    qualified = f"{database}.{table}"
    return (
        f"CREATE DATABASE IF NOT EXISTS {database}",
        (
            f"CREATE TABLE IF NOT EXISTS {qualified} ("
            "timestamp DateTime DEFAULT now(), "
            "score Float32, reason String, "
            "arcs_scanned UInt32, signals_collected UInt32, lessons_collected UInt32, "
            "heat_changes UInt32, promotions UInt32, demotions UInt32, graduations UInt32, "
            "hot_arcs_written UInt32, total_ms UInt32, tick_type String, "
            "signals_written UInt32, signals_tombstoned_stale UInt32, "
            "signals_tombstoned_cleared UInt32, prompt_length UInt32 DEFAULT 0, "
            "vault_bytes UInt64 DEFAULT 0, vault_files UInt32 DEFAULT 0"
            ") ENGINE = MergeTree ORDER BY timestamp TTL timestamp + INTERVAL 90 DAY"
        ),
        f"ALTER TABLE {qualified} ADD COLUMN IF NOT EXISTS prompt_length UInt32 DEFAULT 0",
        f"ALTER TABLE {qualified} ADD COLUMN IF NOT EXISTS vault_bytes UInt64 DEFAULT 0",
        f"ALTER TABLE {qualified} ADD COLUMN IF NOT EXISTS vault_files UInt32 DEFAULT 0",
    )


def _classify_tick_severity(report: dict) -> str:
    """Severity for the brain's own tick.complete event.

    Never escalates an AI health assessment to nuclear via keyword guessing —
    the loop where the AI reads the active signals (which contain the word
    "nuclear"), reasons about them, and the amygdala re-classifies the
    output as nuclear because of that keyword is what stacked 14+
    redundant brain-cron signals over 30h.

    Rules:
      * warning  — AI reasoning degraded (call errored, or output unparseable
                   → score=0 sentinel), OR a parseable score 1-3. The AI layer
                   failing is NOT the brain dying: Phase 1 (deterministic) still
                   ran and brain-feed is fresh, so this surfaces in the
                   amygdala-active.md status banner WITHOUT firing a fleet-halt
                   nuclear every tick. (The chronic prompt-context overflow that
                   drove this path is fixed upstream in brain_tick_prompt.)
      * nuclear  — a genuine, parseable 0/10 — the model explicitly judged the
                   brain dead (rare; the model is asked to rate 1-10).
      * info     — score 4+. classify_severity returns None on the amygdala
                   side, filtered out entirely. The Redis stream entry still
                   exists for forensics but drives no amygdala behavior.
    """
    ai_phase = report.get("phases", {}).get("ai", {})
    health = report.get("phases", {}).get("apply", {}).get("result", {}).get("health", {})
    score = health.get("score", 0)
    reason = (health.get("reason") or "").strip().lower()
    if ai_phase.get("error") or reason == "unparseable":
        return "warning"  # AI degraded — deterministic layer is healthy
    if score == 0:
        return "nuclear"  # parseable explicit 0/10 — model judged the brain dead
    if score <= 3:
        return "warning"
    return "info"


def _push_event_bus(report: dict, source: str = "brain-cron") -> None:
    """Announce a brain.tick.complete event on the configured event-bus stream.

    Stream key = ``EVENT_BUS_STREAM`` (default ``events:brain``).
    Redis DB   = ``EVENT_BUS_DB`` (default ``11``).
    Topic      = ``EVENT_BUS_TOPIC`` (default ``agentibrain-system``).

    The amygdala consumes this stream — keeps the brain panel alive even on
    days when no markers/signals fire from sessions. Best-effort; any failure
    here is non-fatal and never blocks the tick.

    Event name is prefixed with "brain." so amygdala.classify_severity honors
    the explicit `severity` field instead of falling through to keyword-scan
    heuristics on the AI's reason text. See _classify_tick_severity above.
    """
    try:
        import redis  # type: ignore
    except ImportError:
        return

    det = report.get("phases", {}).get("deterministic", {}).get("stats", {})
    ai = report.get("phases", {}).get("apply", {})
    health = ai.get("result", {}).get("health", {}) if isinstance(ai.get("result"), dict) else {}

    base = EVENT_BUS_REDIS_URL.rsplit("/", 1)[0]
    url = f"{base}/{EVENT_BUS_DB}"
    r = redis.Redis.from_url(url, socket_connect_timeout=3, socket_timeout=3)

    payload = {
        "v": "1",
        "domain": "brain",
        "event": "brain.tick.complete",
        "source": source,
        "severity": _classify_tick_severity(report),
        "host": os.getenv("HOSTNAME", "unknown"),
        "ts": str(int(time.time())),
        "title": f"agentibrain tick (score={health.get('score', 0)})",
        "message": health.get("reason", "")[:500],
        "priority": "low",
        "tags": "brain",
        "topic": EVENT_BUS_TOPIC,
        "score": str(health.get("score", 0)),
        "arcs_scanned": str(det.get("arcs_scanned", 0)),
        "signals_collected": str(det.get("signals_collected", 0)),
        "lessons_collected": str(det.get("lessons_collected", 0)),
        "promotions": str(det.get("promotions", 0)),
        "demotions": str(det.get("demotions", 0)),
        "graduations": str(det.get("graduations", 0)),
        "total_ms": str(report.get("total_ms", 0)),
    }
    try:
        instance_scope.claim_stream(r, EVENT_BUS_STREAM)
    except instance_scope.ScopeError as exc:
        print(f"event bus announce refused: {exc}")
        return
    r.xadd(EVENT_BUS_STREAM, payload, maxlen=10000, approximate=True)


def _ch_request(base_url: str, sql: str, auth_header: str | None) -> None:
    req = urllib.request.Request(
        f"{base_url}/?query={urllib.request.quote(sql)}",
        method="POST",
    )
    if auth_header:
        req.add_header("Authorization", auth_header)
    urllib.request.urlopen(req, timeout=5)


def _vault_metrics(vault_root: Path) -> tuple[int, int]:
    bytes_total = 0
    file_count = 0
    for path in vault_root.rglob("*"):
        if path.is_file():
            try:
                bytes_total += path.stat().st_size
                file_count += 1
            except OSError:
                continue
    return bytes_total, file_count


def _push_clickhouse(report: dict, brain_feed_dir: Path | None = None) -> None:
    """Push tick metrics to ClickHouse brain.tick_health (best-effort).

    Idempotently bootstraps the brain.tick_health schema before insert so the
    table self-heals after a cluster rebuild — no manual DDL needed.
    """
    det = report.get("phases", {}).get("deterministic", {}).get("stats", {})
    ai = report.get("phases", {}).get("apply", {})
    health = ai.get("result", {}).get("health", {}) if isinstance(ai.get("result"), dict) else {}
    if not health and brain_feed_dir:
        last_tick = brain_feed_dir / "last-tick-diff.md"
        if last_tick.exists():
            match = re.search(r"Health score:\s*(\d+)/10", last_tick.read_text())
            if match:
                health = {"score": int(match.group(1)), "reason": "last recorded health"}
    prompt_gen = report.get("phases", {}).get("prompt_gen", {})
    vault = report.get("vault", {})

    reason = health.get("reason", "n/a")[:500].replace("'", "")
    row = (
        f"{health.get('score', 0)}, "
        f"'{reason}', "
        f"{det.get('arcs_scanned', 0)}, "
        f"{det.get('signals_collected', 0)}, "
        f"{det.get('lessons_collected', 0)}, "
        f"{det.get('heat_changes', 0)}, "
        f"{det.get('promotions', 0)}, "
        f"{det.get('demotions', 0)}, "
        f"{det.get('graduations', 0)}, "
        f"{det.get('hot_arcs_written', 0)}, "
        f"{report.get('total_ms', 0)}, "
        f"'full', "
        f"{det.get('signals_written', 0)}, "
        f"{det.get('signals_tombstoned_stale', 0)}, "
        f"{det.get('signals_tombstoned_cleared', 0)}, "
        f"{prompt_gen.get('prompt_length', 0)}, "
        f"{vault.get('bytes', 0)}, "
        f"{vault.get('files', 0)}"
    )
    database = _clickhouse_ident(CLICKHOUSE_DATABASE)
    table = _clickhouse_ident(CLICKHOUSE_TICK_TABLE)
    qualified = f"{database}.{table}"
    sql = (
        f"INSERT INTO {qualified} "
        "(score, reason, arcs_scanned, signals_collected, lessons_collected, "
        "heat_changes, promotions, demotions, graduations, hot_arcs_written, "
        "total_ms, tick_type, signals_written, signals_tombstoned_stale, "
        "signals_tombstoned_cleared, prompt_length, vault_bytes, vault_files) "
        f"VALUES ({row})"
    )

    import base64

    parsed_ch = urllib.parse.urlparse(CLICKHOUSE_URL)
    base_url = f"{parsed_ch.scheme}://{parsed_ch.hostname}:{parsed_ch.port or 8123}"
    auth_header = None
    username = urllib.parse.unquote(parsed_ch.username) if parsed_ch.username else CLICKHOUSE_USER
    password = (
        urllib.parse.unquote(parsed_ch.password or "")
        if parsed_ch.username
        else CLICKHOUSE_PASSWORD
    )
    if username:
        creds = base64.b64encode(f"{username}:{password}".encode()).decode()
        auth_header = f"Basic {creds}"

    for ddl in _brain_schema_ddl(database, table):
        _ch_request(base_url, ddl, auth_header)
    _ch_request(base_url, sql, auth_header)
    print(f"ClickHouse: {qualified} row inserted", file=sys.stderr)


INFERENCE_TOKEN_ENV = "INFERENCE_API_KEY"
BRAIN_BRIEF_MODEL = os.getenv("BRAIN_BRIEF_MODEL", "brain-brief")
BRAIN_LLM_MAX_TOKENS = int(os.getenv("BRAIN_LLM_MAX_TOKENS", "512"))


def call_llm(prompt: str, inference_url: str = INFERENCE_URL) -> str:
    """Call the inference gateway with the reasoning prompt.

    Speaks standard OpenAI chat-completions to whatever gateway INFERENCE_URL
    points at (LiteLLM, OpenAI, Ollama, etc). Model is BRAIN_BRIEF_MODEL.
    Returns the LLM's text response.
    """
    payload = json.dumps(
        {
            "model": BRAIN_BRIEF_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": BRAIN_LLM_MAX_TOKENS,
            "temperature": 0.3,
        }
    ).encode()

    headers = {"Content-Type": "application/json"}
    token = os.environ.get(INFERENCE_TOKEN_ENV, "")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(
        f"{inference_url.rstrip('/')}/chat/completions",
        data=payload,
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=BRAIN_LLM_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read())
            return data["choices"][0]["message"]["content"]
    except (OSError, KeyError, ValueError) as e:
        # OSError, not urllib.error.URLError. A read timeout raises
        # TimeoutError, which is an OSError but NOT a URLError, so the single
        # most likely failure of this call — a model too slow for the deadline
        # — was the one case that escaped. This function is built to degrade:
        # it returns an ERROR string, run_tick records `ai: {error: True}`, and
        # the deterministic phases keep their results. Escaping instead killed
        # the process, so no run report was written at all and every tick on a
        # slow inference host was recorded as a crash rather than as "the AI
        # phase could not finish". ValueError covers JSONDecodeError.
        return f"ERROR: LLM call failed: {type(e).__name__}: {e}"


DEFERRED = "DEFERRED"
SYNTHESIS_PATH = "/v2/inference/synthesis"


def _brain_api_synthesis(prompt: str, brain_api: str, brain: str) -> str:
    """Spend the synthesis call from this brain's inference budget through its own brain-api."""
    payload = json.dumps(
        {
            "brain_id": brain,
            "model": BRAIN_BRIEF_MODEL,
            "prompt": prompt,
            "max_tokens": BRAIN_LLM_MAX_TOKENS,
        }
    ).encode()
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("KB_ROUTER_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"{brain_api.rstrip('/')}{SYNTHESIS_PATH}", data=payload, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=BRAIN_LLM_TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read())["content"]
    except urllib.error.HTTPError as e:
        if e.code == 429:
            return f"{DEFERRED}: the inference budget of brain {brain} is spent"
        return f"ERROR: brain-api synthesis failed: HTTP {e.code}"
    except (OSError, KeyError, ValueError) as e:
        return f"ERROR: brain-api synthesis failed: {type(e).__name__}: {e}"


def synthesize(prompt: str, inference_url: str = INFERENCE_URL) -> str:
    """Tick synthesis charged to the brain it runs for; DEFERRED when that budget refuses it."""
    brain = instance_scope.brain_id()
    brain_api = os.getenv("BRAIN_API_URL", "")
    if brain_api:
        return _brain_api_synthesis(prompt, brain_api, brain)
    if brain != instance_scope.DEFAULT_BRAIN_ID:
        return f"{DEFERRED}: brain {brain} has no BRAIN_API_URL to charge its inference budget"
    return call_llm(prompt, inference_url)


def run_tick(
    vault_root: Path,
    brain_feed_dir: Path,
    dry_run: bool = False,
    no_ai: bool = False,
    inference_url: str = INFERENCE_URL,
    source: str = "brain-cron",
) -> dict:
    """Execute one full hybrid tick.

    `source` labels the event-bus announcement so on-demand ticks (drained from
    a POST /tick request) are distinguishable from the scheduled 2h cron in the
    amygdala stream — the drain passes ``--source brain-drain``.
    """
    t0 = time.time()
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    report = {"timestamp": now_str, "phases": {}}

    # ── Phase 1: Deterministic ────────────────────────────────────
    t1 = time.time()
    marker_cache: dict[str, list[markers.Marker]] = {}
    det_stats = brain_keeper.tick(
        vault_root, brain_feed_dir, dry_run=dry_run, marker_cache=marker_cache
    )
    phase1_ms = int((time.time() - t1) * 1000)
    report["phases"]["deterministic"] = {
        "duration_ms": phase1_ms,
        "stats": det_stats,
    }
    vault_bytes, vault_files = _vault_metrics(vault_root)
    report["vault"] = {"bytes": vault_bytes, "files": vault_files}
    print(
        f"Phase 1 (deterministic): {phase1_ms}ms — {det_stats.get('arcs_scanned', 0)} arcs, "
        f"{det_stats.get('signals_collected', 0)} signals, {det_stats.get('lessons_collected', 0)} lessons",
        file=sys.stderr,
    )

    if no_ai:
        report["phases"]["ai"] = {"skipped": True}
        report["phases"]["apply"] = {"skipped": True}
        report["total_ms"] = int((time.time() - t0) * 1000)
        if not dry_run and CLICKHOUSE_URL:
            try:
                _push_clickhouse(report, brain_feed_dir)
            except Exception as e:
                print(f"WARN: ClickHouse push failed: {e}", file=sys.stderr)
        return report

    # ── Phase 2: Generate AI prompt ───────────────────────────────
    t2 = time.time()
    prompt, _ = brain_tick_prompt.build_prompt(
        vault_root, brain_feed_dir, stats=det_stats, marker_cache=marker_cache
    )
    phase2_ms = int((time.time() - t2) * 1000)
    report["phases"]["prompt_gen"] = {"duration_ms": phase2_ms, "prompt_length": len(prompt)}
    print(f"Phase 2 (prompt gen): {phase2_ms}ms — {len(prompt)} chars", file=sys.stderr)

    # ── Phase 3: AI reasoning ─────────────────────────────────────
    if dry_run:
        ai_output = "(dry run — no LLM call)"
        report["phases"]["ai"] = {"skipped": True, "dry_run": True}
    else:
        t3 = time.time()
        print("Phase 3 (AI reasoning): calling LLM...", file=sys.stderr)
        ai_output = synthesize(prompt, inference_url)
        phase3_ms = int((time.time() - t3) * 1000)
        report["phases"]["ai"] = {
            "duration_ms": phase3_ms,
            "output_length": len(ai_output),
            "error": ai_output.startswith("ERROR"),
            "deferred": ai_output.startswith(DEFERRED),
        }
        print(f"Phase 3 (AI reasoning): {phase3_ms}ms — {len(ai_output)} chars", file=sys.stderr)

        if ai_output.startswith(("ERROR", DEFERRED)):
            print(f"  AI phase stopped: {ai_output[:200]}", file=sys.stderr)
            report["total_ms"] = int((time.time() - t0) * 1000)
            if CLICKHOUSE_URL:
                try:
                    _push_clickhouse(report, brain_feed_dir)
                except Exception as e:
                    print(f"WARN: ClickHouse push failed: {e}", file=sys.stderr)
            return report

    # ── Phase 4: Apply recommendations ────────────────────────────
    if not dry_run and not ai_output.startswith("ERROR"):
        t4 = time.time()
        apply_result = brain_apply.apply(vault_root, brain_feed_dir, ai_output, dry_run=dry_run)
        phase4_ms = int((time.time() - t4) * 1000)
        report["phases"]["apply"] = {"duration_ms": phase4_ms, "result": apply_result}
        print(f"Phase 4 (apply): {phase4_ms}ms", file=sys.stderr)

        # Save AI output for audit
        ticks_dir = brain_feed_dir.parent / "brain-etl" / "ticks"
        if not ticks_dir.exists():
            ticks_dir = brain_feed_dir / "ticks"
        ticks_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
        # Scrub before persisting: the tick audit trail replayed a leaked token
        # into 60+ files because the model echoed its own prompt input.
        (ticks_dir / f"{ts}-ai-output.md").write_text(redact.scrub(ai_output))
    else:
        report["phases"]["apply"] = {"skipped": True}

    # ── Phase 5: Verify persistence ───────────────────────────────
    if not dry_run:
        t5 = time.time()
        verify_stats = brain_keeper.tick(vault_root, brain_feed_dir, dry_run=True)
        phase5_ms = int((time.time() - t5) * 1000)
        report["phases"]["verify"] = {
            "duration_ms": phase5_ms,
            "stats": verify_stats,
        }
        print(
            f"Phase 5 (verify): {phase5_ms}ms — {verify_stats.get('arcs_scanned', 0)} arcs, "
            f"{verify_stats.get('signals_collected', 0)} signals",
            file=sys.stderr,
        )

    report["total_ms"] = int((time.time() - t0) * 1000)

    # Push metrics to ClickHouse (best-effort, never fail the tick).
    # Gated on CLICKHOUSE_URL being set so local stacks without ClickHouse
    # don't pay a 5s timeout per tick.
    if not dry_run and CLICKHOUSE_URL:
        try:
            _push_clickhouse(report, brain_feed_dir)
        except Exception as e:
            print(f"WARN: ClickHouse push failed: {e}", file=sys.stderr)

    # Announce on the event bus (best-effort). The amygdala consumes
    # EVENT_BUS_STREAM on Redis DB EVENT_BUS_DB — without this, the brain
    # stream stays empty even when ticks succeed and the amygdala panel
    # reads zero.
    if not dry_run and EVENT_BUS_REDIS_URL:
        try:
            _push_event_bus(report, source)
        except Exception as e:
            print(f"WARN: event-bus publish failed: {e}", file=sys.stderr)

    return report


def main() -> int:
    p = argparse.ArgumentParser(description="Full hybrid agentibrain tick")
    p.add_argument("--vault", required=True, help="Vault root path")
    p.add_argument("--brain-feed", required=True, help="Brain feed directory")
    p.add_argument("--dry-run", action="store_true", help="No writes, no LLM")
    p.add_argument("--no-ai", action="store_true", help="Deterministic only, skip AI")
    p.add_argument("--inference-url", default=INFERENCE_URL, help="Inference gateway URL")
    p.add_argument(
        "--source", default="brain-cron", help="Event-bus source label (drain passes 'brain-drain')"
    )
    args = p.parse_args()
    net_wait.require(args.inference_url, skip=args.dry_run or args.no_ai or not args.inference_url)

    result = run_tick(
        Path(args.vault),
        Path(args.brain_feed),
        dry_run=args.dry_run,
        no_ai=args.no_ai,
        inference_url=args.inference_url,
        source=args.source,
    )

    json.dump(result, sys.stdout, indent=2, default=str)
    sys.stdout.write("\n")

    # Exit non-zero if AI phase had an error (triggers ntfy in CronJob shell)
    ai_phase = result.get("phases", {}).get("ai", {})
    if ai_phase.get("error"):
        print("EXIT 1: AI phase failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
