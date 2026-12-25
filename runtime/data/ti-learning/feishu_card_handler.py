"""Feishu Card 2.0 (card.action.trigger) callback processor for AegisOps TI learning."""

from __future__ import annotations

import json
import sys
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

TI_DIR = "/home/qwang/AegisOps/runtime/data/ti-learning"
if TI_DIR not in sys.path:
    sys.path.insert(0, TI_DIR)

import feishu_notify
import pg_store
import rag_triage
from psycopg.types.json import Jsonb

_LOG_PATH = Path("/home/qwang/AegisOps/runtime/data/ti-learning/feishu_card_handler.log")


def _log(event: str, payload: Dict[str, Any]) -> None:
    try:
        line = json.dumps(
            {"ts": datetime.now(timezone.utc).isoformat(), "event": event, **payload},
            ensure_ascii=False,
        )
        with _LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _update_ti_event_disposition(
    event_id: str,
    *,
    verdict: Optional[str],
    confidence: Optional[int],
    disposition: str,
    operator_id: str,
    action: str,
) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    disp_obj = {
        "disposition": disposition,
        "action": action,
        "operator_id": operator_id,
        "handled_at": now_iso,
    }
    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            if verdict is not None and confidence is not None:
                cur.execute(
                    """
                    UPDATE ti_events
                    SET verdict = %s,
                        verdict_confidence = %s,
                        verdict_json = COALESCE(verdict_json, '{}'::jsonb) || jsonb_build_object('human_disposition', %s::jsonb)
                    WHERE event_id = %s
                    """,
                    (verdict, confidence, json.dumps(disp_obj, ensure_ascii=False), event_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE ti_events
                    SET verdict_json = COALESCE(verdict_json, '{}'::jsonb) || jsonb_build_object('human_disposition', %s::jsonb)
                    WHERE event_id = %s
                    """,
                    (json.dumps(disp_obj, ensure_ascii=False), event_id),
                )
        conn.commit()


def _record_pg_only_feedback(
    alarm_id: int,
    label: str,
    reason: str,
    operator_id: str,
    *,
    update_weight: bool,
) -> Dict[str, Any]:
    alarm = rag_triage.fetch_alarm_by_id(alarm_id)
    extracted = rag_triage.extract_facts(alarm)
    event_id = extracted["event_id"]

    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ti_feedback (event_id, operator_id, label, reason, add_whitelist)
                VALUES (%s, %s, %s, %s, FALSE)
                RETURNING feedback_id
                """,
                (event_id, operator_id, label, reason),
            )
            feedback_id = int(cur.fetchone()[0])

            weight_out = None
            if update_weight and label in ("TP", "FP"):
                tp_inc = 1 if label == "TP" else 0
                fp_inc = 1 if label == "FP" else 0
                cur.execute(
                    """
                    INSERT INTO ti_source_weights (source, ioc_type, category, tp_count, fp_count, prior_precision, updated_at)
                    VALUES (%s, 'alarm', %s, %s, %s, (%s + 1.0) / (%s + %s + 2.0), now())
                    ON CONFLICT (source, ioc_type, category) DO UPDATE SET
                        tp_count = ti_source_weights.tp_count + EXCLUDED.tp_count,
                        fp_count = ti_source_weights.fp_count + EXCLUDED.fp_count,
                        prior_precision = (ti_source_weights.tp_count + EXCLUDED.tp_count + 1.0)
                                        / (ti_source_weights.tp_count + EXCLUDED.tp_count + ti_source_weights.fp_count + EXCLUDED.fp_count + 2.0),
                        updated_at = now()
                    RETURNING tp_count, fp_count, prior_precision
                    """,
                    (extracted["source"], extracted["category"], tp_inc, fp_inc, tp_inc, tp_inc, fp_inc),
                )
                w_tp, w_fp, w_prec = cur.fetchone()
                weight_out = {"tp_count": w_tp, "fp_count": w_fp, "prior_precision": round(float(w_prec), 4)}
        conn.commit()
    return {"feedback_id": feedback_id, "event_id": event_id, "source_weight": weight_out}


def _patch_feishu_card(open_message_id: str, card: Dict[str, Any]) -> None:
    if not open_message_id:
        return
    cfg = feishu_notify.load_feishu_config()
    token = feishu_notify.get_tenant_access_token(cfg["FEISHU_APP_ID"].strip(), cfg["FEISHU_APP_SECRET"].strip())
    feishu_notify._feishu_http(
        "PATCH",
        f"/im/v1/messages/{open_message_id}",
        {"content": json.dumps(card, ensure_ascii=False)},
        token=token,
    )


def _build_status_card(alarm_id: int, event_id: str, status_tag: str, status_color: str, note_text: str) -> Optional[Dict[str, Any]]:
    """Rebuild the Card 2.0 for this alarm with updated disposition status."""
    try:
        alarm = rag_triage.fetch_alarm_by_id(alarm_id)
        extracted = rag_triage.extract_facts(alarm)
        with pg_store.get_pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT verdict_json FROM ti_events WHERE event_id = %s ORDER BY created_at DESC LIMIT 1",
                    (event_id,),
                )
                row = cur.fetchone()
        vj = (row[0] if row and isinstance(row[0], dict) else {})
        rag_hits = vj.get("rag_hits") or []
        verified = dict(vj.get("verified") or {"event_id": event_id, "verdict": "UNCERTAIN", "confidence": 50, "severity": "medium", "summary": note_text, "grounding_passed": True})
        card = feishu_notify.build_triage_card(extracted, {"hits": rag_hits}, verified)
        # Update top summary & status tag in-place
        raw_str = json.dumps(card, ensure_ascii=False)
        raw_str = raw_str.replace("待处置 1 · 已处置 0", "待处置 0 · 已处置 1")
        raw_str = raw_str.replace(
            "<text_tag color='blue'>待处置</text_tag>",
            f"<text_tag color='{status_color}'>{status_tag}</text_tag>",
        )
        updated = json.loads(raw_str)
        updated["body"]["elements"].append(
            {"tag": "markdown", "content": f"<font color='grey'>✅ {note_text}</font>"}
        )
        return updated
    except Exception as exc:
        _log("build_status_card_error", {"alarm_id": alarm_id, "error": str(exc)})
        return None


def _process_action_async(
    action: str,
    alarm_id: int,
    event_id: str,
    operator_id: str,
    open_message_id: str,
) -> None:
    try:
        if action == "confirm_tp":
            res = rag_triage.record_feedback_and_learn(
                alarm_id=alarm_id,
                label="TP",
                reason="值班人通过飞书卡片点击「确认威胁」",
                operator_id=operator_id,
                add_whitelist=False,
            )
            _update_ti_event_disposition(
                event_id,
                verdict="TP",
                confidence=100,
                disposition="confirmed_tp",
                operator_id=operator_id,
                action=action,
            )
            _log("action_done", {"action": action, "alarm_id": alarm_id, "result": res})
        elif action == "mark_fp":
            res = rag_triage.record_feedback_and_learn(
                alarm_id=alarm_id,
                label="FP",
                reason="值班人通过飞书卡片点击「标记误报」",
                operator_id=operator_id,
                add_whitelist=False,
            )
            _update_ti_event_disposition(
                event_id,
                verdict="FP",
                confidence=100,
                disposition="marked_fp",
                operator_id=operator_id,
                action=action,
            )
            _log("action_done", {"action": action, "alarm_id": alarm_id, "result": res})
        elif action == "ignore":
            res = _record_pg_only_feedback(
                alarm_id,
                "FP",
                "值班人通过飞书卡片点击「忽略」",
                operator_id,
                update_weight=True,
            )
            _update_ti_event_disposition(
                event_id,
                verdict="FP",
                confidence=100,
                disposition="ignored",
                operator_id=operator_id,
                action=action,
            )
            _log("action_done", {"action": action, "alarm_id": alarm_id, "result": res})
        elif action == "recheck":
            res_fb = _record_pg_only_feedback(
                alarm_id,
                "UNCERTAIN",
                "值班人通过飞书卡片点击「需拆分/复核」",
                operator_id,
                update_weight=False,
            )
            res_tri = rag_triage.run_alarm_triage(alarm_id, operator_hints="值班人请求重新复核该告警")
            _log("action_done", {"action": action, "alarm_id": alarm_id, "fb": res_fb, "verdict": (res_tri.get("verified") or {}).get("verdict")})
            new_card = _build_status_card(
                alarm_id,
                event_id,
                f"已复核 · {(res_tri.get('verified') or {}).get('verdict', 'UNCERTAIN')}",
                "orange",
                f"已完成二次复核（操作人：{operator_id}）",
            )
            if new_card and open_message_id:
                _patch_feishu_card(open_message_id, new_card)
    except Exception as exc:
        _log("action_error", {"action": action, "alarm_id": alarm_id, "error": str(exc), "tb": traceback.format_exc()[-600:]})


def handle_card_action(data: Dict[str, Any]) -> Dict[str, Any]:
    """Synchronously return toast + updated card (<3s), and persist PG + MaxKB asynchronously."""
    event = data.get("event") or {}
    action_obj = event.get("action") or {}
    val = action_obj.get("value") or {}
    if isinstance(val, str):
        try:
            val = json.loads(val)
        except Exception:
            val = {}

    act = str(val.get("action") or "").strip()
    raw_aid = val.get("alarm_id")
    event_id = str(val.get("event_id") or (f"alarm-{raw_aid}" if raw_aid is not None else ""))
    operator_id = str((event.get("operator") or {}).get("open_id") or "feishu-oncall")
    open_message_id = str((event.get("context") or {}).get("open_message_id") or "")

    _log("card_action_received", {"action": act, "alarm_id": raw_aid, "event_id": event_id, "operator_id": operator_id, "open_message_id": open_message_id})

    if raw_aid is None or act not in {"confirm_tp", "mark_fp", "ignore", "recheck"}:
        return {"toast": {"type": "warning", "content": f"未识别的卡片操作：{act}"}}

    alarm_id = int(raw_aid)
    meta = {
        "confirm_tp": ("已确认威胁，正在写入 PG 并同步 MaxKB 知识库", "已处置 · 确认威胁", "red", f"已确认威胁（操作人：{operator_id}，已写入 PG 与 MaxKB）"),
        "mark_fp": ("已标记误报，正在写入 PG 并同步 MaxKB 知识库", "已处置 · 已标误报", "green", f"已标记误报（操作人：{operator_id}，已写入 PG 与 MaxKB）"),
        "ignore": ("已忽略该告警并更新来源权重", "已处置 · 已忽略", "neutral", f"已忽略该告警（操作人：{operator_id}，已记录 PG）"),
        "recheck": ("已触发二次复核，完成后自动刷新卡片", "复核中...", "orange", f"值班人请求复核（操作人：{operator_id}），正在重新研判..."),
    }
    toast_msg, status_tag, status_color, note_text = meta[act]

    threading.Thread(
        target=_process_action_async,
        args=(act, alarm_id, event_id, operator_id, open_message_id),
        daemon=True,
    ).start()

    resp: Dict[str, Any] = {"toast": {"type": "success", "content": toast_msg}}
    updated_card = _build_status_card(alarm_id, event_id, status_tag, status_color, note_text)
    if updated_card:
        resp["card"] = {"type": "raw", "data": updated_card}
    return resp
