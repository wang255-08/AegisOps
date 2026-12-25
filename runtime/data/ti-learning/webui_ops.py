#!/usr/bin/env python3
"""Backend CLI operations invoked by the AegisOps ti-oncall-workbench WebUI page."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

TI_DIR = "/home/qwang/AegisOps/runtime/data/ti-learning"
if TI_DIR not in sys.path:
    sys.path.insert(0, TI_DIR)

import psycopg
import feishu_notify
import pg_store
import rag_triage

_RUNTIME_ENV = Path("/home/qwang/.config/ti-learning/runtime.env")


def _update_runtime_env(updates: Dict[str, str]) -> Dict[str, str]:
    lines: List[str] = []
    if _RUNTIME_ENV.is_file():
        lines = _RUNTIME_ENV.read_text(encoding="utf-8").splitlines()
    seen = set()
    new_lines: List[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in updates:
                new_lines.append(f"{k}={updates[k]}")
                seen.add(k)
                continue
        new_lines.append(line)
    for k, v in updates.items():
        if k not in seen:
            new_lines.append(f"{k}={v}")
    _RUNTIME_ENV.parent.mkdir(parents=True, exist_ok=True)
    _RUNTIME_ENV.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.chmod(_RUNTIME_ENV, 0o600)
    return feishu_notify.load_feishu_config()


def _parse_alarm_id(event_id: str) -> int | None:
    if event_id.startswith("alarm-"):
        try:
            return int(event_id.split("alarm-", 1)[1])
        except ValueError:
            return None
    return None


def cmd_summary(_args: argparse.Namespace) -> None:
    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    count(*) AS total,
                    count(*) FILTER (WHERE l1_decision = 'filtered_test_noise') AS l1_filtered,
                    count(*) FILTER (WHERE l1_decision != 'filtered_test_noise' AND (verdict_json->'human_disposition') IS NULL) AS pending,
                    count(*) FILTER (WHERE (verdict_json->'human_disposition'->>'disposition') = 'confirmed_tp') AS confirmed_tp,
                    count(*) FILTER (WHERE (verdict_json->'human_disposition'->>'disposition') = 'marked_fp') AS marked_fp,
                    count(*) FILTER (WHERE (verdict_json->'human_disposition'->>'disposition') = 'ignored') AS ignored,
                    count(*) FILTER (WHERE notified = TRUE) AS feishu_notified,
                    count(*) FILTER (WHERE (verdict_json->'verified'->>'grounding_passed')::boolean IS TRUE) AS grounding_ok,
                    count(*) FILTER (WHERE verdict_json->'verified' IS NOT NULL) AS llm_total
                FROM ti_events
                WHERE event_id LIKE 'alarm-%'
                """
            )
            r = cur.fetchone()
            cur.execute(
                """
                SELECT source, category, tp_count, fp_count, round(prior_precision::numeric, 4)
                FROM ti_source_weights
                ORDER BY updated_at DESC
                LIMIT 10
                """
            )
            weights = [
                {
                    "source": w[0],
                    "category": w[1],
                    "tp_count": int(w[2]),
                    "fp_count": int(w[3]),
                    "prior_precision": float(w[4]),
                }
                for w in cur.fetchall()
            ]
            cur.execute("SELECT count(*) FROM ti_feedback")
            fb_total = int(cur.fetchone()[0])

    fcfg = feishu_notify.load_feishu_config()
    out = {
        "counts": {
            "total": int(r[0]),
            "l1_filtered": int(r[1]),
            "pending": int(r[2]),
            "confirmed_tp": int(r[3]),
            "marked_fp": int(r[4]),
            "ignored": int(r[5]),
            "feishu_notified": int(r[6]),
            "grounding_ok": int(r[7]),
            "llm_total": int(r[8]),
            "feedback_total": fb_total,
        },
        "source_weights": weights,
        "feishu": {
            "enabled": str(fcfg.get("FEISHU_NOTIFY_ENABLED", "true")).lower() in ("1", "true", "yes"),
            "receive_id": fcfg.get("FEISHU_RECEIVE_ID", ""),
            "receive_id_type": fcfg.get("FEISHU_RECEIVE_ID_TYPE", "chat_id"),
            "configured": bool(fcfg.get("FEISHU_APP_ID") and fcfg.get("FEISHU_APP_SECRET") and fcfg.get("FEISHU_RECEIVE_ID")),
        },
    }
    print(json.dumps(out, ensure_ascii=False))


def cmd_events(args: argparse.Namespace) -> None:
    clauses = ["event_id LIKE %s"]
    params: List[Any] = ["alarm-%"]

    if args.status == "pending":
        clauses.append("l1_decision != 'filtered_test_noise'")
        clauses.append("(verdict_json->'human_disposition') IS NULL")
    elif args.status == "handled":
        clauses.append("(verdict_json->'human_disposition') IS NOT NULL")
    elif args.status == "l1":
        clauses.append("l1_decision = 'filtered_test_noise'")

    if args.verdict and args.verdict.upper() in ("TP", "FP", "UNCERTAIN"):
        clauses.append("verdict = %s")
        params.append(args.verdict.upper())

    if args.keyword:
        clauses.append("(event_id ILIKE %s OR ioc_value ILIKE %s OR description ILIKE %s OR source ILIKE %s)")
        pat = f"%{args.keyword}%"
        params.extend([pat, pat, pat, pat])

    where_sql = " AND ".join(clauses)
    limit = max(1, min(100, args.limit))
    offset = max(0, args.offset)

    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT count(*) FROM ti_events WHERE {where_sql}", params)
            total = int(cur.fetchone()[0])
            cur.execute(
                f"""
                SELECT event_id, source, ioc_value, category, severity,
                       verdict, verdict_confidence, l1_decision, notified,
                       description, verdict_json, created_at
                FROM ti_events
                WHERE {where_sql}
                ORDER BY created_at DESC, event_id DESC
                LIMIT %s OFFSET %s
                """,
                params + [limit, offset],
            )
            rows = cur.fetchall()

    items = []
    for row in rows:
        vj = row[10] if isinstance(row[10], dict) else {}
        verified = vj.get("verified") if isinstance(vj.get("verified"), dict) else {}
        disp = vj.get("human_disposition") if isinstance(vj.get("human_disposition"), dict) else None
        rag_hits = vj.get("rag_hits") if isinstance(vj.get("rag_hits"), list) else []
        items.append(
            {
                "event_id": row[0],
                "alarm_id": _parse_alarm_id(row[0]),
                "source": row[1],
                "ioc_value": row[2],
                "category": row[3],
                "severity": row[4] or "medium",
                "verdict": row[5] or "UNCERTAIN",
                "confidence": int(row[6] or 0),
                "l1_decision": row[7],
                "notified": bool(row[8]),
                "description": row[9],
                "summary": verified.get("summary") or row[9] or "",
                "grounding_passed": verified.get("grounding_passed"),
                "rag_hit_count": len(rag_hits),
                "human_disposition": disp,
                "created_at": str(row[11]),
            }
        )
    print(json.dumps({"total": total, "items": items}, ensure_ascii=False))


def cmd_detail(args: argparse.Namespace) -> None:
    alarm = rag_triage.fetch_alarm_by_id(args.alarm_id)
    extracted = rag_triage.extract_facts(alarm)
    event_id = extracted["event_id"]

    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT event_id, l1_decision, l1_score, verdict, verdict_confidence,
                       severity, notified, verdict_json, created_at
                FROM ti_events
                WHERE event_id = %s
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (event_id,),
            )
            ev = cur.fetchone()
            cur.execute(
                """
                SELECT feedback_id, operator_id, label, reason, add_whitelist, created_at
                FROM ti_feedback
                WHERE event_id = %s
                ORDER BY created_at DESC
                LIMIT 20
                """,
                (event_id,),
            )
            fbs = [
                {
                    "feedback_id": int(f[0]),
                    "operator_id": f[1],
                    "label": f[2],
                    "reason": f[3],
                    "add_whitelist": bool(f[4]),
                    "created_at": str(f[5]),
                }
                for f in cur.fetchall()
            ]

    triage_record = None
    if ev:
        triage_record = {
            "event_id": ev[0],
            "l1_decision": ev[1],
            "l1_score": ev[2],
            "verdict": ev[3],
            "confidence": ev[4],
            "severity": ev[5],
            "notified": bool(ev[6]),
            "verdict_json": ev[7] if isinstance(ev[7], dict) else {},
            "created_at": str(ev[8]),
        }
    print(
        json.dumps(
            {
                "alarm_id": args.alarm_id,
                "event_id": event_id,
                "facts": extracted["facts"],
                "alert_title": extracted["alert_title"],
                "source": extracted["source"],
                "category": extracted["category"],
                "ip": extracted["ip"],
                "log_time": alarm.get("log_time"),
                "triage_record": triage_record,
                "feedback_history": fbs,
            },
            ensure_ascii=False,
        )
    )


def cmd_feedback(args: argparse.Namespace) -> None:
    res = rag_triage.record_feedback_and_learn(
        alarm_id=args.alarm_id,
        label=args.label,
        reason=args.reason,
        operator_id=args.operator_id,
        add_whitelist=args.add_whitelist,
        whitelist_ttl_days=args.ttl_days,
    )
    disp_map = {"TP": "confirmed_tp", "FP": "marked_fp", "UNCERTAIN": "marked_uncertain"}
    disp_obj = {
        "disposition": disp_map.get(res["label"], "handled"),
        "action": f"webui_{res['label'].lower()}",
        "operator_id": args.operator_id,
        "reason": args.reason,
        "handled_at": datetime.now(timezone.utc).isoformat(),
    }
    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE ti_events
                SET verdict = %s,
                    verdict_confidence = 100,
                    verdict_json = COALESCE(verdict_json, '{}'::jsonb) || jsonb_build_object('human_disposition', %s::jsonb)
                WHERE event_id = %s
                """,
                (res["label"], json.dumps(disp_obj, ensure_ascii=False), res["event_id"]),
            )
        conn.commit()
    res["human_disposition"] = disp_obj
    print(json.dumps(res, ensure_ascii=False))


def cmd_ignore(args: argparse.Namespace) -> None:
    alarm = rag_triage.fetch_alarm_by_id(args.alarm_id)
    extracted = rag_triage.extract_facts(alarm)
    event_id = extracted["event_id"]
    reason = args.reason or "值班人在平台界面忽略该告警"

    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ti_feedback (event_id, operator_id, label, reason, add_whitelist)
                VALUES (%s, %s, 'FP', %s, FALSE)
                RETURNING feedback_id
                """,
                (event_id, args.operator_id, reason),
            )
            fb_id = int(cur.fetchone()[0])
            cur.execute(
                """
                INSERT INTO ti_source_weights (source, ioc_type, category, tp_count, fp_count, prior_precision, updated_at)
                VALUES (%s, 'alarm', %s, 0, 1, 1.0 / 3.0, now())
                ON CONFLICT (source, ioc_type, category) DO UPDATE SET
                    fp_count = ti_source_weights.fp_count + 1,
                    prior_precision = (ti_source_weights.tp_count + 1.0) / (ti_source_weights.tp_count + ti_source_weights.fp_count + 3.0),
                    updated_at = now()
                RETURNING tp_count, fp_count, prior_precision
                """,
                (extracted["source"], extracted["category"]),
            )
            w_tp, w_fp, w_prec = cur.fetchone()
            disp_obj = {
                "disposition": "ignored",
                "action": "webui_ignore",
                "operator_id": args.operator_id,
                "reason": reason,
                "handled_at": datetime.now(timezone.utc).isoformat(),
            }
            cur.execute(
                """
                UPDATE ti_events
                SET verdict = 'FP',
                    verdict_confidence = 100,
                    verdict_json = COALESCE(verdict_json, '{}'::jsonb) || jsonb_build_object('human_disposition', %s::jsonb)
                WHERE event_id = %s
                """,
                (json.dumps(disp_obj, ensure_ascii=False), event_id),
            )
        conn.commit()
    print(
        json.dumps(
            {
                "feedback_id": fb_id,
                "event_id": event_id,
                "human_disposition": disp_obj,
                "source_weight": {"tp_count": int(w_tp), "fp_count": int(w_fp), "prior_precision": round(float(w_prec), 4)},
            },
            ensure_ascii=False,
        )
    )


def cmd_recheck(args: argparse.Namespace) -> None:
    event_id = f"alarm-{args.alarm_id}"
    before = None
    with pg_store.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT verdict, verdict_confidence, verdict_json FROM ti_events WHERE event_id = %s ORDER BY created_at DESC LIMIT 1",
                (event_id,),
            )
            row = cur.fetchone()
            if row:
                vj = row[2] if isinstance(row[2], dict) else {}
                before = {
                    "verdict": row[0],
                    "confidence": row[1],
                    "summary": (vj.get("verified") or {}).get("summary"),
                }
    after = rag_triage.run_alarm_triage(args.alarm_id, operator_hints=args.hints)
    v = after.get("verified") or {}
    print(
        json.dumps(
            {
                "alarm_id": args.alarm_id,
                "event_id": event_id,
                "operator_hints": args.hints,
                "before": before,
                "after": {
                    "verdict": v.get("verdict"),
                    "confidence": v.get("confidence"),
                    "severity": v.get("severity"),
                    "grounding_passed": v.get("grounding_passed"),
                    "summary": v.get("summary"),
                    "uncertainties": v.get("uncertainties") or [],
                    "evidence": v.get("evidence") or [],
                },
            },
            ensure_ascii=False,
        )
    )


def cmd_triage_next(args: argparse.Namespace) -> None:
    target_id = args.alarm_id
    if not target_id:
        with pg_store.get_pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT event_id FROM ti_events WHERE event_id LIKE 'alarm-%'")
                existing = set()
                for (eid,) in cur.fetchall():
                    aid = _parse_alarm_id(str(eid))
                    if aid is not None:
                        existing.add(aid)
        with psycopg.connect("dbname=alarm_message user=qwang host=/var/run/postgresql") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM public.alarm_message WHERE category = '影响' ORDER BY id DESC LIMIT 1000")
                for (aid,) in cur.fetchall():
                    if int(aid) not in existing:
                        target_id = int(aid)
                        break
    if not target_id:
        print(json.dumps({"ok": False, "message": "所有「影响」类告警均已研判入库"}, ensure_ascii=False))
        return

    res = rag_triage.run_alarm_triage(target_id)
    feishu_res = None
    if args.push_feishu:
        alarm = rag_triage.fetch_alarm_by_id(target_id)
        extracted = rag_triage.extract_facts(alarm)
        feishu_res = feishu_notify.send_triage_card(
            extracted,
            {"hits": res.get("rag_hits") or []},
            res.get("verified"),
            dry_run=False,
        )
    print(
        json.dumps(
            {
                "ok": True,
                "alarm_id": target_id,
                "event_id": res.get("event_id"),
                "verified": res.get("verified"),
                "rag_hit_count": len(res.get("rag_hits") or []),
                "feishu_notify": feishu_res,
            },
            ensure_ascii=False,
        )
    )


def cmd_feishu_status(_args: argparse.Namespace) -> None:
    fcfg = feishu_notify.load_feishu_config()
    chats: List[Dict[str, Any]] = []
    chats_error = ""
    if fcfg.get("FEISHU_APP_ID") and fcfg.get("FEISHU_APP_SECRET"):
        try:
            chats = feishu_notify.list_bot_chats(fcfg)
        except Exception as exc:
            chats_error = str(exc)
    print(
        json.dumps(
            {
                "enabled": str(fcfg.get("FEISHU_NOTIFY_ENABLED", "true")).lower() in ("1", "true", "yes"),
                "receive_id": fcfg.get("FEISHU_RECEIVE_ID", ""),
                "receive_id_type": fcfg.get("FEISHU_RECEIVE_ID_TYPE", "chat_id"),
                "configured": bool(fcfg.get("FEISHU_APP_ID") and fcfg.get("FEISHU_APP_SECRET")),
                "chats": chats,
                "chats_error": chats_error,
            },
            ensure_ascii=False,
        )
    )


def cmd_feishu_config(args: argparse.Namespace) -> None:
    updates: Dict[str, str] = {}
    if args.enabled is not None:
        updates["FEISHU_NOTIFY_ENABLED"] = "true" if args.enabled.lower() in ("1", "true", "yes") else "false"
    if args.receive_id:
        updates["FEISHU_RECEIVE_ID"] = args.receive_id.strip()
    if args.receive_id_type:
        updates["FEISHU_RECEIVE_ID_TYPE"] = args.receive_id_type.strip()
    fcfg = _update_runtime_env(updates) if updates else feishu_notify.load_feishu_config()
    print(
        json.dumps(
            {
                "ok": True,
                "enabled": str(fcfg.get("FEISHU_NOTIFY_ENABLED", "true")).lower() in ("1", "true", "yes"),
                "receive_id": fcfg.get("FEISHU_RECEIVE_ID", ""),
                "receive_id_type": fcfg.get("FEISHU_RECEIVE_ID_TYPE", "chat_id"),
            },
            ensure_ascii=False,
        )
    )


def cmd_feishu_push(args: argparse.Namespace) -> None:
    alarm = rag_triage.fetch_alarm_by_id(args.alarm_id)
    extracted = rag_triage.extract_facts(alarm)
    event_id = extracted["event_id"]

    with pg_store.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT verdict_json FROM ti_events WHERE event_id = %s ORDER BY created_at DESC LIMIT 1", (event_id,))
            row = cur.fetchone()
    if row and isinstance(row[0], dict) and row[0].get("verified"):
        rag_hits = row[0].get("rag_hits") or []
        verified = row[0]["verified"]
    else:
        tri = rag_triage.run_alarm_triage(args.alarm_id)
        rag_hits = tri.get("rag_hits") or []
        verified = tri.get("verified")

    # Manual push from WebUI forces enabled=true for this explicit request
    fcfg = dict(feishu_notify.load_feishu_config())
    fcfg["FEISHU_NOTIFY_ENABLED"] = "true"
    # Ensure manual push even works if verdict was FP by passing a shallow copy with escalate_to_rex=True
    verified_push = dict(verified or {"event_id": event_id, "verdict": "UNCERTAIN", "confidence": 50, "severity": "medium", "summary": "人工触发推送", "grounding_passed": True})
    verified_push["escalate_to_rex"] = True

    res = feishu_notify.send_triage_card(
        extracted,
        {"hits": rag_hits},
        verified_push,
        dry_run=False,
        receive_id=args.receive_id or None,
        receive_id_type=args.receive_id_type or None,
        cfg=fcfg,
    )
    print(json.dumps(res, ensure_ascii=False))


def main() -> int:
    parser = argparse.ArgumentParser(description="WebUI backend ops for ti-oncall-workbench")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("summary").set_defaults(func=cmd_summary)

    p_ev = sub.add_parser("events")
    p_ev.add_argument("--status", default="all")
    p_ev.add_argument("--verdict", default="")
    p_ev.add_argument("--keyword", default="")
    p_ev.add_argument("--limit", type=int, default=30)
    p_ev.add_argument("--offset", type=int, default=0)
    p_ev.set_defaults(func=cmd_events)

    p_det = sub.add_parser("detail")
    p_det.add_argument("--alarm-id", type=int, required=True)
    p_det.set_defaults(func=cmd_detail)

    p_fb = sub.add_parser("feedback")
    p_fb.add_argument("--alarm-id", type=int, required=True)
    p_fb.add_argument("--label", required=True)
    p_fb.add_argument("--reason", required=True)
    p_fb.add_argument("--operator-id", default="webui-oncall")
    p_fb.add_argument("--add-whitelist", action="store_true")
    p_fb.add_argument("--ttl-days", type=int, default=7)
    p_fb.set_defaults(func=cmd_feedback)

    p_ig = sub.add_parser("ignore")
    p_ig.add_argument("--alarm-id", type=int, required=True)
    p_ig.add_argument("--reason", default="")
    p_ig.add_argument("--operator-id", default="webui-oncall")
    p_ig.set_defaults(func=cmd_ignore)

    p_rec = sub.add_parser("recheck")
    p_rec.add_argument("--alarm-id", type=int, required=True)
    p_rec.add_argument("--hints", required=True)
    p_rec.set_defaults(func=cmd_recheck)

    p_tn = sub.add_parser("triage-next")
    p_tn.add_argument("--alarm-id", type=int, default=0)
    p_tn.add_argument("--push-feishu", action="store_true")
    p_tn.set_defaults(func=cmd_triage_next)

    sub.add_parser("feishu-status").set_defaults(func=cmd_feishu_status)

    p_fc = sub.add_parser("feishu-config")
    p_fc.add_argument("--enabled", default=None)
    p_fc.add_argument("--receive-id", default="")
    p_fc.add_argument("--receive-id-type", default="")
    p_fc.set_defaults(func=cmd_feishu_config)

    p_fp = sub.add_parser("feishu-push")
    p_fp.add_argument("--alarm-id", type=int, required=True)
    p_fp.add_argument("--receive-id", default="")
    p_fp.add_argument("--receive-id-type", default="")
    p_fp.set_defaults(func=cmd_feishu_push)

    args = parser.parse_args()
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
