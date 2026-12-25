"""Feishu interactive card notification & bot chat discovery for AegisOps TI triage."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

TI_DIR = "/home/qwang/AegisOps/runtime/data/ti-learning"
if TI_DIR not in sys.path:
    sys.path.insert(0, TI_DIR)

import pg_store
import rag_triage

_FEISHU_API_BASE = "https://open.feishu.cn/open-apis"


def load_feishu_config() -> Dict[str, str]:
    cfg = rag_triage.load_config()
    for k in (
        "FEISHU_APP_ID",
        "FEISHU_APP_SECRET",
        "FEISHU_RECEIVE_ID",
        "FEISHU_RECEIVE_ID_TYPE",
        "FEISHU_NOTIFY_ENABLED",
    ):
        if os.environ.get(k):
            cfg[k] = os.environ[k]
    return cfg


def _feishu_http(
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    token: Optional[str] = None,
    timeout: float = 20.0,
    retries: int = 3,
) -> Dict[str, Any]:
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    url = _FEISHU_API_BASE + path
    last_exc: Optional[Exception] = None
    for attempt in range(1, max(1, retries) + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.0 * attempt)
    raise last_exc  # type: ignore[misc]


def get_tenant_access_token(app_id: str, app_secret: str) -> str:
    res = _feishu_http(
        "POST",
        "/auth/v3/tenant_access_token/internal",
        {"app_id": app_id, "app_secret": app_secret},
    )
    if res.get("code", 0) != 0 or not res.get("tenant_access_token"):
        raise RuntimeError(f"Feishu token failed: code={res.get('code')} msg={res.get('msg')}")
    return str(res["tenant_access_token"])


def list_bot_chats(cfg: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    cfg = cfg or load_feishu_config()
    app_id = cfg.get("FEISHU_APP_ID", "").strip()
    app_secret = cfg.get("FEISHU_APP_SECRET", "").strip()
    if not app_id or not app_secret:
        raise RuntimeError("Missing FEISHU_APP_ID or FEISHU_APP_SECRET")
    token = get_tenant_access_token(app_id, app_secret)
    res = _feishu_http("GET", "/im/v1/chats?page_size=50", token=token)
    if res.get("code", 0) != 0:
        raise RuntimeError(f"Feishu list chats failed: {res}")
    items = (res.get("data") or {}).get("items") or []
    return [
        {
            "chat_id": it.get("chat_id"),
            "name": it.get("name"),
            "description": it.get("description"),
            "chat_mode": it.get("chat_mode"),
        }
        for it in items
    ]


def build_triage_card(
    extracted: Dict[str, Any],
    rag_result: Dict[str, Any],
    verified: Dict[str, Any],
) -> Dict[str, Any]:
    """Build a Feishu Card JSON 2.0 interactive security triage card."""
    alarm_id = extracted.get("alarm_id")
    event_id = verified.get("event_id") or extracted.get("event_id", "unknown")
    verdict = str(verified.get("verdict") or "UNCERTAIN").upper()
    confidence = int(verified.get("confidence") or 0)
    severity = str(verified.get("severity") or "medium").lower()
    grounding_ok = bool(verified.get("grounding_passed", False))

    raw_alarm = extracted.get("raw_alarm") if isinstance(extracted.get("raw_alarm"), dict) else {}
    log_time = str(raw_alarm.get("log_time") or "")
    source = str(extracted.get("source") or "DI-SOC")
    category = str(extracted.get("category") or "-")
    title_text = str(extracted.get("alert_title") or event_id)
    host_ip = str(extracted.get("ip") or "-")
    raw_obj = raw_alarm.get("raw") if isinstance(raw_alarm.get("raw"), dict) else {}
    src_ip = str(raw_obj.get("details.src") or raw_obj.get("details.src_ip") or host_ip or "-")
    dst_ip = str(raw_obj.get("details.dest") or raw_obj.get("details.dst_ip") or raw_alarm.get("host_name") or source)
    event_type = str(raw_alarm.get("event_type") or "-")
    summary = str(verified.get("summary") or "暂无研判摘要")

    sev_map = {
        "critical": ("危急", "red", "red"),
        "high": ("高危", "orange", "orange"),
        "medium": ("中危", "yellow", "yellow"),
        "low": ("低危", "blue", "blue"),
    }
    sev_cn, sev_tag_color, header_template = sev_map.get(severity, ("中危", "yellow", "yellow"))

    verdict_tag_map = {
        "TP": "AI · 确认威胁",
        "FP": "AI · 疑似误报",
        "UNCERTAIN": "AI · 待人工核实",
    }
    verdict_tag = verdict_tag_map.get(verdict, f"AI · {verdict}")

    # Evidence numbered list
    ev_items = verified.get("evidence") or []
    if ev_items:
        ev_lines = [f"{i}. `[{it.get('ref', '?')}]` {it.get('claim', '')}" for i, it in enumerate(ev_items[:6], start=1)]
        ev_text = "\n".join(ev_lines)
    else:
        ev_text = "暂无显式证据条目"

    unc_items = verified.get("uncertainties") or []
    unc_text = "；".join(str(u) for u in unc_items[:4]) if unc_items else "无明显证据缺口"

    act_items = verified.get("recommended_actions") or []
    act_text = "；".join(str(a) for a in act_items[:4]) if act_items else "请人工核查告警详情"

    rag_hits = rag_result.get("hits") or []
    if rag_hits:
        rag_lines = [
            f"- **[{h.get('ref')}] {h.get('title')}**（`{h.get('kb')}`，相似度 `{h.get('similarity')}`）"
            for h in rag_hits[:4]
        ]
        rag_md = "\n".join(rag_lines)
    else:
        rag_md = "- 本次未命中高于阈值的 MaxKB 知识库分段"

    def _btn(label: str, action: str, btn_type: str = "default") -> Dict[str, Any]:
        return {
            "tag": "button",
            "text": {"tag": "plain_text", "content": label},
            "type": btn_type,
            "width": "fill",
            "behaviors": [
                {
                    "type": "callback",
                    "value": {
                        "action": action,
                        "alarm_id": alarm_id,
                        "event_id": event_id,
                    },
                }
            ],
        }

    # Nested collapsible panel: 证据详情 · 更多处置
    detail_panel = {
        "tag": "collapsible_panel",
        "expanded": False,
        "padding": "6px 0px 0px 0px",
        "header": {
            "title": {
                "tag": "plain_text",
                "content": "证据详情 · 更多处置",
                "text_color": "grey",
            },
            "vertical_align": "center",
            "icon": {
                "tag": "standard_icon",
                "token": "down-small-ccm_outlined",
                "color": "grey",
                "size": "14px 14px",
            },
            "icon_position": "right",
            "icon_expanded_angle": -180,
        },
        "elements": [
            {
                "tag": "markdown",
                "content": (
                    f"置信度 **{confidence}%** · 防幻觉反查：{'✅ 通过' if grounding_ok else '⚠️ 拦截升级'}\n"
                    f"**来源 / 类型**：{source} / {category}（`{event_type}`）\n"
                    f"**证据**：\n{ev_text}\n"
                    f"**证据缺口**：{unc_text}\n"
                    f"**建议处置**：{act_text}"
                ),
            },
            {
                "tag": "column_set",
                "flex_mode": "bisect",
                "horizontal_spacing": "8px",
                "columns": [
                    {"tag": "column", "width": "weighted", "weight": 1, "elements": [_btn("忽略", "ignore", "default")]},
                    {"tag": "column", "width": "weighted", "weight": 1, "elements": [_btn("需拆分/复核", "recheck", "default")]},
                ],
            },
        ],
    }

    # Main event collapsible card (warm tint matching reference)
    event_panel = {
        "tag": "collapsible_panel",
        "expanded": True,
        "background_color": "orange-50",
        "padding": "12px",
        "border": {"color": "orange-200", "corner_radius": "8px"},
        "header": {
            "title": {
                "tag": "markdown",
                "content": f"**{title_text}**",
            },
            "vertical_align": "center",
            "icon": {
                "tag": "standard_icon",
                "token": "down-small-ccm_outlined",
                "color": "grey",
                "size": "16px 16px",
            },
            "icon_position": "right",
            "icon_expanded_angle": -180,
        },
        "elements": [
            {
                "tag": "markdown",
                "content": (
                    f"<text_tag color='{sev_tag_color}'>{sev_cn}</text_tag> "
                    f"<text_tag color='neutral'>{verdict_tag}</text_tag> "
                    f"<text_tag color='blue'>待处置</text_tag>\n"
                    f"**关联主机/源**：`{src_ip}`\n"
                    f"**目标/来源应用**：`{dst_ip}`（事件 `{event_id}`）\n"
                    f"**研判摘要**：{summary}"
                ),
            },
            {
                "tag": "column_set",
                "flex_mode": "bisect",
                "horizontal_spacing": "8px",
                "columns": [
                    {"tag": "column", "width": "weighted", "weight": 1, "elements": [_btn("确认威胁", "confirm_tp", "danger")]},
                    {"tag": "column", "width": "weighted", "weight": 1, "elements": [_btn("标记误报", "mark_fp", "default")]},
                ],
            },
            detail_panel,
        ],
    }

    # Overall conclusion panel
    conclusion_panel = {
        "tag": "collapsible_panel",
        "expanded": True,
        "padding": "4px 0px",
        "header": {
            "title": {"tag": "plain_text", "content": "总体结论", "text_size": "normal"},
            "vertical_align": "center",
            "icon": {
                "tag": "standard_icon",
                "token": "down-small-ccm_outlined",
                "color": "grey",
                "size": "14px 14px",
            },
            "icon_position": "right",
            "icon_expanded_angle": -180,
        },
        "elements": [
            {
                "tag": "markdown",
                "content": f"**核心上报**：{summary}",
            }
        ],
    }

    # Data limitations panel
    limitations_panel = {
        "tag": "collapsible_panel",
        "expanded": False,
        "padding": "4px 0px",
        "header": {
            "title": {"tag": "plain_text", "content": "数据限制与反馈指引", "text_color": "grey"},
            "vertical_align": "center",
            "icon": {
                "tag": "standard_icon",
                "token": "down-small-ccm_outlined",
                "color": "grey",
                "size": "14px 14px",
            },
            "icon_position": "right",
            "icon_expanded_angle": -180,
        },
        "elements": [
            {
                "tag": "markdown",
                "content": (
                    f"- **闭世界防幻觉约束**：仅引用告警事实 `[E*]` 与 MaxKB 检索证据 `[K*]`，未接入资产库前不臆断主机归属。\n"
                    f"- **快捷反馈**：在群内 `@飞书知识库 #{event_id} 确认真事件/误报，原因：...` 或直接私聊机器人回复，自动写入 PG 与 MaxKB 知识库。"
                ),
            }
        ],
    }

    return {
        "schema": "2.0",
        "config": {
            "wide_screen_mode": True,
            "update_multi": True,
        },
        "header": {
            "template": header_template,
            "title": {"tag": "plain_text", "content": "🔐 安全告警研判"},
        },
        "body": {
            "elements": [
                {
                    "tag": "markdown",
                    "content": (
                        f"<font color='grey'>{log_time or '实时研判'}</font>\n"
                        f"**1 条重点告警 · 1 个重点事件**\n"
                        f"<font color='grey'>重点事件：{sev_cn} 1  |  待处置 1 · 已处置 0</font>"
                    ),
                },
                conclusion_panel,
                {
                    "tag": "markdown",
                    "content": f"<font color='grey'>独立内网事件 · 1</font>",
                },
                event_panel,
                {"tag": "hr"},
                {
                    "tag": "markdown",
                    "content": f"**MaxKB 命中参考 / 关联线索**\n{rag_md}",
                },
                limitations_panel,
            ]
        },
    }


def _mark_event_notified(event_id: str) -> None:
    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE ti_events SET notified = TRUE WHERE event_id = %s", (event_id,))
        conn.commit()


def send_triage_card(
    extracted: Dict[str, Any],
    rag_result: Dict[str, Any],
    verified: Optional[Dict[str, Any]],
    *,
    dry_run: bool = False,
    receive_id: Optional[str] = None,
    receive_id_type: Optional[str] = None,
    cfg: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    if not verified:
        return {"sent": False, "reason": "skipped_no_verdict"}

    verdict = str(verified.get("verdict") or "").upper()
    escalate = bool(verified.get("escalate_to_rex", False))
    if verdict == "FP" and not escalate:
        return {"sent": False, "reason": "skipped_fp"}

    cfg = cfg or load_feishu_config()
    card = build_triage_card(extracted, rag_result, verified)
    if dry_run:
        return {"sent": False, "dry_run": True, "card_title": card["header"]["title"]["content"], "card": card}

    if str(cfg.get("FEISHU_NOTIFY_ENABLED", "true")).lower() not in ("1", "true", "yes"):
        return {"sent": False, "reason": "notify_disabled"}

    app_id = cfg.get("FEISHU_APP_ID", "").strip()
    app_secret = cfg.get("FEISHU_APP_SECRET", "").strip()
    receive_id = (receive_id or cfg.get("FEISHU_RECEIVE_ID", "")).strip()
    receive_id_type = (receive_id_type or cfg.get("FEISHU_RECEIVE_ID_TYPE", "chat_id")).strip() or "chat_id"

    if not app_id or not app_secret or not receive_id:
        return {
            "sent": False,
            "reason": "feishu_credentials_not_configured",
            "missing": [
                k
                for k, v in (
                    ("FEISHU_APP_ID", app_id),
                    ("FEISHU_APP_SECRET", app_secret),
                    ("FEISHU_RECEIVE_ID", receive_id),
                )
                if not v
            ],
        }

    token = get_tenant_access_token(app_id, app_secret)
    qs = urllib.parse.urlencode({"receive_id_type": receive_id_type})
    res = _feishu_http(
        "POST",
        f"/im/v1/messages?{qs}",
        {
            "receive_id": receive_id,
            "msg_type": "interactive",
            "content": json.dumps(card, ensure_ascii=False),
        },
        token=token,
    )
    if res.get("code", 0) != 0:
        raise RuntimeError(f"Feishu send card failed: code={res.get('code')} msg={res.get('msg')}")

    _mark_event_notified(verified.get("event_id") or extracted.get("event_id", ""))
    return {
        "sent": True,
        "message_id": (res.get("data") or {}).get("message_id"),
        "receive_id": receive_id,
    }


def list_chat_members(chat_id: str, cfg: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """List members (name + open_id) in a Feishu group chat for DM targeting."""
    cfg = cfg or load_feishu_config()
    token = get_tenant_access_token(cfg["FEISHU_APP_ID"].strip(), cfg["FEISHU_APP_SECRET"].strip())
    qs = urllib.parse.urlencode({"member_id_type": "open_id", "page_size": 50})
    res = _feishu_http("GET", f"/im/v1/chats/{urllib.parse.quote(chat_id, safe='')}/members?{qs}", token=token)
    if res.get("code", 0) != 0:
        raise RuntimeError(f"Feishu list members failed: {res}")
    items = (res.get("data") or {}).get("items") or []
    return [
        {
            "open_id": it.get("member_id"),
            "name": it.get("name"),
            "member_id_type": it.get("member_id_type"),
        }
        for it in items
    ]


def send_dm_text(open_id: str, text_msg: str, cfg: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Send a direct text message to a user by open_id."""
    cfg = cfg or load_feishu_config()
    token = get_tenant_access_token(cfg["FEISHU_APP_ID"].strip(), cfg["FEISHU_APP_SECRET"].strip())
    qs = urllib.parse.urlencode({"receive_id_type": "open_id"})
    res = _feishu_http(
        "POST",
        f"/im/v1/messages?{qs}",
        {
            "receive_id": open_id,
            "msg_type": "text",
            "content": json.dumps({"text": text_msg}, ensure_ascii=False),
        },
        token=token,
    )
    if res.get("code", 0) != 0:
        raise RuntimeError(f"Feishu send DM failed: code={res.get('code')} msg={res.get('msg')}")
    return {"sent": True, "message_id": (res.get("data") or {}).get("message_id"), "open_id": open_id}
