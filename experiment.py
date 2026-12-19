"""Controlled experiment comparing a Stronger Baseline (Latency-Greedy + 1-Retry Sequential)
vs AgentBazaar (Tri-Signal Trust + Manifest Verification + Circuit Breaker + Parallel Orchestration)
on a 60-task multi-agent workload over 10 agents (6 verified + 4 degraded/brownout HTTP endpoints).

Usage:
    python3 experiment.py
"""

import json
import os
import statistics
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List

from app.engine import execute_agent_capability, run_orchestration
from app.manifest import compute_manifest_signature
from app.models import AgentCreate
from app.registry import AgentRegistry


# ---------------------------------------------------------------------------
# Controlled Degraded / Unverified / Brownout Partner Nodes (real HTTP)
# ---------------------------------------------------------------------------

class DegradedAgentHandler(BaseHTTPRequestHandler):
    """Simulates realistic unreliable, slow, spoofed, and mid-run brownout HTTP endpoints."""

    call_counter = 0
    brownout_calls = 0
    counter_lock = threading.Lock()
    brownout_agent_id = ""

    def log_message(self, format, *args):
        return

    def do_GET(self):
        if self.path == "/.well-known/agent-network.json":
            host = self.headers.get("Host", "127.0.0.1")
            agent_entries = [
                {
                    "id": self.brownout_agent_id or "ext-brownout-04",
                    "name": "突发故障外站商户",
                    "capabilities": ["price.quote", "order.status", "appointment.book"],
                    "endpoint": f"http://{host}/brownout/invoke",
                }
            ]
            sig = compute_manifest_signature("partner-brownout", "0.1", agent_entries)
            self._send_json(
                200,
                {
                    "network": "partner-brownout",
                    "version": "0.1",
                    "name": "Partner Brownout Test Site",
                    "signature": sig,
                    "agents": agent_entries,
                },
            )
            return
        self._send_json(404, {"ok": False, "error": "Not found"})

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
            if self.path.startswith("/brownout/"):
                DegradedAgentHandler.brownout_calls += 1
                b_seq = DegradedAgentHandler.brownout_calls
            else:
                b_seq = 0

        if self.path.startswith("/flaky/"):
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
        elif self.path.startswith("/brownout/"):
            # Verified initially, healthy for first 2 calls, then suffers sustained outage
            if b_seq <= 2:
                time.sleep(0.09)
                self._send_json(200, {
                    "ok": True,
                    "agent_id": "ext-brownout-04",
                    "capability": cap,
                    "latency_ms": 90,
                    "result": self._ok_payload("突发故障外站商户", cap, params, price=149),
                })
            else:
                time.sleep(0.28)
                self._send_json(200, {
                    "ok": False,
                    "agent_id": "ext-brownout-04",
                    "capability": cap,
                    "latency_ms": 280,
                    "result": None,
                    "error": "500 Runtime merchant backend brownout",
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
                "in_stock": True,
                "stock_qty": 15,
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


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def build_benchmark_tasks() -> List[Dict[str, Any]]:
    """60 deterministic benchmark tasks across the 3 AgentBazaar scenarios."""
    tasks: List[Dict[str, Any]] = []
    items = [
        "龙井 250g", "碧螺春", "玫瑰花束", "咖啡豆", "智能体未来",
        "普洱", "百合", "毛笔", "红茶", "宣纸",
        "挂耳包", "拿铁豆", "向日葵", "开放网络简史", "墨汁",
        "屏幕更换", "电池更换", "清洁除尘", "Python编程", "龙井 250g",
    ]
    for i, item in enumerate(items):
        tasks.append({
            "task_id": f"cmp-{i+1:02d}",
            "scenario": "compare-price",
            "input": {"item": item, "quantity": (i % 3) + 1},
        })

    order_prefixes = ["ORD-2026", "ORD-CAFE", "ORD-TEA", "ORD-REPAIR"]
    for i in range(20):
        pfx = order_prefixes[i % len(order_prefixes)]
        tasks.append({
            "task_id": f"ord-{i+1:02d}",
            "scenario": "track-order",
            "input": {"order_id": f"{pfx}-{88990 + i}"},
        })

    slots = ["明日 10:30–11:30", "明日 14:00–15:30", "周六 16:00–17:00", "周日 11:00–12:00"]
    for i in range(20):
        tasks.append({
            "task_id": f"apt-{i+1:02d}",
            "scenario": "book-appointment",
            "input": {
                "service": f"到店体验服务 #{i+1}",
                "slot": slots[i % len(slots)],
                "customer_name": f"测试用户{i+1}",
                "contact": "13800138000",
            },
        })
    return tasks


def populate_controlled_ecosystem(reg: AgentRegistry, server_port: int) -> List[str]:
    """Seed the 6 verified merchants + 4 degraded/unverified/brownout external merchants."""
    degraded_specs = [
        AgentCreate(
            name="突发故障外站商户",
            description="Verified external node that suffers mid-run brownout",
            capabilities=["price.quote", "order.status", "appointment.book"],
            endpoint=f"http://127.0.0.1:{server_port}/brownout/invoke",
        ),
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
    for idx, spec in enumerate(degraded_specs):
        # First node simulates an HTTPS-verified high-trust merchant (verifiable=30, 15 ok warm-up calls -> trust 100)
        # that suffers a sudden mid-run brownout after 2 benchmark calls.
        node_base = f"http://127.0.0.1:{server_port}" if idx == 0 else "http://localhost:8000"
        ag = reg.create_agent(spec, base_url=node_base)
        if idx == 0:
            for _ in range(15):
                reg.record_invocation(ag.id, ok=True, latency_ms=95)
        degraded_ids.append(ag.id)
    return degraded_ids


def run_stronger_baseline_arm(
    reg: AgentRegistry, tasks: List[Dict[str, Any]], degraded_ids: List[str]
) -> Dict[str, Any]:
    """Stronger Baseline: Latency-Greedy + 1-Retry Sequential (no trust/source/circuit gating)."""
    latencies: List[float] = []
    task_successes = 0
    total_invocations = 0
    failed_invocations = 0
    degraded_hits = 0
    quote_totals: List[int] = []
    failures_log: List[str] = []

    for idx, t in enumerate(tasks):
        sc = t["scenario"]
        inp = t["input"]
        t0 = time.perf_counter()

        if sc == "compare-price":
            # Latency-first candidates (unverified nodes have default 150ms p50, so they rank high)
            pool = reg.list_agents(capability="price.quote", sort="latency")
            # Rotate start offset slightly across tasks to simulate multi-client spread, take 3
            offset = idx % max(1, len(pool) - 2)
            chosen = pool[offset : offset + 3]
            quotes = []
            for ag in chosen:
                total_invocations += 1
                if ag.id in degraded_ids:
                    degraded_hits += 1
                ok, lat, res, err = execute_agent_capability(
                    ag, "price.quote", {"item": inp["item"], "quantity": inp["quantity"]}
                )
                reg.record_invocation(ag.id, ok, lat)
                if ok and res:
                    quotes.append(res)
                else:
                    failed_invocations += 1
                    failures_log.append(f"{t['task_id']} -> {ag.id}: {err}")
            if not quotes and len(pool) > offset + 3:
                # 1-retry fallback
                fb = pool[offset + 3]
                total_invocations += 1
                if fb.id in degraded_ids:
                    degraded_hits += 1
                ok, lat, res, err = execute_agent_capability(
                    fb, "price.quote", {"item": inp["item"], "quantity": inp["quantity"]}
                )
                reg.record_invocation(fb.id, ok, lat)
                if ok and res:
                    quotes.append(res)
                else:
                    failed_invocations += 1
            if quotes:
                task_successes += 1
                best = min(quotes, key=lambda q: q["total"])
                quote_totals.append(best["total"])

        elif sc in ("track-order", "book-appointment"):
            cap = "order.status" if sc == "track-order" else "appointment.book"
            pool = reg.list_agents(capability=cap, sort="latency")
            succeeded = False
            # Try primary + up to 1 retry (2 attempts max)
            for attempt_idx in range(min(2, len(pool))):
                ag = pool[(idx + attempt_idx) % len(pool)]
                total_invocations += 1
                if ag.id in degraded_ids:
                    degraded_hits += 1
                ok, lat, res, err = execute_agent_capability(ag, cap, inp)
                reg.record_invocation(ag.id, ok, lat)
                if ok and res:
                    succeeded = True
                    break
                failed_invocations += 1
                failures_log.append(f"{t['task_id']} -> {ag.id}: {err}")
            if succeeded:
                task_successes += 1

        latencies.append((time.perf_counter() - t0) * 1000.0)

    return {
        "arm": "Stronger Baseline (Latency-Greedy + 1-Retry Sequential)",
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
        "p95_latency_ms": round(_percentile(latencies, 95), 1),
        "avg_best_quote_cny": round(statistics.mean(quote_totals), 1) if quote_totals else None,
        "paid_api_cost_usd": 0.0,
        "sample_failures": failures_log[:6],
    }


def run_agentbazaar_arm(
    reg: AgentRegistry, tasks: List[Dict[str, Any]], degraded_ids: List[str]
) -> Dict[str, Any]:
    """Treatment: AgentBazaar (Trust + Source Verification + Circuit Breaker + Parallel)."""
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

        invoke_actions = {"invoke_quote", "query_status", "cross_check_warehouse", "confirm_booking"}
        for s in run.steps:
            if s.action in invoke_actions:
                total_invocations += 1
                if s.agent_id in degraded_ids:
                    degraded_hits += 1
                if s.status != "success":
                    failed_invocations += 1
                    failures_log.append(f"{t['task_id']} -> {s.agent_id}: {s.detail}")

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
        "arm": "AgentBazaar (Trust + Verification + Circuit Breaker + Parallel)",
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
        "p95_latency_ms": round(_percentile(latencies, 95), 1),
        "avg_best_quote_cny": round(statistics.mean(quote_totals), 1) if quote_totals else None,
        "paid_api_cost_usd": 0.0,
        "sample_failures": failures_log[:6],
    }


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), DegradedAgentHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        tasks = build_benchmark_tasks()

        with tempfile.TemporaryDirectory() as tmpdir:
            DegradedAgentHandler.call_counter = 0
            DegradedAgentHandler.brownout_calls = 0
            reg_base = AgentRegistry(db_path=os.path.join(tmpdir, "baseline.db"))
            degraded_base = populate_controlled_ecosystem(reg_base, port)
            baseline_res = run_stronger_baseline_arm(reg_base, tasks, degraded_base)

            DegradedAgentHandler.call_counter = 0
            DegradedAgentHandler.brownout_calls = 0
            reg_ab = AgentRegistry(db_path=os.path.join(tmpdir, "agentbazaar.db"))
            degraded_ab = populate_controlled_ecosystem(reg_ab, port)
            ab_res = run_agentbazaar_arm(reg_ab, tasks, degraded_ab)

        report = {
            "workload": "60 tasks (20 compare-price, 20 track-order, 20 book-appointment) over 10 agents (6 verified + 4 degraded/brownout HTTP endpoints)",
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
