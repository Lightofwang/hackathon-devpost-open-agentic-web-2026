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
from app.manifest import evaluate_source_verifiability
from app.models import Agent, AgentCreate, AgentUpdate, CatalogItem, TrustBreakdown, Run, RunStep
from app.seed import SEED_AGENTS

DEFAULT_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "agentbazaar.db"
)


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
            cursor = conn.execute("SELECT COUNT(*) as count FROM agents")
            row = cursor.fetchone()
            if row and row["count"] == 0:
                self._seed_initial_data(conn)
            else:
                log_row = conn.execute("SELECT COUNT(*) as count FROM invocation_logs").fetchone()
                if log_row and log_row["count"] == 0:
                    self._seed_invocation_logs(conn)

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

    def reset_to_seeds(self):
        with self._conn() as conn:
            conn.execute("DELETE FROM agents")
            conn.execute("DELETE FROM runs")
            conn.execute("DELETE FROM invocation_logs")
            self._seed_initial_data(conn)

    def _row_to_agent(self, row: sqlite3.Row) -> Agent:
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

        agents = [self._row_to_agent(r) for r in rows]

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
                return self._row_to_agent(row)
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
                    "outlier_count": len(res.get("peer_outliers", [])),
                    "recovered_count": len(res.get("recovered_agents", [])),
                    "quote_receipt_id": (res.get("best_quote") or {}).get("quote_id"),
                    "created_at": r["created_at"],
                }
            )
        return items
