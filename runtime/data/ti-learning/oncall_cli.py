#!/usr/bin/env python3
"""On-call operations CLI for AegisOps Rex (Feishu triage, feedback learning, recheck)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict

TI_DIR = "/home/qwang/AegisOps/runtime/data/ti-learning"
if TI_DIR not in sys.path:
    sys.path.insert(0, TI_DIR)

import feishu_notify
import pg_store
import rag_triage


def _get_existing_event(alarm_id: int) -> Dict[str, Any] | None:
    event_id = f"alarm-{alarm_id}"
    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT event_id, l1_decision, verdict, verdict_confidence, severity,
                       notified, verdict_json, created_at
                FROM ti_events
                WHERE event_id = %s
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (event_id,),
            )
            row = cur.fetchone()
    if not row:
        return None
    return {
        "event_id": row[0],
        "l1_decision": row[1],
        "verdict": row[2],
        "verdict_confidence": row[3],
        "severity": row[4],
        "notified": row[5],
        "verdict_json": row[6],
        "created_at": str(row[7]),
    }


def cmd_event_get(args: argparse.Namespace) -> None:
    alarm = rag_triage.fetch_alarm_by_id(args.alarm_id)
    existing = _get_existing_event(args.alarm_id)
    print(json.dumps({"alarm": alarm, "triage_record": existing}, ensure_ascii=False, indent=2))


def cmd_triage(args: argparse.Namespace) -> None:
    res = rag_triage.run_alarm_triage(args.alarm_id, operator_hints=args.hints or "")
    notify_res = None
    if args.notify:
        alarm = rag_triage.fetch_alarm_by_id(args.alarm_id)
        extracted = rag_triage.extract_facts(alarm)
        notify_res = feishu_notify.send_triage_card(
            extracted,
            {"hits": res.get("rag_hits") or []},
            res.get("verified"),
            dry_run=args.dry_run,
            receive_id=args.dm_open_id or None,
            receive_id_type="open_id" if args.dm_open_id else None,
        )
    res["feishu_notify"] = notify_res
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_feedback(args: argparse.Namespace) -> None:
    res = rag_triage.record_feedback_and_learn(
        alarm_id=args.alarm_id,
        label=args.label,
        reason=args.reason,
        operator_id=args.operator_id,
        add_whitelist=args.add_whitelist,
        whitelist_ttl_days=args.ttl_days,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_recheck(args: argparse.Namespace) -> None:
    before = _get_existing_event(args.alarm_id)
    after = rag_triage.run_alarm_triage(args.alarm_id, operator_hints=args.hints)
    out = {
        "alarm_id": args.alarm_id,
        "operator_hints": args.hints,
        "before": {
            "verdict": before["verdict"] if before else None,
            "confidence": before["verdict_confidence"] if before else None,
            "summary": ((before.get("verdict_json") or {}).get("verified") or {}).get("summary") if before else None,
        },
        "after": {
            "verdict": (after.get("verified") or {}).get("verdict"),
            "confidence": (after.get("verified") or {}).get("confidence"),
            "severity": (after.get("verified") or {}).get("severity"),
            "grounding_passed": (after.get("verified") or {}).get("grounding_passed"),
            "summary": (after.get("verified") or {}).get("summary"),
            "uncertainties": (after.get("verified") or {}).get("uncertainties"),
        },
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_list_members(args: argparse.Namespace) -> None:
    members = feishu_notify.list_chat_members(args.chat_id)
    print(json.dumps({"chat_id": args.chat_id, "members": members}, ensure_ascii=False, indent=2))


def cmd_send_dm(args: argparse.Namespace) -> None:
    res = feishu_notify.send_dm_text(args.open_id, args.text)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_list_chats(_args: argparse.Namespace) -> None:
    chats = feishu_notify.list_bot_chats()
    print(json.dumps({"chats": chats}, ensure_ascii=False, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description="AegisOps TI On-Call Operations CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_get = sub.add_parser("event-get", help="Get alarm detail and existing triage record")
    p_get.add_argument("--alarm-id", type=int, required=True)
    p_get.set_defaults(func=cmd_event_get)

    p_tri = sub.add_parser("triage", help="Run 6-stage anti-hallucination RAG triage")
    p_tri.add_argument("--alarm-id", type=int, required=True)
    p_tri.add_argument("--hints", default="")
    p_tri.add_argument("--notify", action="store_true")
    p_tri.add_argument("--dry-run", action="store_true")
    p_tri.add_argument("--dm-open-id", default="", help="Send alert card directly to user open_id via DM")
    p_tri.set_defaults(func=cmd_triage)

    p_fb = sub.add_parser("feedback", help="Record on-call TP/FP feedback to PG + MaxKB")
    p_fb.add_argument("--alarm-id", type=int, required=True)
    p_fb.add_argument("--label", required=True, choices=["TP", "FP", "UNCERTAIN", "tp", "fp", "uncertain"])
    p_fb.add_argument("--reason", required=True)
    p_fb.add_argument("--operator-id", default="feishu-oncall")
    p_fb.add_argument("--add-whitelist", action="store_true")
    p_fb.add_argument("--ttl-days", type=int, default=7)
    p_fb.set_defaults(func=cmd_feedback)

    p_rec = sub.add_parser("recheck", help="Re-triage alarm with operator hints and compare before/after")
    p_rec.add_argument("--alarm-id", type=int, required=True)
    p_rec.add_argument("--hints", required=True)
    p_rec.set_defaults(func=cmd_recheck)

    p_chats = sub.add_parser("list-chats", help="List Feishu groups the bot belongs to")
    p_chats.set_defaults(func=cmd_list_chats)

    p_mem = sub.add_parser("list-members", help="List members and open_ids in a Feishu group")
    p_mem.add_argument("--chat-id", required=True)
    p_mem.set_defaults(func=cmd_list_members)

    p_dm = sub.add_parser("send-dm", help="Send a direct Feishu text message to a user open_id")
    p_dm.add_argument("--open-id", required=True)
    p_dm.add_argument("--text", required=True)
    p_dm.set_defaults(func=cmd_send_dm)

    args = parser.parse_args()
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
