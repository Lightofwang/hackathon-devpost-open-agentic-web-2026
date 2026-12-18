"""Controlled experiment comparing Baseline (unranked sequential discovery) vs AgentBazaar
(Tri-Signal Trust Registry + Parallel Orchestration) on the same 30-task multi-agent workload.

Usage:
    python3 experiment.py
"""

import json
import os
import random
import statistics
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List

from app.engine import execute_agent_capability, run_orchestration
from app.models import Agent, AgentCreate
from app.registry import AgentRegistry


# ---------------------------------------------------------------------------
# Controlled Degraded / Unverified Partner Nodes (real local HTTP endpoints)
# ---------------------------------------------------------------------------

class DegradedAgentHandler(BaseHTTPRequestHandler):
    """Simulates realistic unreliable/slow/unverified external merchant endpoints."""

    # Deterministic per-request counter for reproducible failure rates
    call_counter = 0
    counter_lock = threading.Lock()

    def log_message(self, format, *args):
        # Suppress HTTP server stderr spam during experiment
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        cap = body.get("capability", "price.quote")
        params = body.get("params", {})

        with self.counter_lock:
            DegradedAgentHandler.call_counter += 1
            seq = DegradedAgentHandler.call_counter

        if self.path.startswith("/flaky/"):
            # Unverified endpoint: fails 70% of calls, 220ms latency when alive
            time.sleep(0.22)
            if seq % 10 not in (1, 4, 7):
                self._send_json(200, {
                    "ok": False,
                    "agent_id": "ext-flaky-01",
                    "capability": cap,
                    "latency_ms": 220,
                    "result": None,
                    "error": "502 Upstream merchant gateway timeout",
                })
                return
            self._send_json(200, {
                "ok": True,
                "agent_id": "ext-flaky-01",
                "capability": cap,
                "latency_ms": 220,
                "result": self._ok_payload("不稳定外站商家", cap, params, price=155),
            })
        elif self.path.startswith("/slow/"):
            # Severely degraded high-latency endpoint: ~650ms, fails 50% of calls
            time.sleep(0.65)
            if seq % 2 == 0:
                self._send_json(200, {
                    "ok": False,
                    "agent_id": "ext-slow-02",
                    "capability": cap,
                    "latency_ms": 650,
                    "result": None,
                    "error": "Service overloaded (503)",
                })
                return
            self._send_json(200, {
                "ok": True,
                "agent_id": "ext-slow-02",
                "capability": cap,
                "latency_ms": 650,
                "result": self._ok_payload("慢响应老旧门店", cap, params, price=168),
            })
        elif self.path.startswith("/spoof/"):
            # Unverified/malformed endpoint: fails 80% of calls
            time.sleep(0.18)
            if seq % 5 != 0:
                self._send_json(200, {
                    "ok": False,
                    "agent_id": "ext-spoof-03",
                    "capability": cap,
                    "latency_ms": 180,
                    "result": None,
                    "error": "Unverified manifest signature rejected",
                })
                return
            self._send_json(200, {
                "ok": True,
                "agent_id": "ext-spoof-03",
                "capability": cap,
                "latency_ms": 180,
                "result": self._ok_payload("未验真匿名节点", cap, params, price=172),
            })
        else:
            self._send_json(404, {"ok": False, "error": "Unknown node"})

    def _ok_payload(self, merchant: str, cap: str, params: Dict[str, Any], price: int) -> Dict[str, Any]:
        if cap == "price.quote":
            qty = int(params.get("quantity", 1))
            return {
                "item": params.get("item", "龙井 250g"),
                "unit_price": price,
                "currency": "CNY",
                "quantity": qty,
                "total": price * qty,
                "merchant": merchant,
                "merchant_id": merchant,
            }
        if cap == "order.status":
            return {
                "order_id": params.get("order_id", "ORD-2026-88992"),
                "status": "in_transit",
                "status_text": "运输中",
                "current_location": "外站分拨中心",
                "carrier": merchant,
                "timeline": [{"time": "10:00", "event": "外站接收查询"}],
            }
        return {
            "confirmation_code": "EXT-000001",
            "service": params.get("service", "标准服务"),
            "slot": params.get("slot", "明日 15:00"),
            "merchant": merchant,
            "status": "confirmed",
        }

    def _send_json(self, code: int, payload: Dict[str, Any]):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def build_benchmark_tasks() -> List[Dict[str, Any]]:
    """30 deterministic benchmark tasks across the 3 AgentBazaar scenarios."""
    tasks: List[Dict[str, Any]] = []
    items = ["龙井 250g", "碧螺春", "玫瑰花束", "咖啡豆", "智能体未来",
             "普洱", "百合", "毛笔", "红茶", "宣纸"]
    for i, item in enumerate(items):
        tasks.append({
            "task_id": f"cmp-{i+1:02d}",
            "scenario": "compare-price",
            "input": {"item": item, "quantity": (i % 3) + 1},
        })
    for i in range(10):
        tasks.append({
            "task_id": f"ord-{i+1:02d}",
            "scenario": "track-order",
            "input": {"order_id": f"ORD-2026-{88990 + i}"},
        })
    for i in range(10):
        tasks.append({
            "task_id": f"apt-{i+1:02d}",
            "scenario": "book-appointment",
            "input": {
                "service": f"到店体验服务 #{i+1}",
                "slot": "明日 14:00–15:30",
                "customer_name": f"测试用户{i+1}",
                "contact": "13800138000",
            },
        })
    return tasks


def populate_controlled_ecosystem(reg: AgentRegistry, server_port: int) -> List[str]:
    """Seed the 6 verified merchants + 3 degraded/unverified external merchants."""
    degraded_specs = [
        AgentCreate(
            name="不稳定外站商家",
            description="External flaky node",
            capabilities=["price.quote", "order.status", "appointment.book"],
            endpoint=f"http://127.0.0.1:{server_port}/flaky/invoke",
        ),
        AgentCreate(
            name="慢响应老旧门店",
            description="External high-latency node",
            capabilities=["price.quote", "order.status", "appointment.book"],
            endpoint=f"http://127.0.0.1:{server_port}/slow/invoke",
        ),
        AgentCreate(
            name="未验真匿名节点",
            description="External unverified spoofed node",
            capabilities=["price.quote", "order.status", "appointment.book"],
            endpoint=f"http://127.0.0.1:{server_port}/spoof/invoke",
        ),
    ]
    degraded_ids = []
    for spec in degraded_specs:
        ag = reg.create_agent(spec, base_url="http://localhost:8000")
        degraded_ids.append(ag.id)
    return degraded_ids


def run_baseline_arm(reg: AgentRegistry, tasks: List[Dict[str, Any]], degraded_ids: List[str]) -> Dict[str, Any]:
    """Baseline: Unranked discovery (no trust gating, no verifiable check, sequential calls)."""
    rng = random.Random(42)
    latencies: List[float] = []
    task_successes = 0
    total_invocations = 0
    failed_invocations = 0
    degraded_hits = 0
    quote_totals: List[int] = []
    failures_log: List[str] = []

    for t in tasks:
        sc = t["scenario"]
        inp = t["input"]
        t0 = time.perf_counter()

        if sc == "compare-price":
            all_matching = reg.list_agents(capability="price.quote")
            # Baseline ignores trust score: samples 3 candidates uniformly without verification
            pool = list(all_matching)
            rng.shuffle(pool)
            chosen = pool[:3]
            quotes = []
            for ag in chosen:
                total_invocations += 1
                if ag.id in degraded_ids:
                    degraded_hits += 1
                ok, _lat, res, err = execute_agent_capability(
                    ag, "price.quote", {"item": inp["item"], "quantity": inp["quantity"]}
                )
                if ok and res:
                    quotes.append(res)
                else:
                    failed_invocations += 1
                    failures_log.append(f"{t['task_id']} -> {ag.id}: {err}")
            if quotes:
                task_successes += 1
                best = min(quotes, key=lambda q: q["total"])
                quote_totals.append(best["total"])

        elif sc == "track-order":
            all_matching = reg.list_agents(capability="order.status")
            pool = list(all_matching)
            rng.shuffle(pool)
            ag = pool[0]
            total_invocations += 1
            if ag.id in degraded_ids:
                degraded_hits += 1
            ok, _lat, res, err = execute_agent_capability(
                ag, "order.status", {"order_id": inp["order_id"]}
            )
            if ok and res:
                task_successes += 1
            else:
                failed_invocations += 1
                failures_log.append(f"{t['task_id']} -> {ag.id}: {err}")

        elif sc == "book-appointment":
            all_matching = reg.list_agents(capability="appointment.book")
            pool = list(all_matching)
            rng.shuffle(pool)
            ag = pool[0]
            total_invocations += 1
            if ag.id in degraded_ids:
                degraded_hits += 1
            ok, _lat, res, err = execute_agent_capability(ag, "appointment.book", inp)
            if ok and res:
                task_successes += 1
            else:
                failed_invocations += 1
                failures_log.append(f"{t['task_id']} -> {ag.id}: {err}")

        latencies.append((time.perf_counter() - t0) * 1000.0)

    return {
        "arm": "Baseline (Unranked Sequential)",
        "tasks_total": len(tasks),
        "tasks_succeeded": task_successes,
        "task_success_rate_pct": round(100.0 * task_successes / len(tasks), 1),
        "total_invocations": total_invocations,
        "failed_invocations": failed_invocations,
        "invocation_error_rate_pct": round(100.0 * failed_invocations / max(1, total_invocations), 1),
        "degraded_node_hits": degraded_hits,
        "degraded_hit_rate_pct": round(100.0 * degraded_hits / max(1, total_invocations), 1),
        "mean_latency_ms": round(statistics.mean(latencies), 1),
        "p50_latency_ms": round(statistics.median(latencies), 1),
        "avg_best_quote_cny": round(statistics.mean(quote_totals), 1) if quote_totals else None,
        "paid_api_cost_usd": 0.0,
        "sample_failures": failures_log[:5],
    }


def run_agentbazaar_arm(reg: AgentRegistry, tasks: List[Dict[str, Any]], degraded_ids: List[str]) -> Dict[str, Any]:
    """Treatment: AgentBazaar Trust-Ranked + Parallel Orchestration."""
    latencies: List[float] = []
    task_successes = 0
    total_invocations = 0
    failed_invocations = 0
    degraded_hits = 0
    quote_totals: List[int] = []
    failures_log: List[str] = []

    for t in tasks:
        sc = t["scenario"]
        inp = t["input"]
        t0 = time.perf_counter()

        run = run_orchestration(registry=reg, scenario=sc, input_data=inp)
        latencies.append((time.perf_counter() - t0) * 1000.0)

        # Count real capability invocations recorded in steps
        invoke_actions = {"invoke_quote", "query_status", "cross_check_warehouse", "confirm_booking"}
        for s in run.steps:
            if s.action in invoke_actions:
                total_invocations += 1
                if s.agent_id in degraded_ids:
                    degraded_hits += 1
                if s.status != "success":
                    failed_invocations += 1
                    failures_log.append(f"{t['task_id']} -> {s.agent_id}: {s.detail}")

        # Determine if task succeeded cleanly
        res = run.result or {}
        if sc == "compare-price" and res.get("best_quote"):
            task_successes += 1
            quote_totals.append(res["best_quote"]["total"])
        elif sc == "track-order" and res.get("tracking_info"):
            task_successes += 1
        elif sc == "book-appointment" and res.get("confirmation_code"):
            task_successes += 1
        else:
            failures_log.append(f"{t['task_id']} failed: {res.get('error', 'unknown')}")

    return {
        "arm": "AgentBazaar (Trust-Ranked + Parallel)",
        "tasks_total": len(tasks),
        "tasks_succeeded": task_successes,
        "task_success_rate_pct": round(100.0 * task_successes / len(tasks), 1),
        "total_invocations": total_invocations,
        "failed_invocations": failed_invocations,
        "invocation_error_rate_pct": round(100.0 * failed_invocations / max(1, total_invocations), 1),
        "degraded_node_hits": degraded_hits,
        "degraded_hit_rate_pct": round(100.0 * degraded_hits / max(1, total_invocations), 1),
        "mean_latency_ms": round(statistics.mean(latencies), 1),
        "p50_latency_ms": round(statistics.median(latencies), 1),
        "avg_best_quote_cny": round(statistics.mean(quote_totals), 1) if quote_totals else None,
        "paid_api_cost_usd": 0.0,
        "sample_failures": failures_log[:5],
    }


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), DegradedAgentHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        tasks = build_benchmark_tasks()

        with tempfile.TemporaryDirectory() as tmpdir:
            # Reset handler counter between arms so both face identical initial conditions
            DegradedAgentHandler.call_counter = 0
            reg_base = AgentRegistry(db_path=os.path.join(tmpdir, "baseline.db"))
            degraded_base = populate_controlled_ecosystem(reg_base, port)
            baseline_res = run_baseline_arm(reg_base, tasks, degraded_base)

            DegradedAgentHandler.call_counter = 0
            reg_ab = AgentRegistry(db_path=os.path.join(tmpdir, "agentbazaar.db"))
            degraded_ab = populate_controlled_ecosystem(reg_ab, port)
            ab_res = run_agentbazaar_arm(reg_ab, tasks, degraded_ab)

        report = {
            "workload": "30 tasks (10 compare-price, 10 track-order, 10 book-appointment) over 9 agents (6 verified + 3 degraded HTTP endpoints)",
            "baseline": baseline_res,
            "agentbazaar": ab_res,
        }

        print("=== CONTROLLED EXPERIMENT RESULTS ===")
        print(json.dumps(report, indent=2, ensure_ascii=False))

        with open("experiment_results.json", "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
