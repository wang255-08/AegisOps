#!/usr/bin/env python3
"""Rate-limited auto triage: pull un-triaged '影响' alarms, run RAG triage into PG for WebUI workbench."""

from __future__ import annotations

import argparse
import fcntl
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List

TI_DIR = "/home/qwang/AegisOps/runtime/data/ti-learning"
if TI_DIR not in sys.path:
    sys.path.insert(0, TI_DIR)

import psycopg
import feishu_notify
import pg_store
import rag_triage

LOCK_FILE = Path("/tmp/auto_alarm_drill.lock")


def pick_untriaged_impact_alarms(limit: int) -> List[int]:
    """Return newest '影响' alarm IDs not yet present in ti_learning.ti_events."""
    with pg_store.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT event_id FROM ti_events WHERE event_id LIKE 'alarm-%'")
            seen_ids = set()
            for (eid,) in cur.fetchall():
                try:
                    seen_ids.add(int(str(eid).split("alarm-", 1)[1]))
                except Exception:
                    pass

    picked: List[int] = []
    with psycopg.connect("dbname=alarm_message user=qwang host=/var/run/postgresql") as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id FROM public.alarm_message
                WHERE category = '影响'
                ORDER BY id DESC
                LIMIT 1000
                """
            )
            for (aid,) in cur.fetchall():
                if aid not in seen_ids:
                    picked.append(int(aid))
                    if len(picked) >= limit:
                        break
    return picked


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto triage un-triaged '影响' alarms for WebUI workbench")
    parser.add_argument("--batch-size", type=int, default=1, help="Max alarms per run (default: 1)")
    args = parser.parse_args()

    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    lock_fp = LOCK_FILE.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "skipped": "already_running"}))
        return 0

    try:
        alarm_ids = pick_untriaged_impact_alarms(max(1, args.batch_size))
        if not alarm_ids:
            print(json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "done": "no_untriaged_impact_alarms"}))
            return 0

        cfg = feishu_notify.load_feishu_config()
        feishu_enabled = str(cfg.get("FEISHU_NOTIFY_ENABLED", "false")).lower() in ("1", "true", "yes")

        for aid in alarm_ids:
            res = rag_triage.run_alarm_triage(aid)
            notify_res = {"sent": False, "reason": "webui_only"}
            if feishu_enabled:
                alarm = rag_triage.fetch_alarm_by_id(aid)
                extracted = rag_triage.extract_facts(alarm)
                notify_res = feishu_notify.send_triage_card(
                    extracted,
                    {"hits": res.get("rag_hits") or []},
                    res.get("verified"),
                    dry_run=False,
                )
            record = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "alarm_id": aid,
                "event_id": res.get("event_id"),
                "verdict": (res.get("verified") or {}).get("verdict"),
                "confidence": (res.get("verified") or {}).get("confidence"),
                "rag_hits": len(res.get("rag_hits") or []),
                "grounding_passed": (res.get("verified") or {}).get("grounding_passed"),
                "feishu_notify": notify_res,
            }
            print(json.dumps(record, ensure_ascii=False), flush=True)
    finally:
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)
        lock_fp.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
