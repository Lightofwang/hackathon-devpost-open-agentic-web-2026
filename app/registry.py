"""Agent registry and trust score calculation with SQLite persistence."""

import contextlib
import datetime
import json
import os
import re
import secrets
import sqlite3
import statistics
import time
from typing import Dict, List, Optional, Tuple
from app.manifest import compute_catalog_digest, evaluate_source_verifiability
from app.models import Agent, AgentCreate, AgentUpdate, CatalogItem, TrustBreakdown, Run, RunStep
from app.seed import SEED_AGENTS

DEFAULT_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "agentbazaar.db"
)


def _normalize_item_key(item: str) -> str:
    return re.sub(r"\s+", " ", (item or "").strip().lower())


def calculate_trust_score(
    verifiable: int,
    calls_ok: int,
    calls_total: int,
    p50_latency_ms: int,
    recent_fail_streak: int = 0,
) -> Tuple[int, TrustBreakdown]:
    """Calculate trust score (0-100) and its 3 breakdown components.

    - verifiable (0-30): Manifest and domain verification
    - success_rate (0-40): calls_ok / calls_total ratio (with recency decay on >=2 consecutive failures)
    - latency (0-30): based on p50 latency (<200ms = 30, >2000ms = 0)
    """
    v_score = max(0, min(30, int(verifiable)))

    if calls_total <= 0:
        s_score = 35
    else:
        ratio = max(0.0, min(1.0, float(calls_ok) / float(calls_total)))
        s_score = int(round(40 * ratio))

    if recent_fail_streak >= 2:
        streak_penalty = min(35, (int(recent_fail_streak) - 1) * 15)
        s_score = max(0, s_score - streak_penalty)

    if p50_latency_ms <= 200:
        l_score = 30
    elif p50_latency_ms >= 2000:
        l_score = 0
    else:
        l_score = int(round(30 * (1.0 - (p50_latency_ms - 200) / 1800.0)))
    l_score = max(0, min(30, l_score))

    total = max(0, min(100, v_score + s_score + l_score))
    breakdown = TrustBreakdown(
        verifiable=v_score, success_rate=s_score, latency=l_score
    )
    return total, breakdown


class AgentRegistry:
    def __init__(
        self,
        db_path: str = DEFAULT_DB_PATH,
        circuit_cooldown_sec: float = 60.0,
        circuit_max_cooldown_sec: Optional[float] = None,
        circuit_backoff_factor: float = 2.0,
    ):
        self.db_path = db_path
        self.circuit_cooldown_sec = max(0.01, float(circuit_cooldown_sec))
        self.circuit_backoff_factor = max(1.0, float(circuit_backoff_factor))
        if circuit_max_cooldown_sec is None:
            self.circuit_max_cooldown_sec = self.circuit_cooldown_sec * 16.0
        else:
            self.circuit_max_cooldown_sec = max(
                self.circuit_cooldown_sec, float(circuit_max_cooldown_sec)
            )
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self.init_db()

    def _effective_cooldown(self, probe_failures: int) -> float:
        """Exponential backoff cooldown scaled by consecutive failed half_open probes."""
        exp = max(0, int(probe_failures))
        if self.circuit_backoff_factor <= 1.0 or exp == 0:
            return self.circuit_cooldown_sec
        return min(
            self.circuit_max_cooldown_sec,
            self.circuit_cooldown_sec * (self.circuit_backoff_factor ** exp),
        )

    def _compute_circuit_metadata(
        self,
        recent_fail_streak: int,
        last_failure_at: Optional[str],
        probe_failures: int = 0,
    ) -> Tuple[str, float, Optional[str], float]:
        """Compute tri-state circuit breaker status with exponential backoff metadata.

        Returns (circuit_state, effective_cooldown_sec, next_probe_at_iso, cooldown_remaining_sec).
        - streak < 2: closed
        - streak == 2: closed (recency-penalized) during base cooldown, then half_open canary probe
        - streak >= 3: open (isolated) during exponential-backoff cooldown, then half_open probe
        """
        eff_cd = self._effective_cooldown(probe_failures if recent_fail_streak >= 3 else 0)
        if recent_fail_streak < 2:
            return "closed", self.circuit_cooldown_sec, None, 0.0
        if not last_failure_at:
            return ("open" if recent_fail_streak >= 3 else "closed"), eff_cd, None, 0.0
        try:
            raw_ts = last_failure_at.replace("Z", "+00:00")
            fail_dt = datetime.datetime.fromisoformat(raw_ts)
            if fail_dt.tzinfo is None:
                fail_dt = fail_dt.replace(tzinfo=datetime.timezone.utc)
            next_probe_dt = fail_dt + datetime.timedelta(seconds=eff_cd)
            now_dt = datetime.datetime.now(datetime.timezone.utc)
            remaining = max(0.0, (next_probe_dt - now_dt).total_seconds())
            if remaining <= 0.0:
                return "half_open", eff_cd, next_probe_dt.isoformat(), 0.0
            state = "open" if recent_fail_streak >= 3 else "closed"
            return state, eff_cd, next_probe_dt.isoformat(), round(remaining, 2)
        except ValueError:
            return ("open" if recent_fail_streak >= 3 else "closed"), eff_cd, None, 0.0

    def _compute_circuit_state(
        self,
        recent_fail_streak: int,
        last_failure_at: Optional[str],
        probe_failures: int = 0,
    ) -> str:
        state, _, _, _ = self._compute_circuit_metadata(
            recent_fail_streak, last_failure_at, probe_failures
        )
        return state

    @contextlib.contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def init_db(self):
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agents (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    capabilities TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    price_range TEXT NOT NULL,
                    hours TEXT NOT NULL,
                    trust_score INTEGER NOT NULL,
                    verifiable_score INTEGER NOT NULL,
                    success_rate_score INTEGER NOT NULL,
                    latency_score INTEGER NOT NULL,
                    calls_total INTEGER NOT NULL,
                    calls_ok INTEGER NOT NULL,
                    p50_latency_ms INTEGER NOT NULL,
                    latencies TEXT NOT NULL,
                    catalog TEXT NOT NULL DEFAULT '[]',
                    recent_fail_streak INTEGER NOT NULL DEFAULT 0,
                    last_failure_at TEXT,
                    probe_failures INTEGER NOT NULL DEFAULT 0,
                    verify_reason TEXT NOT NULL DEFAULT 'verified_local_manifest',
                    verified_at TEXT
                )
                """
            )
            # Safe schema migration for existing SQLite databases
            existing_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(agents)").fetchall()
            }
            if "catalog" not in existing_cols:
                conn.execute("ALTER TABLE agents ADD COLUMN catalog TEXT NOT NULL DEFAULT '[]'")
            if "recent_fail_streak" not in existing_cols:
                conn.execute(
                    "ALTER TABLE agents ADD COLUMN recent_fail_streak INTEGER NOT NULL DEFAULT 0"
                )
            if "last_failure_at" not in existing_cols:
                conn.execute("ALTER TABLE agents ADD COLUMN last_failure_at TEXT")
            if "probe_failures" not in existing_cols:
                conn.execute(
                    "ALTER TABLE agents ADD COLUMN probe_failures INTEGER NOT NULL DEFAULT 0"
                )
            if "verify_reason" not in existing_cols:
                conn.execute(
                    "ALTER TABLE agents ADD COLUMN verify_reason TEXT NOT NULL DEFAULT 'verified_local_manifest'"
                )
            if "verified_at" not in existing_cols:
                conn.execute("ALTER TABLE agents ADD COLUMN verified_at TEXT")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    scenario TEXT NOT NULL,
                    input_data TEXT NOT NULL,
                    status TEXT NOT NULL,
                    steps TEXT NOT NULL,
                    result TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS invocation_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    agent_id TEXT NOT NULL,
                    ok INTEGER NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    trust_score INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS item_price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_key TEXT NOT NULL,
                    item_display TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    unit_price REAL NOT NULL,
                    recorded_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_item_price_key ON item_price_history(item_key)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS catalog_digest_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    agent_id TEXT NOT NULL,
                    catalog_digest TEXT NOT NULL,
                    price_range TEXT NOT NULL,
                    hours TEXT NOT NULL,
                    catalog_json TEXT NOT NULL,
                    change_source TEXT NOT NULL,
                    changed_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_digest_agent ON catalog_digest_history(agent_id)"
            )
            cursor = conn.execute("SELECT COUNT(*) as count FROM agents")
            row = cursor.fetchone()
            if row and row["count"] == 0:
                self._seed_initial_data(conn)
            else:
                log_row = conn.execute("SELECT COUNT(*) as count FROM invocation_logs").fetchone()
                if log_row and log_row["count"] == 0:
                    self._seed_invocation_logs(conn)
                dg_row = conn.execute("SELECT COUNT(*) as count FROM catalog_digest_history").fetchone()
                if dg_row and dg_row["count"] == 0:
                    self._backfill_digest_snapshots(conn)

    def _seed_invocation_logs(self, conn: sqlite3.Connection):
        """Seed baseline invocation history points for existing seed agents."""
        now = datetime.datetime.now(datetime.timezone.utc)
        for s in SEED_AGENTS:
            lats = s.get("latencies", [s["p50_latency_ms"]])
            total = max(1, s["calls_total"])
            ok_count = s["calls_ok"]
            verifiable = s.get("verifiable_score", 30)
            for idx, lat in enumerate(lats):
                # Approximate progressive trust trajectory for historical chart
                sim_ok = 0 if (idx == 1 and ok_count < total) else 1
                step_ok = max(0, ok_count - (len(lats) - 1 - idx))
                step_tot = max(1, total - (len(lats) - 1 - idx))
                sc, _ = calculate_trust_score(verifiable, step_ok, step_tot, lat)
                ts = (now - datetime.timedelta(minutes=(len(lats) - idx) * 15)).isoformat()
                conn.execute(
                    """
                    INSERT INTO invocation_logs (agent_id, ok, latency_ms, trust_score, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (s["id"], sim_ok, lat, sc, ts),
                )
        conn.commit()

    def _record_digest_snapshot(
        self,
        conn: sqlite3.Connection,
        agent: Agent,
        change_source: str,
        changed_at: Optional[str] = None,
    ) -> bool:
        """Record a new catalog_digest snapshot only when it differs from the latest snapshot."""
        digest = compute_catalog_digest(agent)
        latest = conn.execute(
            "SELECT catalog_digest FROM catalog_digest_history WHERE agent_id = ? ORDER BY id DESC LIMIT 1",
            (agent.id,),
        ).fetchone()
        if latest and latest["catalog_digest"] == digest:
            return False
        ts = changed_at or datetime.datetime.now(datetime.timezone.utc).isoformat()
        cat_json = json.dumps([c.model_dump() for c in (agent.catalog or [])], ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO catalog_digest_history (
                agent_id, catalog_digest, price_range, hours, catalog_json, change_source, changed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (agent.id, digest, agent.price_range, agent.hours, cat_json, change_source, ts),
        )
        return True

    def _backfill_digest_snapshots(self, conn: sqlite3.Connection):
        rows = conn.execute("SELECT * FROM agents").fetchall()
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        for r in rows:
            ag = self._row_to_agent(r, conn=conn)
            self._record_digest_snapshot(conn, ag, change_source="baseline", changed_at=now_iso)
        conn.commit()

    def _seed_initial_data(self, conn: sqlite3.Connection):
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        for s in SEED_AGENTS:
            score, breakdown = calculate_trust_score(
                verifiable=s.get("verifiable_score", 30),
                calls_ok=s["calls_ok"],
                calls_total=s["calls_total"],
                p50_latency_ms=s["p50_latency_ms"],
            )
            conn.execute(
                """
                INSERT INTO agents (
                    id, name, description, capabilities, endpoint,
                    price_range, hours, trust_score, verifiable_score,
                    success_rate_score, latency_score, calls_total,
                    calls_ok, p50_latency_ms, latencies, catalog, recent_fail_streak,
                    last_failure_at, verify_reason, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    s["id"],
                    s["name"],
                    s["description"],
                    json.dumps(s["capabilities"], ensure_ascii=False),
                    s["endpoint"],
                    s.get("price_range", "¥50–¥500"),
                    s.get("hours", "09:00–21:00"),
                    score,
                    breakdown.verifiable,
                    breakdown.success_rate,
                    breakdown.latency,
                    s["calls_total"],
                    s["calls_ok"],
                    s["p50_latency_ms"],
                    json.dumps(s.get("latencies", [s["p50_latency_ms"]])),
                    json.dumps(s.get("catalog", []), ensure_ascii=False),
                    0,
                    None,
                    "verified_local_manifest",
                    now_iso,
                ),
            )
        conn.commit()
        self._seed_invocation_logs(conn)
        self._backfill_digest_snapshots(conn)

    def reset_to_seeds(self):
        with self._conn() as conn:
            conn.execute("DELETE FROM agents")
            conn.execute("DELETE FROM runs")
            conn.execute("DELETE FROM invocation_logs")
            conn.execute("DELETE FROM item_price_history")
            conn.execute("DELETE FROM catalog_digest_history")
            self._seed_initial_data(conn)

    def _get_digest_meta(
        self, conn: sqlite3.Connection, agent_id: str
    ) -> Tuple[Optional[str], int, Optional[str]]:
        rows = conn.execute(
            "SELECT catalog_digest, changed_at FROM catalog_digest_history WHERE agent_id = ? ORDER BY id DESC LIMIT 2",
            (agent_id,),
        ).fetchall()
        cnt_row = conn.execute(
            "SELECT COUNT(*) as cnt FROM catalog_digest_history WHERE agent_id = ?",
            (agent_id,),
        ).fetchone()
        total = int(cnt_row["cnt"]) if cnt_row else 0
        change_count = max(0, total - 1)
        prev_digest = rows[1]["catalog_digest"] if len(rows) >= 2 else None
        last_changed = rows[0]["changed_at"] if change_count > 0 and rows else None
        return prev_digest, change_count, last_changed

    def _row_to_agent(self, row: sqlite3.Row, conn: Optional[sqlite3.Connection] = None) -> Agent:
        raw_catalog = json.loads(row["catalog"]) if "catalog" in row.keys() and row["catalog"] else []
        catalog_items = [
            c if isinstance(c, CatalogItem) else CatalogItem(**c)
            for c in raw_catalog
        ]
        keys = set(row.keys())
        streak = int(row["recent_fail_streak"]) if "recent_fail_streak" in keys else 0
        last_failure_at = row["last_failure_at"] if "last_failure_at" in keys else None
        probe_failures = int(row["probe_failures"]) if "probe_failures" in keys else 0
        circuit_state, eff_cd, next_probe_at, cd_remaining = self._compute_circuit_metadata(
            streak, last_failure_at, probe_failures
        )
        verify_reason = (
            row["verify_reason"]
            if "verify_reason" in keys and row["verify_reason"]
            else ("verified_local_manifest" if row["endpoint"].startswith("/") else "legacy_unknown")
        )
        verified_at = row["verified_at"] if "verified_at" in keys else None
        prev_dg: Optional[str] = None
        dg_changes = 0
        last_dg_change: Optional[str] = None
        if conn is not None:
            prev_dg, dg_changes, last_dg_change = self._get_digest_meta(conn, row["id"])
        return Agent(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            capabilities=json.loads(row["capabilities"]),
            endpoint=row["endpoint"],
            price_range=row["price_range"],
            hours=row["hours"],
            catalog=catalog_items,
            trust_score=row["trust_score"],
            trust_breakdown=TrustBreakdown(
                verifiable=row["verifiable_score"],
                success_rate=row["success_rate_score"],
                latency=row["latency_score"],
            ),
            calls_total=row["calls_total"],
            calls_ok=row["calls_ok"],
            p50_latency_ms=row["p50_latency_ms"],
            latencies=json.loads(row["latencies"]),
            recent_fail_streak=streak,
            circuit_open=(circuit_state == "open"),
            last_failure_at=last_failure_at,
            circuit_state=circuit_state,
            probe_failures=probe_failures,
            effective_cooldown_sec=round(eff_cd, 2),
            next_probe_at=next_probe_at,
            cooldown_remaining_sec=cd_remaining,
            verify_reason=verify_reason,
            verified_at=verified_at,
            previous_catalog_digest=prev_dg,
            digest_change_count=dg_changes,
            last_catalog_change_at=last_dg_change,
        )

    def list_agents(
        self,
        capability: Optional[str] = None,
        q: Optional[str] = None,
        sort: str = "trust_score",
    ) -> List[Agent]:
        order_clauses = {
            "trust_score": "ORDER BY trust_score DESC, calls_total DESC",
            "trust_asc": "ORDER BY trust_score ASC, calls_total DESC",
            "latency": "ORDER BY p50_latency_ms ASC, trust_score DESC",
            "calls": "ORDER BY calls_total DESC, trust_score DESC",
        }
        order_sql = order_clauses.get(sort or "trust_score", order_clauses["trust_score"])
        with self._conn() as conn:
            cursor = conn.execute(f"SELECT * FROM agents {order_sql}")
            rows = cursor.fetchall()
            agents = [self._row_to_agent(r, conn=conn) for r in rows]

        if capability:
            cap = capability.strip().lower()
            agents = [a for a in agents if any(c.lower() == cap for c in a.capabilities)]

        if q:
            query = q.strip().lower()
            agents = [
                a
                for a in agents
                if (
                    query in a.name.lower()
                    or query in a.description.lower()
                    or query in a.id.lower()
                    or any(query in c.lower() for c in a.capabilities)
                )
            ]
        return agents

    def get_agent(self, agent_id: str) -> Optional[Agent]:
        with self._conn() as conn:
            cursor = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
            row = cursor.fetchone()
            if row:
                return self._row_to_agent(row, conn=conn)
        return None

    def create_agent(self, payload: AgentCreate, base_url: str = "") -> Agent:
        clean_name = re.sub(r"[^\w\s-]", "", payload.name).strip().lower()
        slug = re.sub(r"[-\s]+", "-", clean_name)
        if not slug:
            slug = "agent"
        new_id = f"shop-{slug[:16]}-{int(time.time() * 1000) % 10000:04d}"
        if self.get_agent(new_id) is not None:
            new_id = f"shop-{slug[:12]}-{secrets.token_hex(2)}"

        endpoint = payload.endpoint or f"/api/agents/{new_id}/invoke"
        price_range = payload.price_range or "¥50–¥500"
        hours = payload.hours or "09:00–21:00"

        verifiable, verify_reason = evaluate_source_verifiability(endpoint, base_url=base_url)
        verified_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        calls_total = 0
        calls_ok = 0
        p50 = 150
        score, breakdown = calculate_trust_score(
            verifiable=verifiable,
            calls_ok=calls_ok,
            calls_total=calls_total,
            p50_latency_ms=p50,
        )

        catalog_json = json.dumps(
            [c.model_dump() for c in (payload.catalog or [])], ensure_ascii=False
        )

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO agents (
                    id, name, description, capabilities, endpoint,
                    price_range, hours, trust_score, verifiable_score,
                    success_rate_score, latency_score, calls_total,
                    calls_ok, p50_latency_ms, latencies, catalog, recent_fail_streak,
                    last_failure_at, verify_reason, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id,
                    payload.name,
                    payload.description,
                    json.dumps(payload.capabilities, ensure_ascii=False),
                    endpoint,
                    price_range,
                    hours,
                    score,
                    breakdown.verifiable,
                    breakdown.success_rate,
                    breakdown.latency,
                    calls_total,
                    calls_ok,
                    p50,
                    json.dumps([p50]),
                    catalog_json,
                    0,
                    None,
                    verify_reason,
                    verified_at,
                ),
            )
            conn.commit()
            created_row = conn.execute("SELECT * FROM agents WHERE id = ?", (new_id,)).fetchone()
            if created_row:
                self._record_digest_snapshot(
                    conn, self._row_to_agent(created_row), change_source="create", changed_at=verified_at
                )
                conn.commit()

        return self.get_agent(new_id)

    def update_agent(self, agent_id: str, payload: AgentUpdate) -> Optional[Agent]:
        """Update mutable storefront details (catalog/hours/price_range/capabilities) without altering endpoint verification."""
        existing = self.get_agent(agent_id)
        if not existing:
            return None

        new_desc = payload.description.strip() if payload.description is not None and payload.description.strip() else existing.description
        new_caps = (
            [c.strip() for c in payload.capabilities if c.strip()]
            if payload.capabilities is not None
            else existing.capabilities
        )
        if not new_caps:
            new_caps = existing.capabilities
        new_price_range = (
            payload.price_range.strip()
            if payload.price_range is not None and payload.price_range.strip()
            else existing.price_range
        )
        new_hours = (
            payload.hours.strip()
            if payload.hours is not None and payload.hours.strip()
            else existing.hours
        )
        new_catalog = payload.catalog if payload.catalog is not None else existing.catalog

        with self._conn() as conn:
            conn.execute(
                """
                UPDATE agents SET
                    description = ?,
                    capabilities = ?,
                    price_range = ?,
                    hours = ?,
                    catalog = ?
                WHERE id = ?
                """,
                (
                    new_desc,
                    json.dumps(new_caps, ensure_ascii=False),
                    new_price_range,
                    new_hours,
                    json.dumps([c.model_dump() for c in new_catalog], ensure_ascii=False),
                    agent_id,
                ),
            )
            conn.commit()
            updated_row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if updated_row:
                self._record_digest_snapshot(
                    conn, self._row_to_agent(updated_row), change_source="patch_update"
                )
                conn.commit()
        return self.get_agent(agent_id)

    def update_verification(
        self,
        agent_id: str,
        verifiable: int,
        verify_reason: str,
        verified_at: Optional[str] = None,
    ) -> Optional[Agent]:
        """Persist a fresh manifest/source verification result and recompute trust score."""
        ts = verified_at or datetime.datetime.now(datetime.timezone.utc).isoformat()
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if not row:
                return None
            streak = int(row["recent_fail_streak"]) if "recent_fail_streak" in row.keys() else 0
            score, breakdown = calculate_trust_score(
                verifiable=verifiable,
                calls_ok=row["calls_ok"],
                calls_total=row["calls_total"],
                p50_latency_ms=row["p50_latency_ms"],
                recent_fail_streak=streak,
            )
            conn.execute(
                """
                UPDATE agents SET
                    trust_score = ?,
                    verifiable_score = ?,
                    success_rate_score = ?,
                    latency_score = ?,
                    verify_reason = ?,
                    verified_at = ?
                WHERE id = ?
                """,
                (
                    score,
                    breakdown.verifiable,
                    breakdown.success_rate,
                    breakdown.latency,
                    verify_reason,
                    ts,
                    agent_id,
                ),
            )
            conn.commit()
            updated_row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if updated_row:
                self._record_digest_snapshot(
                    conn, self._row_to_agent(updated_row), change_source="patch_update"
                )
                conn.commit()
        return self.get_agent(agent_id)

    def record_invocation(
        self, agent_id: str, ok: bool, latency_ms: int, was_probe: bool = False
    ) -> Optional[Agent]:
        with self._conn() as conn:
            cursor = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
            row = cursor.fetchone()
            if not row:
                return None

            row_keys = set(row.keys())
            calls_total = row["calls_total"] + 1
            calls_ok = row["calls_ok"] + (1 if ok else 0)
            latencies = json.loads(row["latencies"])
            latencies.append(int(latency_ms))
            if len(latencies) > 50:
                latencies = latencies[-50:]

            p50_latency_ms = int(statistics.median(latencies))
            verifiable = row["verifiable_score"]
            prev_streak = int(row["recent_fail_streak"]) if "recent_fail_streak" in row_keys else 0
            prev_probe_failures = int(row["probe_failures"]) if "probe_failures" in row_keys else 0
            recent_fail_streak = 0 if ok else (prev_streak + 1)
            if ok:
                probe_failures = 0
            elif was_probe:
                probe_failures = prev_probe_failures + 1
            else:
                probe_failures = prev_probe_failures
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            last_failure_at = None if ok else now_iso

            score, breakdown = calculate_trust_score(
                verifiable=verifiable,
                calls_ok=calls_ok,
                calls_total=calls_total,
                p50_latency_ms=p50_latency_ms,
                recent_fail_streak=recent_fail_streak,
            )

            conn.execute(
                """
                UPDATE agents SET
                    calls_total = ?,
                    calls_ok = ?,
                    p50_latency_ms = ?,
                    trust_score = ?,
                    verifiable_score = ?,
                    success_rate_score = ?,
                    latency_score = ?,
                    latencies = ?,
                    recent_fail_streak = ?,
                    last_failure_at = ?,
                    probe_failures = ?
                WHERE id = ?
                """,
                (
                    calls_total,
                    calls_ok,
                    p50_latency_ms,
                    score,
                    breakdown.verifiable,
                    breakdown.success_rate,
                    breakdown.latency,
                    json.dumps(latencies),
                    recent_fail_streak,
                    last_failure_at,
                    probe_failures,
                    agent_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO invocation_logs (agent_id, ok, latency_ms, trust_score, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    agent_id,
                    1 if ok else 0,
                    int(latency_ms),
                    score,
                    now_iso,
                ),
            )
            conn.commit()

        return self.get_agent(agent_id)

    def get_agent_history(self, agent_id: str, limit: int = 20) -> List[Dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT ok, latency_ms, trust_score, created_at
                FROM invocation_logs
                WHERE agent_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (agent_id, limit),
            ).fetchall()
        rows = list(reversed(rows))
        return [
            {
                "seq": idx + 1,
                "ok": bool(r["ok"]),
                "latency_ms": r["latency_ms"],
                "trust_score": r["trust_score"],
                "timestamp": r["created_at"],
            }
            for idx, r in enumerate(rows)
        ]

    def get_all_trust_histories(self, limit: int = 15) -> Dict[str, List[Dict]]:
        agents = self.list_agents()
        return {a.id: self.get_agent_history(a.id, limit=limit) for a in agents}

    def save_run(self, run: Run):
        steps_json = json.dumps([s.model_dump() for s in run.steps], ensure_ascii=False)
        result_json = json.dumps(run.result, ensure_ascii=False) if run.result else None
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO runs (
                    run_id, scenario, input_data, status, steps, result, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.run_id,
                    run.scenario,
                    json.dumps(run.input, ensure_ascii=False),
                    run.status,
                    steps_json,
                    result_json,
                    run.created_at,
                ),
            )
            conn.commit()

    def get_run(self, run_id: str) -> Optional[Run]:
        with self._conn() as conn:
            cursor = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,))
            row = cursor.fetchone()
            if not row:
                return None
            steps_data = json.loads(row["steps"])
            steps = [RunStep(**s) for s in steps_data]
            result_data = json.loads(row["result"]) if row["result"] else None
            return Run(
                run_id=row["run_id"],
                scenario=row["scenario"],
                input=json.loads(row["input_data"]),
                status=row["status"],
                steps=steps,
                result=result_data,
                created_at=row["created_at"],
            )

    def list_runs(self, limit: int = 20, scenario: Optional[str] = None) -> List[Dict]:
        """Return recent collaboration runs (newest first) with audit summary counters."""
        safe_limit = max(1, min(100, int(limit)))
        with self._conn() as conn:
            if scenario:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE scenario = ? ORDER BY rowid DESC LIMIT ?",
                    (scenario.strip(), safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM runs ORDER BY rowid DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()

        items = []
        for r in rows:
            steps = json.loads(r["steps"]) if r["steps"] else []
            res = json.loads(r["result"]) if r["result"] else {}
            items.append(
                {
                    "run_id": r["run_id"],
                    "scenario": r["scenario"],
                    "status": r["status"],
                    "input": json.loads(r["input_data"]) if r["input_data"] else {},
                    "steps_count": len(steps),
                    "summary": res.get("summary") or res.get("error") or "",
                    "blocked_count": len(res.get("blocked_agents", [])),
                    "schema_rejection_count": len(res.get("schema_rejections", [])),
                    "forged_receipt_count": len(res.get("forged_receipt_rejections", [])),
                    "outlier_count": len(res.get("peer_outliers", [])),
                    "prior_outlier_count": len(res.get("prior_outliers", [])),
                    "backup_failover_count": len(res.get("backup_failovers", [])),
                    "reference_source": res.get("reference_source") or "none",
                    "recovered_count": len(res.get("recovered_agents", [])),
                    "quote_receipt_id": (res.get("best_quote") or {}).get("quote_id"),
                    "created_at": r["created_at"],
                }
            )
        return items

    def record_clean_item_price(self, agent_id: str, item: str, unit_price: float):
        """Persist an anomaly-free, schema-valid observed unit price as a cross-run cold-quorum prior."""
        item_key = _normalize_item_key(item)
        if not item_key or unit_price <= 0:
            return
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO item_price_history (item_key, item_display, agent_id, unit_price, recorded_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (item_key, item.strip(), agent_id, float(unit_price), now_iso),
            )
            # Cap stored history per item key to the latest 60 observations
            conn.execute(
                """
                DELETE FROM item_price_history
                WHERE item_key = ? AND id NOT IN (
                    SELECT id FROM item_price_history WHERE item_key = ? ORDER BY id DESC LIMIT 60
                )
                """,
                (item_key, item_key),
            )
            conn.commit()

    def get_item_price_prior(self, item: str, min_samples: int = 2) -> Optional[Dict]:
        """Compute historical median price prior from prior clean runs."""
        item_key = _normalize_item_key(item)
        if not item_key:
            return None
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT item_display, unit_price, agent_id, recorded_at
                FROM item_price_history
                WHERE item_key = ?
                ORDER BY id DESC
                LIMIT 60
                """,
                (item_key,),
            ).fetchall()
        if len(rows) < min_samples:
            return None
        prices = [float(r["unit_price"]) for r in rows if float(r["unit_price"]) > 0]
        if len(prices) < min_samples:
            return None
        med = float(statistics.median(prices))
        return {
            "item_key": item_key,
            "item_display": rows[0]["item_display"],
            "source": "historical_item_prior",
            "median_price": round(med, 1),
            "sample_count": len(prices),
            "min_price": round(min(prices), 1),
            "max_price": round(max(prices), 1),
            "safe_low": round(med * 0.35, 1),
            "safe_high": round(med * 3.0, 1),
            "contributors": sorted({r["agent_id"] for r in rows}),
            "last_recorded_at": rows[0]["recorded_at"],
        }

    def get_catalog_price_prior(
        self, item: str, exclude_agent_ids: Optional[set] = None
    ) -> Optional[Dict]:
        """Build a cold-start reference price prior from verified peer storefronts' published catalogs."""
        target_key = _normalize_item_key(item)
        if not target_key:
            return None
        excluded = exclude_agent_ids or set()
        prices: List[float] = []
        contributors: List[str] = []
        display = item.strip()
        for ag in self.list_agents():
            if ag.id in excluded or ag.trust_breakdown.verifiable < 15:
                continue
            for entry in ag.catalog or []:
                ek = _normalize_item_key(entry.item)
                if ek and (ek == target_key or ek in target_key or target_key in ek):
                    prices.append(float(entry.unit_price))
                    contributors.append(ag.id)
                    display = entry.item
                    break
        if not prices:
            return None
        med = float(statistics.median(prices))
        return {
            "item_key": target_key,
            "item_display": display,
            "source": "verified_catalog_prior",
            "median_price": round(med, 1),
            "sample_count": len(prices),
            "min_price": round(min(prices), 1),
            "max_price": round(max(prices), 1),
            "safe_low": round(med * 0.35, 1),
            "safe_high": round(med * 3.0, 1),
            "contributors": sorted(set(contributors)),
            "last_recorded_at": None,
        }

    def list_price_priors(self, limit: int = 20) -> List[Dict]:
        """Summarize active price reference bands (historical clean quotes merged with verified peer catalogs)."""
        priors_by_key: Dict[str, Dict] = {}
        with self._conn() as conn:
            hist_rows = conn.execute(
                """
                SELECT item_key, item_display, unit_price, agent_id, recorded_at
                FROM item_price_history
                ORDER BY id DESC
                """
            ).fetchall()

        hist_grouped: Dict[str, List[sqlite3.Row]] = {}
        for r in hist_rows:
            hist_grouped.setdefault(r["item_key"], []).append(r)

        for key, rows in hist_grouped.items():
            prices = [float(r["unit_price"]) for r in rows if float(r["unit_price"]) > 0]
            if not prices:
                continue
            med = float(statistics.median(prices))
            priors_by_key[key] = {
                "item_key": key,
                "item_display": rows[0]["item_display"],
                "source": "historical_item_prior" if len(prices) >= 2 else "historical_single",
                "median_price": round(med, 1),
                "sample_count": len(prices),
                "min_price": round(min(prices), 1),
                "max_price": round(max(prices), 1),
                "safe_low": round(med * 0.35, 1),
                "safe_high": round(med * 3.0, 1),
                "contributors_count": len({r["agent_id"] for r in rows}),
                "last_recorded_at": rows[0]["recorded_at"],
            }

        # Supplement with verified catalog priors for items lacking >= 2 historical runs
        cat_grouped: Dict[str, Tuple[str, List[float], set]] = {}
        for ag in self.list_agents():
            if ag.trust_breakdown.verifiable < 15:
                continue
            for entry in ag.catalog or []:
                ek = _normalize_item_key(entry.item)
                if not ek:
                    continue
                if ek not in cat_grouped:
                    cat_grouped[ek] = (entry.item, [], set())
                cat_grouped[ek][1].append(float(entry.unit_price))
                cat_grouped[ek][2].add(ag.id)

        for key, (disp, prices, sellers) in cat_grouped.items():
            existing = priors_by_key.get(key)
            if existing and existing["sample_count"] >= 2:
                existing["catalog_peer_count"] = len(sellers)
                continue
            med = float(statistics.median(prices))
            priors_by_key[key] = {
                "item_key": key,
                "item_display": disp,
                "source": "verified_catalog_prior",
                "median_price": round(med, 1),
                "sample_count": len(prices),
                "min_price": round(min(prices), 1),
                "max_price": round(max(prices), 1),
                "safe_low": round(med * 0.35, 1),
                "safe_high": round(med * 3.0, 1),
                "contributors_count": len(sellers),
                "catalog_peer_count": len(sellers),
                "last_recorded_at": existing["last_recorded_at"] if existing else None,
            }

        ordered = sorted(
            priors_by_key.values(),
            key=lambda p: (
                0 if p["source"] == "historical_item_prior" else 1,
                -p["sample_count"],
                p["item_display"],
            ),
        )
        return ordered[: max(1, min(50, int(limit)))]

    def get_digest_history(self, agent_id: str, limit: int = 20) -> List[Dict]:
        """Return newest-first catalog digest snapshots with field-level diff summaries."""
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT catalog_digest, price_range, hours, catalog_json, change_source, changed_at
                FROM catalog_digest_history
                WHERE agent_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (agent_id, max(1, min(50, int(limit)))),
            ).fetchall()

        out: List[Dict] = []
        for idx, r in enumerate(rows):
            cat = json.loads(r["catalog_json"]) if r["catalog_json"] else []
            changed_fields: List[str] = []
            if idx + 1 < len(rows):
                prev = rows[idx + 1]
                if prev["price_range"] != r["price_range"]:
                    changed_fields.append(f"price_range: {prev['price_range']} -> {r['price_range']}")
                if prev["hours"] != r["hours"]:
                    changed_fields.append(f"hours: {prev['hours']} -> {r['hours']}")
                if prev["catalog_json"] != r["catalog_json"]:
                    prev_cat = json.loads(prev["catalog_json"]) if prev["catalog_json"] else []
                    prev_map = {c.get("item"): c.get("unit_price") for c in prev_cat}
                    cur_map = {c.get("item"): c.get("unit_price") for c in cat}
                    if len(prev_cat) != len(cat) or set(prev_map.keys()) != set(cur_map.keys()):
                        changed_fields.append(f"catalog: {len(prev_cat)} -> {len(cat)} items")
                    else:
                        diffs = [
                            f"{k} ¥{prev_map[k]}->¥{cur_map[k]}"
                            for k in cur_map
                            if prev_map.get(k) != cur_map.get(k)
                        ]
                        changed_fields.append(
                            f"catalog: {', '.join(diffs[:3])}" if diffs else "catalog: stock/unit updated"
                        )
            out.append(
                {
                    "catalog_digest": r["catalog_digest"],
                    "price_range": r["price_range"],
                    "hours": r["hours"],
                    "catalog_count": len(cat),
                    "change_source": r["change_source"],
                    "changed_at": r["changed_at"],
                    "is_baseline": idx == len(rows) - 1,
                    "changed_fields": changed_fields,
                }
            )
        return out
