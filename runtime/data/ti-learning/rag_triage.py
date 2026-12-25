"""Anti-hallucination alarm triage pipeline with MaxKB RAG & PG closed-loop learning."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TI_DIR = "/home/qwang/AegisOps/runtime/data/ti-learning"
if TI_DIR not in sys.path:
    sys.path.insert(0, TI_DIR)

import pg_store
from psycopg.types.json import Jsonb

_RUNTIME_ENV_FILE = Path("/home/qwang/.config/ti-learning/runtime.env")
_IPV4_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")
_REF_RE = re.compile(r"\b([EK]\d+)\b")


def load_config() -> Dict[str, str]:
    cfg: Dict[str, str] = {}
    if _RUNTIME_ENV_FILE.is_file():
        for raw_line in _RUNTIME_ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
    for k in (
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_MODEL",
        "MAXKB_BASE_URL",
        "MAXKB_WORKSPACE",
        "MAXKB_USERNAME",
        "MAXKB_PASSWORD",
        "MAXKB_API_KEY",
        "MAXKB_SOP_KB_ID",
        "MAXKB_SOP_DOC_ID",
        "MAXKB_FB_KB_ID",
        "MAXKB_FB_DOC_ID",
        "ALARM_GATEWAY_URL",
    ):
        if os.environ.get(k):
            cfg[k] = os.environ[k]
    return cfg


def _http_json(
    method: str,
    url: str,
    body: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 45.0,
    retries: int = 3,
) -> Dict[str, Any]:
    import time as _time
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    last_exc: Optional[Exception] = None
    for attempt in range(1, max(1, retries) + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                _time.sleep(1.0 * attempt)
    raise last_exc  # type: ignore[misc]


_MAXKB_TOKEN_CACHE = Path("/home/qwang/.config/ti-learning/maxkb_token.json")


class MaxKBClient:
    """Minimal REST client for MaxKB v2 knowledge bases with persistent token cache."""

    def __init__(self, cfg: Optional[Dict[str, str]] = None) -> None:
        self.cfg = cfg or load_config()
        self.base = self.cfg["MAXKB_BASE_URL"].rstrip("/")
        self.workspace = self.cfg.get("MAXKB_WORKSPACE", "default")
        self._token: Optional[str] = self._load_cached_token()

    def _load_cached_token(self) -> Optional[str]:
        try:
            if _MAXKB_TOKEN_CACHE.is_file():
                data = json.loads(_MAXKB_TOKEN_CACHE.read_text(encoding="utf-8"))
                tok = str(data.get("token") or "").strip()
                if tok:
                    return tok
        except Exception:
            pass
        return None

    def _save_cached_token(self, token: str) -> None:
        try:
            _MAXKB_TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
            _MAXKB_TOKEN_CACHE.write_text(json.dumps({"token": token}), encoding="utf-8")
            os.chmod(_MAXKB_TOKEN_CACHE, 0o600)
        except Exception:
            pass

    def _login(self) -> str:
        res = _http_json(
            "POST",
            f"{self.base}/user/login",
            {
                "username": self.cfg["MAXKB_USERNAME"],
                "password": self.cfg["MAXKB_PASSWORD"],
            },
            timeout=20.0,
        )
        token = (res.get("data") or {}).get("token")
        if not token:
            raise RuntimeError(f"MaxKB login failed: {res}")
        self._token = token
        self._save_cached_token(token)
        return token

    def _call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 60.0) -> Dict[str, Any]:
        api_key = (self.cfg.get("MAXKB_API_KEY") or "").strip()
        if api_key:
            headers = {"Authorization": f"Bearer {api_key}"}
            return _http_json(method, f"{self.base}{path}", body=body, headers=headers, timeout=timeout)
        if not self._token:
            self._login()
        headers = {"Authorization": f"Bearer {self._token}"}
        res = _http_json(method, f"{self.base}{path}", body=body, headers=headers, timeout=timeout)
        if res.get("code") in (401, 1002):
            self._login()
            headers = {"Authorization": f"Bearer {self._token}"}
            res = _http_json(method, f"{self.base}{path}", body=body, headers=headers, timeout=timeout)
        return res

    def hit_test(
        self,
        kb_id: str,
        query_text: str,
        *,
        top_number: int = 3,
        similarity: float = 0.55,
        search_mode: str = "blend",
    ) -> List[Dict[str, Any]]:
        res = self._call(
            "POST",
            f"/workspace/{self.workspace}/knowledge/{kb_id}/hit_test",
            {
                "query_text": query_text,
                "top_number": top_number,
                "similarity": similarity,
                "search_mode": search_mode,
            },
            timeout=60.0,
        )
        if res.get("code") != 200:
            raise RuntimeError(f"MaxKB hit_test error: {res}")
        return list(res.get("data") or [])

    def add_feedback_paragraph(
        self,
        title: str,
        content: str,
        *,
        label: str,
        dedup_similarity: float = 0.92,
    ) -> Dict[str, Any]:
        fb_kb_id = self.cfg["MAXKB_FB_KB_ID"]
        fb_doc_id = self.cfg["MAXKB_FB_DOC_ID"]

        # Deduplication check before inserting new feedback case
        existing = self.hit_test(fb_kb_id, f"{title}\n{content}", top_number=2, similarity=dedup_similarity)
        for item in existing:
            ex_title = str(item.get("title") or "")
            if ex_title.startswith(f"[{label}]"):
                return {
                    "action": "dedup_skipped",
                    "paragraph_id": item.get("id"),
                    "similarity": item.get("similarity"),
                }

        res = self._call(
            "POST",
            f"/workspace/{self.workspace}/knowledge/{fb_kb_id}/document/{fb_doc_id}/paragraph",
            {
                "title": title,
                "content": content,
                "problem_list": [],
            },
            timeout=60.0,
        )
        if res.get("code") != 200:
            raise RuntimeError(f"MaxKB add paragraph failed: {res}")
        return {
            "action": "created",
            "paragraph_id": (res.get("data") or {}).get("id"),
        }


# ---------------------------------------------------------------------------
# Stage 1: Pull alarm from alarm-pg-gateway & extract numbered facts [E1..En]
# ---------------------------------------------------------------------------
def fetch_alarm_by_id(alarm_id: int, cfg: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    cfg = cfg or load_config()
    base = cfg.get("ALARM_GATEWAY_URL", "http://127.0.0.1:8910").rstrip("/")
    return _http_json("GET", f"{base}/v1/alarms/{alarm_id}", timeout=15.0)


def pull_alarms(after_id: int = 0, limit: int = 10, cfg: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    cfg = cfg or load_config()
    base = cfg.get("ALARM_GATEWAY_URL", "http://127.0.0.1:8910").rstrip("/")
    qs = urllib.parse.urlencode({"after_id": after_id, "limit": limit, "include_raw": "true"})
    return _http_json("GET", f"{base}/v1/alarms/pull?{qs}", timeout=15.0)


def extract_facts(alarm: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministically normalize an alarm_message record and assign [E1..En] IDs."""
    raw = alarm.get("raw") if isinstance(alarm.get("raw"), dict) else {}
    pairs: List[Tuple[str, Any]] = [
        ("alarm_id", alarm.get("id")),
        ("log_time", alarm.get("log_time")),
        ("category", alarm.get("category")),
        ("alert_title", alarm.get("alert_title") or raw.get("name")),
        ("alert_level", alarm.get("alert_level") if alarm.get("alert_level") is not None else alarm.get("level")),
        ("event_type", alarm.get("event_type")),
        ("app_name", alarm.get("app_name")),
        ("rule_name", alarm.get("rule_name") or raw.get("actionName")),
        ("host_name", alarm.get("host_name") or raw.get("hostName")),
        ("ip", alarm.get("ip")),
        ("details.src", raw.get("details.src") or raw.get("details.src_ip")),
        ("details.dest", raw.get("details.dest") or raw.get("details.dst_ip")),
        ("details.username", raw.get("details.username")),
        ("content", alarm.get("content")),
        ("alert_details", alarm.get("alert_details")),
        ("alert_status", alarm.get("alert_status")),
        ("@meta.source", raw.get("@meta.source")),
    ]

    facts: List[Dict[str, Any]] = []
    idx = 1
    for field, val in pairs:
        if val is None or str(val).strip() == "":
            continue
        facts.append({"ref": f"E{idx}", "field": field, "value": str(val).strip()})
        idx += 1

    return {
        "alarm_id": alarm.get("id"),
        "event_id": f"alarm-{alarm.get('id')}",
        "source": str(alarm.get("app_name") or raw.get("@meta.source") or "alarm_message"),
        "category": str(alarm.get("category") or ""),
        "alert_title": str(alarm.get("alert_title") or raw.get("name") or ""),
        "alert_details": str(alarm.get("alert_details") or ""),
        "content": str(alarm.get("content") or ""),
        "rule_name": str(alarm.get("rule_name") or raw.get("actionName") or ""),
        "ip": str(alarm.get("ip") or raw.get("details.src") or ""),
        "facts": facts,
        "raw_alarm": alarm,
    }


# ---------------------------------------------------------------------------
# Stage 2: L1 deterministic filter (test noise, TTL whitelist, source weights)
# ---------------------------------------------------------------------------
def l1_filter_and_weight(extracted: Dict[str, Any]) -> Dict[str, Any]:
    content = extracted.get("content", "")
    rule_name = extracted.get("rule_name", "")
    title = extracted.get("alert_title", "")
    source = extracted.get("source", "")
    category = extracted.get("category", "")
    ip_val = extracted.get("ip", "")

    # Hard filter known test noise in alarm_message
    if "测试告警内容" in content or "测试规则" in rule_name or "测试告警名称" in title:
        return {
            "pass_to_llm": False,
            "l1_decision": "filtered_test_noise",
            "l1_score": 0.0,
            "reason": "Matched deterministic test-alert rule (测试告警内容 / 测试规则)",
            "source_weight": None,
            "whitelist_hit": False,
        }

    whitelist_hit = False
    whitelist_reason = ""
    source_weight = {"tp_count": 0, "fp_count": 0, "prior_precision": 0.5}

    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            # Check active TTL whitelist by alert_title, rule_name, or ip
            candidates = [("alert_title", title), ("rule_name", rule_name), ("ip", ip_val)]
            for mtype, mval in candidates:
                if not mval:
                    continue
                cur.execute(
                    """
                    SELECT reason FROM ti_whitelist
                    WHERE match_type = %s AND match_value = %s
                      AND (expires_at IS NULL OR expires_at > now())
                    LIMIT 1
                    """,
                    (mtype, mval),
                )
                row = cur.fetchone()
                if row:
                    whitelist_hit = True
                    whitelist_reason = f"Whitelist hit ({mtype}={mval}): {row[0]}"
                    break

            cur.execute(
                """
                SELECT tp_count, fp_count, prior_precision
                FROM ti_source_weights
                WHERE source = %s AND ioc_type = %s AND category = %s
                """,
                (source, "alarm", category),
            )
            wrow = cur.fetchone()
            if wrow:
                source_weight = {
                    "tp_count": int(wrow[0]),
                    "fp_count": int(wrow[1]),
                    "prior_precision": float(wrow[2]),
                }

    if whitelist_hit:
        return {
            "pass_to_llm": False,
            "l1_decision": "filtered_whitelist",
            "l1_score": 0.05,
            "reason": whitelist_reason,
            "source_weight": source_weight,
            "whitelist_hit": True,
        }

    return {
        "pass_to_llm": True,
        "l1_decision": "pass_to_rag_llm",
        "l1_score": source_weight["prior_precision"],
        "reason": "Passed L1 filter",
        "source_weight": source_weight,
        "whitelist_hit": False,
    }


# ---------------------------------------------------------------------------
# Stage 3: MaxKB dual-KB RAG retrieval with score gating & [K1..Km] citation IDs
# ---------------------------------------------------------------------------
def rag_retrieve_maxkb(
    extracted: Dict[str, Any],
    *,
    similarity_threshold: float = 0.55,
    cfg: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    cfg = cfg or load_config()
    query_parts = [
        extracted.get("category", ""),
        extracted.get("alert_title", ""),
        extracted.get("source", ""),
        extracted.get("alert_details", ""),
        extracted.get("content", ""),
    ]
    query_text = " ".join(p.strip() for p in query_parts if p and p.strip())[:500]

    hits: List[Dict[str, Any]] = []
    degraded = False
    error_msg = ""

    try:
        client = MaxKBClient(cfg)
        sop_hits = client.hit_test(
            cfg["MAXKB_SOP_KB_ID"],
            query_text,
            top_number=2,
            similarity=similarity_threshold,
            search_mode="blend",
        )
        fb_hits = client.hit_test(
            cfg["MAXKB_FB_KB_ID"],
            query_text,
            top_number=3,
            similarity=similarity_threshold,
            search_mode="blend",
        )

        k_idx = 1
        for kb_label, raw_list in (("SOC-Playbooks", sop_hits), ("TI-Feedback-Cases", fb_hits)):
            for item in raw_list:
                title = str(item.get("title") or "").strip()
                content = str(item.get("content") or "").strip()
                if title == "案例库初始化说明":
                    continue
                hits.append(
                    {
                        "ref": f"K{k_idx}",
                        "kb": kb_label,
                        "paragraph_id": str(item.get("id") or ""),
                        "title": title,
                        "content": content,
                        "similarity": round(float(item.get("similarity") or 0.0), 4),
                    }
                )
                k_idx += 1
    except Exception as exc:
        degraded = True
        error_msg = str(exc)

    return {
        "query_text": query_text,
        "hits": hits,
        "degraded": degraded,
        "error": error_msg,
    }


# ---------------------------------------------------------------------------
# Stage 4: Closed-World LLM Triage (Volcengine Ark deepseek-v4.1-flash-economy)
# ---------------------------------------------------------------------------
_SYSTEM_PROMPT = """You are a strict, evidence-grounded SOC security alarm triage specialist.

## Closed-World Anti-Hallucination Rules
1. You may ONLY cite facts from the provided `alarm_facts` ([E1]..[En]) and `rag_references` ([K1]..[Km]).
2. NEVER invent IP addresses, hostnames, file hashes, CVEs, or log entries that are not explicitly present in the input.
3. Every item in `evidence` MUST include a valid `ref` (e.g., "E1" or "K1").
4. Pay strong attention to `TI-Feedback-Cases` in `rag_references`: if a historical human feedback case closely matches the current alarm and provides a clear FP/TP rationale, weigh it explicitly and explain how it applies (or note what still needs operator verification in `uncertainties`).
5. If key context (such as whether the host is a production asset vs. test sandbox) is missing, list it in `uncertainties`. When uncertain, prefer `verdict: "UNCERTAIN"` rather than guessing.
6. Output ONLY a single valid JSON object matching this exact schema (no markdown fences, no extra text):
{
  "verdict": "TP | FP | UNCERTAIN",
  "confidence": 0-100,
  "severity": "low | medium | high | critical",
  "summary": "one concise Chinese sentence grounded in cited facts",
  "evidence": [{"claim": "concise factual claim", "ref": "E1"}],
  "uncertainties": ["missing context or verification item"],
  "recommended_actions": ["concrete next action"],
  "referenced_cases": ["K1"]
}"""


def _extract_json_object(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError(f"No JSON object found in LLM output: {cleaned[:200]}")
    return json.loads(cleaned[start : end + 1])


def llm_triage(
    extracted: Dict[str, Any],
    l1_result: Dict[str, Any],
    rag_result: Dict[str, Any],
    *,
    operator_hints: str = "",
    cfg: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    cfg = cfg or load_config()
    payload_for_llm = {
        "event_id": extracted["event_id"],
        "alarm_facts": extracted["facts"],
        "l1_context": {
            "source_weight": l1_result.get("source_weight"),
            "l1_score": l1_result.get("l1_score"),
        },
        "rag_references": rag_result.get("hits", []),
        "operator_hints": operator_hints or None,
    }

    url = cfg["LLM_BASE_URL"].rstrip("/") + "/chat/completions"
    body = {
        "model": cfg["LLM_MODEL"],
        "temperature": 0.0,
        "max_tokens": 2048,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(payload_for_llm, ensure_ascii=False)},
        ],
    }
    res = _http_json(
        "POST",
        url,
        body=body,
        headers={"Authorization": f"Bearer {cfg['LLM_API_KEY']}"},
        timeout=60.0,
    )
    msg = (res.get("choices") or [{}])[0].get("message") or {}
    content = str(msg.get("content") or "")
    parsed = _extract_json_object(content)
    return {
        "raw_verdict": parsed,
        "model": res.get("model") or cfg["LLM_MODEL"],
        "usage": res.get("usage") or {},
    }


# ---------------------------------------------------------------------------
# Stage 5: Deterministic Grounding Verifier (Anti-Hallucination Gate)
# ---------------------------------------------------------------------------
def verify_grounding(
    extracted: Dict[str, Any],
    rag_result: Dict[str, Any],
    llm_out: Dict[str, Any],
) -> Dict[str, Any]:
    v = dict(llm_out.get("raw_verdict") or {})
    violations: List[str] = []

    valid_refs = {f["ref"] for f in extracted.get("facts", [])} | {
        h["ref"] for h in rag_result.get("hits", [])
    }

    allowed_corpus = " ".join(
        [str(f["value"]) for f in extracted.get("facts", [])]
        + [f"{h.get('title', '')} {h.get('content', '')}" for h in rag_result.get("hits", [])]
    )
    allowed_ips = set(_IPV4_RE.findall(allowed_corpus))

    verdict = str(v.get("verdict") or "").upper()
    if verdict not in {"TP", "FP", "UNCERTAIN"}:
        violations.append(f"invalid_verdict:{verdict}")
        verdict = "UNCERTAIN"

    severity = str(v.get("severity") or "medium").lower()
    if severity not in {"low", "medium", "high", "critical"}:
        severity = "medium"

    try:
        confidence = max(0, min(100, int(v.get("confidence", 50))))
    except Exception:
        confidence = 50

    # Check cited refs in evidence
    evidence = v.get("evidence") if isinstance(v.get("evidence"), list) else []
    checked_evidence: List[Dict[str, str]] = []
    for item in evidence:
        if not isinstance(item, dict):
            continue
        ref = str(item.get("ref") or "").strip()
        claim = str(item.get("claim") or "").strip()
        refs_in_field = _REF_RE.findall(ref)
        if not refs_in_field or any(r not in valid_refs for r in refs_in_field):
            violations.append(f"invalid_evidence_ref:{ref}")
        checked_evidence.append({"claim": claim, "ref": ref})

    # Check referenced_cases
    ref_cases = [str(x).strip() for x in (v.get("referenced_cases") or []) if str(x).strip()]
    for rc in ref_cases:
        if rc not in valid_refs:
            violations.append(f"invalid_case_ref:{rc}")

    # Check for hallucinated IPv4 addresses in summary or evidence
    out_text = str(v.get("summary") or "") + " " + " ".join(e["claim"] for e in checked_evidence)
    mentioned_ips = set(_IPV4_RE.findall(out_text))
    hallucinated_ips = mentioned_ips - allowed_ips
    if hallucinated_ips:
        violations.append(f"hallucinated_ips:{sorted(hallucinated_ips)}")

    # Clamp over-confidence when no RAG evidence was retrieved
    has_rag = len(rag_result.get("hits", [])) > 0
    if not has_rag and confidence > 70:
        confidence = 70

    # Force UNCERTAIN on any grounding violation
    if violations:
        verdict = "UNCERTAIN"
        confidence = min(confidence, 50)

    escalate_to_rex = verdict == "UNCERTAIN" or severity == "critical" or bool(violations)

    return {
        "event_id": extracted["event_id"],
        "verdict": verdict,
        "confidence": confidence,
        "severity": severity,
        "summary": str(v.get("summary") or ""),
        "evidence": checked_evidence,
        "uncertainties": list(v.get("uncertainties") or []),
        "recommended_actions": list(v.get("recommended_actions") or []),
        "referenced_cases": [rc for rc in ref_cases if rc in valid_refs],
        "grounding_passed": len(violations) == 0,
        "grounding_violations": violations,
        "escalate_to_rex": escalate_to_rex,
    }


# ---------------------------------------------------------------------------
# Stage 6: Persist to PostgreSQL ti_learning.ti_events
# ---------------------------------------------------------------------------
def persist_triage_result(
    extracted: Dict[str, Any],
    l1_result: Dict[str, Any],
    rag_result: Dict[str, Any],
    verified: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    event_id = extracted["event_id"]
    dedup_key = hashlib.sha256(f"alarm_message:{extracted['alarm_id']}".encode("utf-8")).hexdigest()
    now_dt = datetime.now(timezone.utc)
    event_month = now_dt.date().replace(day=1)

    verdict = verified["verdict"] if verified else "FP"
    verdict_conf = verified["confidence"] if verified else 100
    severity = verified["severity"] if verified else "low"
    verdict_payload = {
        "l1": l1_result,
        "rag_hits": [
            {"ref": h["ref"], "kb": h["kb"], "paragraph_id": h["paragraph_id"], "title": h["title"], "similarity": h["similarity"]}
            for h in (rag_result.get("hits") or [])
        ],
        "verified": verified,
    }

    sql = """
        INSERT INTO ti_events (
            event_id, dedup_key, event_month, source, ioc_type, ioc_value,
            category, severity, confidence, description, raw_payload,
            l1_score, l1_decision, verdict, verdict_confidence, verdict_json
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (event_id, event_month) DO UPDATE SET
            l1_score = EXCLUDED.l1_score,
            l1_decision = EXCLUDED.l1_decision,
            verdict = EXCLUDED.verdict,
            verdict_confidence = EXCLUDED.verdict_confidence,
            verdict_json = EXCLUDED.verdict_json
    """
    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql,
                (
                    event_id,
                    dedup_key,
                    event_month,
                    extracted["source"],
                    "alarm",
                    extracted["ip"] or extracted["alert_title"][:120],
                    extracted["category"],
                    severity,
                    verdict_conf,
                    f"{extracted['alert_title']} | {extracted['alert_details'] or extracted['content']}"[:500],
                    Jsonb(extracted["raw_alarm"]),
                    l1_result.get("l1_score"),
                    l1_result.get("l1_decision", "ingested"),
                    verdict,
                    verdict_conf,
                    Jsonb(verdict_payload),
                ),
            )
        conn.commit()
    return {"event_id": event_id, "persisted": True, "verdict": verdict}


def run_alarm_triage(alarm_id: int, *, operator_hints: str = "") -> Dict[str, Any]:
    """Execute the full 6-stage anti-hallucination RAG triage pipeline for one alarm."""
    cfg = load_config()
    alarm = fetch_alarm_by_id(alarm_id, cfg=cfg)
    extracted = extract_facts(alarm)
    l1_res = l1_filter_and_weight(extracted)

    if not l1_res["pass_to_llm"]:
        persist_res = persist_triage_result(extracted, l1_res, {"hits": []}, None)
        return {
            "event_id": extracted["event_id"],
            "stage_stopped": "L1",
            "l1": l1_res,
            "rag_hits": [],
            "verified": None,
            "persisted": persist_res,
        }

    rag_res = rag_retrieve_maxkb(extracted, similarity_threshold=0.55, cfg=cfg)
    llm_out = llm_triage(extracted, l1_res, rag_res, operator_hints=operator_hints, cfg=cfg)
    verified = verify_grounding(extracted, rag_res, llm_out)
    persist_res = persist_triage_result(extracted, l1_res, rag_res, verified)

    return {
        "event_id": extracted["event_id"],
        "stage_stopped": "COMPLETE",
        "l1": l1_res,
        "rag_hits": rag_res["hits"],
        "model": llm_out["model"],
        "verified": verified,
        "persisted": persist_res,
    }


# ---------------------------------------------------------------------------
# Closed-Loop Feedback Learning: PG (ti_feedback + weights + whitelist) + MaxKB
# ---------------------------------------------------------------------------
def record_feedback_and_learn(
    alarm_id: int,
    label: str,
    reason: str,
    *,
    operator_id: str = "oncall-operator",
    add_whitelist: bool = False,
    whitelist_ttl_days: int = 7,
) -> Dict[str, Any]:
    """Record human feedback into PostgreSQL and sync structured case to MaxKB TI-Feedback-Cases."""
    label = label.strip().upper()
    if label not in {"TP", "FP", "UNCERTAIN"}:
        raise ValueError(f"Invalid label: {label}")

    cfg = load_config()
    alarm = fetch_alarm_by_id(alarm_id, cfg=cfg)
    extracted = extract_facts(alarm)
    event_id = extracted["event_id"]

    pool = pg_store.get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            # 1. Insert ti_feedback
            cur.execute(
                """
                INSERT INTO ti_feedback (event_id, operator_id, label, reason, add_whitelist)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING feedback_id
                """,
                (event_id, operator_id, label, reason, add_whitelist),
            )
            feedback_id = int(cur.fetchone()[0])

            # 2. Atomic update of ti_source_weights (Beta-Binomial prior: (tp + 1) / (tp + fp + 2))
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

            # 3. Optional TTL whitelist
            wl_added = False
            if add_whitelist and label == "FP" and extracted["alert_title"]:
                exp = datetime.now(timezone.utc) + timedelta(days=whitelist_ttl_days)
                cur.execute(
                    """
                    INSERT INTO ti_whitelist (match_type, match_value, source_event_id, operator_id, reason, expires_at)
                    VALUES ('alert_title', %s, %s, %s, %s, %s)
                    ON CONFLICT (match_type, match_value) DO UPDATE SET
                        reason = EXCLUDED.reason,
                        expires_at = EXCLUDED.expires_at
                    """,
                    (extracted["alert_title"], event_id, operator_id, reason, exp),
                )
                wl_added = True
        conn.commit()

    # 4. Sync structured learning case into MaxKB TI-Feedback-Cases
    title = f"[{label}] {extracted['category']} | {extracted['alert_title'] or extracted['rule_name']}"[:120]
    content = (
        f"来源应用：{extracted['source']}（分类：{extracted['category']}）\n"
        f"告警标题：{extracted['alert_title']}\n"
        f"告警详情：{extracted['alert_details'] or extracted['content']}\n"
        f"人工裁决：{label}\n"
        f"判定理由：{reason}\n"
        f"元数据：alarm_id={alarm_id} | feedback_id={feedback_id} | operator={operator_id}"
    )
    try:
        mkb_res = MaxKBClient(cfg).add_feedback_paragraph(title, content, label=label)
    except Exception as exc:
        mkb_res = {"action": "error", "error": str(exc)}

    return {
        "feedback_id": feedback_id,
        "event_id": event_id,
        "label": label,
        "source_weight": {"tp_count": w_tp, "fp_count": w_fp, "prior_precision": round(float(w_prec), 4)},
        "whitelist_added": wl_added,
        "maxkb_sync": mkb_res,
    }
