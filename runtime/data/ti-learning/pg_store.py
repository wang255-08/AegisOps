"""PostgreSQL pooled repository for AegisOps threat-intelligence learning."""

from __future__ import annotations

import hashlib
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

_DEFAULT_DSN = "dbname=ti_learning user=qwang host=/var/run/postgresql"
_ENV_FILE = Path("/home/qwang/.config/ti-learning/pg.env")

_pool_lock = threading.Lock()
_pool: Optional[ConnectionPool] = None


def resolve_dsn() -> str:
    """Resolve PostgreSQL DSN from env var, pg.env file, or local peer auth."""
    env_dsn = os.environ.get("TI_PG_DSN", "").strip()
    if env_dsn:
        return env_dsn
    if _ENV_FILE.is_file():
        for raw_line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("TI_PG_DSN="):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                if val:
                    return val
    return _DEFAULT_DSN


def get_pool() -> ConnectionPool:
    """Return a thread-safe singleton psycopg connection pool."""
    global _pool
    if _pool is not None:
        return _pool
    with _pool_lock:
        if _pool is None:
            _pool = ConnectionPool(
                conninfo=resolve_dsn(),
                min_size=1,
                max_size=8,
                timeout=10.0,
                open=True,
            )
    return _pool


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _compute_dedup_key(msg: Dict[str, Any], indicator: Dict[str, Any], threat: Dict[str, Any]) -> str:
    raw_id = str(msg.get("id") or "").strip()
    if raw_id:
        basis = f"id:{raw_id}"
    else:
        basis = "|".join(
            [
                str(msg.get("source") or ""),
                str(indicator.get("ioc_type") or ""),
                str(indicator.get("value") or ""),
                str(threat.get("category") or ""),
                str(msg.get("timestamp") or ""),
            ]
        )
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def upsert_event(msg: Dict[str, Any]) -> Dict[str, Any]:
    """Insert a threat-intel event idempotently into ti_events."""
    indicator = msg.get("indicator") if isinstance(msg.get("indicator"), dict) else {}
    threat = msg.get("threat") if isinstance(msg.get("threat"), dict) else {}

    event_id = str(msg.get("id") or "").strip() or str(uuid.uuid4())
    dedup_key = _compute_dedup_key(msg, indicator, threat)
    raw_ts = _parse_timestamp(msg.get("timestamp"))
    ref_dt = raw_ts or datetime.now(timezone.utc)
    event_month = ref_dt.astimezone(timezone.utc).date().replace(day=1)

    source = str(msg.get("source") or "")
    ioc_type = str(indicator.get("ioc_type") or "")
    ioc_value = str(indicator.get("value") or "")
    category = str(threat.get("category") or "")
    severity = str(threat.get("severity") or "")
    description = str(msg.get("description") or "")

    conf_raw = indicator.get("confidence")
    confidence: Optional[int] = None
    if isinstance(conf_raw, (int, float)) and not isinstance(conf_raw, bool):
        confidence = int(conf_raw)

    sql = """
        INSERT INTO ti_events (
            event_id, dedup_key, event_month, raw_timestamp,
            source, ioc_type, ioc_value, category, severity,
            confidence, description, raw_payload
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (dedup_key, event_month) DO NOTHING
        RETURNING event_id
    """

    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql,
                (
                    event_id,
                    dedup_key,
                    event_month,
                    raw_ts,
                    source,
                    ioc_type,
                    ioc_value,
                    category,
                    severity,
                    confidence,
                    description,
                    Jsonb(msg),
                ),
            )
            row = cur.fetchone()
        conn.commit()

    return {
        "event_id": event_id,
        "inserted": row is not None,
        "source": source,
        "ioc_type": ioc_type,
        "ioc_value": ioc_value,
        "severity": severity,
        "category": category,
    }


def health_check() -> Dict[str, Any]:
    """Verify PostgreSQL connectivity and report ti_events count."""
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(), current_user, count(*) FROM ti_events")
            db_name, db_user, total = cur.fetchone()
    return {"database": db_name, "user": db_user, "ti_events_count": int(total)}


def search_events_trgm(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """Search ti_events using pg_trgm similarity and ILIKE matching."""
    pool = get_pool()
    sql = """
        SELECT event_id, source, ioc_type, ioc_value, severity, category, description,
               GREATEST(similarity(ioc_value, %s), similarity(description, %s)) AS sim
        FROM ti_events
        WHERE ioc_value ILIKE %s
           OR description ILIKE %s
           OR ioc_value %% %s
           OR description %% %s
        ORDER BY sim DESC, created_at DESC
        LIMIT %s
    """
    like_pat = f"%{query}%"
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (query, query, like_pat, like_pat, query, query, limit))
            rows = cur.fetchall()
    return [
        {
            "event_id": r[0],
            "source": r[1],
            "ioc_type": r[2],
            "ioc_value": r[3],
            "severity": r[4],
            "category": r[5],
            "description": r[6],
            "similarity": float(r[7] or 0.0),
        }
        for r in rows
    ]
