"""Page-scoped backend API handlers for ti-oncall-workbench (stdlib only)."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List

_PY = "/home/qwang/AegisOps/.venv/bin/python"
_OPS = "/home/qwang/AegisOps/runtime/data/ti-learning/webui_ops.py"


def _operator_from_ctx(ctx: Any) -> str:
    user = getattr(ctx, "user", None)
    if user is None:
        return "webui-oncall"
    if isinstance(user, dict):
        return str(user.get("username") or user.get("name") or user.get("id") or "webui-oncall")
    for attr in ("username", "name", "email", "id"):
        val = getattr(user, attr, None)
        if val:
            return str(val)
    return "webui-oncall"


async def _run_ops(args: List[str], timeout_s: float = 55.0) -> Dict[str, Any]:
    proc = await asyncio.create_subprocess_exec(
        _PY,
        _OPS,
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.communicate()
        return {"ok": False, "error": f"操作超时（>{int(timeout_s)}s）"}

    out_text = stdout.decode("utf-8", errors="replace").strip()
    err_text = stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        return {"ok": False, "error": err_text or out_text or f"exit_code={proc.returncode}"}
    if not out_text:
        return {"ok": True}
    try:
        return json.loads(out_text)
    except Exception:
        # Handle occasional leading log lines before JSON
        idx = out_text.find("{")
        if idx >= 0:
            try:
                return json.loads(out_text[idx:])
            except Exception:
                pass
        return {"ok": False, "error": f"非预期输出: {out_text[:300]}"}


async def get_summary(ctx: Any, request: Any) -> Dict[str, Any]:
    return await _run_ops(["summary"], timeout_s=12.0)


async def list_events(ctx: Any, request: Any) -> Dict[str, Any]:
    q = request.query_params
    args = [
        "events",
        "--status", str(q.get("status") or "all"),
        "--verdict", str(q.get("verdict") or ""),
        "--keyword", str(q.get("keyword") or ""),
        "--limit", str(q.get("limit") or "30"),
        "--offset", str(q.get("offset") or "0"),
    ]
    return await _run_ops(args, timeout_s=12.0)


async def get_event_detail(ctx: Any, request: Any) -> Dict[str, Any]:
    alarm_id = request.query_params.get("alarm_id")
    if not alarm_id:
        return {"ok": False, "error": "缺少 alarm_id 参数"}
    return await _run_ops(["detail", "--alarm-id", str(int(alarm_id))], timeout_s=12.0)


async def submit_feedback(ctx: Any, request: Any) -> Dict[str, Any]:
    body = await request.json()
    alarm_id = body.get("alarm_id")
    label = str(body.get("label") or "").strip().upper()
    reason = str(body.get("reason") or "").strip()
    if not alarm_id or label not in ("TP", "FP", "UNCERTAIN"):
        return {"ok": False, "error": "参数无效：需提供 alarm_id 与 label (TP/FP/UNCERTAIN)"}
    if not reason:
        reason = f"值班人在平台界面标记为 {label}"
    args = [
        "feedback",
        "--alarm-id", str(int(alarm_id)),
        "--label", label,
        "--reason", reason,
        "--operator-id", _operator_from_ctx(ctx),
        "--ttl-days", str(int(body.get("ttl_days") or 7)),
    ]
    if body.get("add_whitelist"):
        args.append("--add-whitelist")
    return await _run_ops(args, timeout_s=55.0)


async def ignore_event(ctx: Any, request: Any) -> Dict[str, Any]:
    body = await request.json()
    alarm_id = body.get("alarm_id")
    if not alarm_id:
        return {"ok": False, "error": "缺少 alarm_id"}
    args = [
        "ignore",
        "--alarm-id", str(int(alarm_id)),
        "--reason", str(body.get("reason") or "值班人在平台界面忽略该告警"),
        "--operator-id", _operator_from_ctx(ctx),
    ]
    return await _run_ops(args, timeout_s=12.0)


async def recheck_event(ctx: Any, request: Any) -> Dict[str, Any]:
    body = await request.json()
    alarm_id = body.get("alarm_id")
    hints = str(body.get("hints") or "").strip()
    if not alarm_id or not hints:
        return {"ok": False, "error": "需提供 alarm_id 与补充线索 hints"}
    return await _run_ops(
        ["recheck", "--alarm-id", str(int(alarm_id)), "--hints", hints],
        timeout_s=85.0,
    )


async def triage_next(ctx: Any, request: Any) -> Dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    args = ["triage-next"]
    if body.get("alarm_id"):
        args.extend(["--alarm-id", str(int(body["alarm_id"]))])
    if body.get("push_feishu"):
        args.append("--push-feishu")
    return await _run_ops(args, timeout_s=85.0)


async def get_feishu_status(ctx: Any, request: Any) -> Dict[str, Any]:
    return await _run_ops(["feishu-status"], timeout_s=18.0)


async def save_feishu_config(ctx: Any, request: Any) -> Dict[str, Any]:
    body = await request.json()
    args = ["feishu-config"]
    if "enabled" in body:
        args.extend(["--enabled", "true" if body["enabled"] else "false"])
    if body.get("receive_id"):
        args.extend(["--receive-id", str(body["receive_id"]).strip()])
    if body.get("receive_id_type"):
        args.extend(["--receive-id-type", str(body["receive_id_type"]).strip()])
    return await _run_ops(args, timeout_s=12.0)


async def push_feishu_card(ctx: Any, request: Any) -> Dict[str, Any]:
    body = await request.json()
    alarm_id = body.get("alarm_id")
    if not alarm_id:
        return {"ok": False, "error": "缺少 alarm_id"}
    args = ["feishu-push", "--alarm-id", str(int(alarm_id))]
    if body.get("receive_id"):
        args.extend(["--receive-id", str(body["receive_id"]).strip()])
    if body.get("receive_id_type"):
        args.extend(["--receive-id-type", str(body["receive_id_type"]).strip()])
    return await _run_ops(args, timeout_s=55.0)
