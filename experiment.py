"""Controlled experiment comparing a Stronger Parallel Baseline
(Latency-Greedy + Parallel Compare + 1-Retry) vs AgentBazaar
(Tri-Signal Trust + Manifest Verification + Tri-State Circuit Breaker + Landed-Cost Parallel)
on a 90-task multi-agent workload over 11 agents
(6 verified local merchants + 5 real-HTTP degraded/brownout/recovering nodes).

Usage:
    python3 experiment.py
"""

import argparse
import concurrent.futures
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
# Controlled Degraded / Unverified / Brownout / Transient-Recovery HTTP Nodes
# ---------------------------------------------------------------------------

class DegradedAgentHandler(BaseHTTPRequestHandler):
    """Simulates realistic unreliable, slow, spoofed, brownout, and recovering HTTP endpoints."""

    call_counter = 0
    brownout_calls = 0
    transient_calls = 0
    transient_post_recovery_ok = 0
    counter_lock = threading.Lock()
    brownout_agent_id = ""
    transient_agent_id = ""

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
                },
                {
                    "id": self.transient_agent_id or "ext-transient-05",
                    "name": "闪断恢复外站商户",
                    "capabilities": ["price.quote", "order.status", "appointment.book"],
                    "endpoint": f"http://{host}/transient/invoke",
                },
            ]
            sig = compute_manifest_signature("partner-adversarial", "0.1", agent_entries)
            self._send_json(
                200,
                {
                    "network": "partner-adversarial",
                    "version": "0.1",
                    "name": "Partner Adversarial Test Site",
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
                t_seq = 0
            elif self.path.startswith("/transient/"):
                DegradedAgentHandler.transient_calls += 1
                t_seq = DegradedAgentHandler.transient_calls
                b_seq = 0
            else:
                b_seq = 0
                t_seq = 0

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
                "result": self._ok_payload("不稳定外站商家", cap, params, price=155, shipping=8),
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
                "result": self._ok_payload("慢响应老旧门店", cap, params, price=168, shipping=8),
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
                "result": self._ok_payload("未验真匿名节点", cap, params, price=172, shipping=8),
            })
        elif self.path.startswith("/brownout/"):
            # Verified initially, healthy for first 2 calls, then sustained outage
            if b_seq <= 2:
                time.sleep(0.09)
                self._send_json(200, {
                    "ok": True,
                    "agent_id": "ext-brownout-04",
                    "capability": cap,
                    "latency_ms": 90,
                    "result": self._ok_payload("突发故障外站商户", cap, params, price=149, shipping=0),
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
        elif self.path.startswith("/transient/"):
            # Verified initially, healthy calls 1-2, outage window calls 3-6, recovers from call 7+
            if t_seq <= 2:
                time.sleep(0.085)
                self._send_json(200, {
                    "ok": True,
                    "agent_id": "ext-transient-05",
                    "capability": cap,
                    "latency_ms": 85,
                    "result": self._ok_payload("闪断恢复外站商户", cap, params, price=116, shipping=0),
                })
            elif 3 <= t_seq <= 6:
                time.sleep(0.26)
                self._send_json(200, {
                    "ok": False,
                    "agent_id": "ext-transient-05",
                    "capability": cap,
                    "latency_ms": 260,
                    "result": None,
                    "error": "503 Transient deployment restart window",
                })
            else:
                time.sleep(0.085)
                with self.counter_lock:
                    DegradedAgentHandler.transient_post_recovery_ok += 1
                self._send_json(200, {
                    "ok": True,
                    "agent_id": "ext-transient-05",
                    "capability": cap,
                    "latency_ms": 85,
                    "result": self._ok_payload("闪断恢复外站商户", cap, params, price=114, shipping=0),
                })
        else:
            self._send_json(404, {"ok": False, "error": "Unknown node"})

    def _ok_payload(
        self, merchant: str, cap: str, params: Dict[str, Any], price: int, shipping: int = 0
    ) -> Dict[str, Any]:
        if cap == "price.quote":
            qty = max(1, int(params.get("quantity", 1)))
            total = price * qty
            ship_fee = 0 if (total >= 99 or shipping == 0) else shipping
            return {
                "item": params.get("item", "龙井 250g"),
                "unit_price": price,
                "currency": "CNY",
                "quantity": qty,
                "total": total,
                "shipping_fee": ship_fee,
                "landed_total": total + ship_fee,
                "in_stock": True,
                "stock_qty": 18,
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


def _reset_handler_counters():
    DegradedAgentHandler.call_counter = 0
    DegradedAgentHandler.brownout_calls = 0
    DegradedAgentHandler.transient_calls = 0
    DegradedAgentHandler.transient_post_recovery_ok = 0


def build_benchmark_tasks() -> List[Dict[str, Any]]:
    """90 deterministic benchmark tasks across the 3 AgentBazaar scenarios."""
    tasks: List[Dict[str, Any]] = []
    items = [
        "龙井 250g", "碧螺春", "玫瑰花束", "咖啡豆", "智能体未来",
        "普洱", "百合", "毛笔", "红茶", "宣纸",
        "挂耳包", "拿铁豆", "向日葵", "开放网络简史", "墨汁",
        "屏幕更换", "电池更换", "清洁除尘", "Python编程", "龙井 250g",
        "碧螺春", "玫瑰花束", "咖啡豆", "普洱", "宣纸",
        "毛笔", "百合", "红茶", "智能体未来", "挂耳包",
    ]
    for i, item in enumerate(items):
        tasks.append({
            "task_id": f"cmp-{i+1:02d}",
            "scenario": "compare-price",
            "input": {"item": item, "quantity": (i % 3) + 1},
        })

    order_prefixes = ["ORD-2026", "ORD-CAFE", "ORD-TEA", "ORD-REPAIR", "ORD-BOOK"]
    for i in range(30):
        pfx = order_prefixes[i % len(order_prefixes)]
        tasks.append({
            "task_id": f"ord-{i+1:02d}",
            "scenario": "track-order",
            "input": {"order_id": f"{pfx}-{88990 + i}"},
        })

    slots = ["明日 10:30–11:30", "明日 14:00–15:30", "周六 16:00–17:00", "周日 11:00–12:00", "明日 17:00–18:00"]
    for i in range(30):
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


def populate_controlled_ecosystem(reg: AgentRegistry, server_port: int) -> Dict[str, Any]:
    """Seed the 6 verified merchants + 5 real-HTTP degraded/brownout/recovering merchants."""
    specs = [
        (
            AgentCreate(
                name="突发故障外站商户",
                description="Verified external node that suffers sustained mid-run brownout",
                capabilities=["price.quote", "order.status", "appointment.book"],
                endpoint=f"http://127.0.0.1:{server_port}/brownout/invoke",
            ),
            True,
            "brownout",
        ),
        (
            AgentCreate(
                name="闪断恢复外站商户",
                description="Verified external node with transient outage window that later recovers",
                capabilities=["price.quote", "order.status", "appointment.book"],
                endpoint=f"http://127.0.0.1:{server_port}/transient/invoke",
            ),
            True,
            "transient",
        ),
        (
            AgentCreate(
                name="不稳定外站商家",
                description="External unverified flaky node",
                capabilities=["price.quote", "order.status", "appointment.book"],
                endpoint=f"http://127.0.0.1:{server_port}/flaky/invoke",
            ),
            False,
            "flaky",
        ),
        (
            AgentCreate(
                name="慢响应老旧门店",
                description="External unverified high-latency node",
                capabilities=["price.quote", "order.status", "appointment.book"],
                endpoint=f"http://127.0.0.1:{server_port}/slow/invoke",
            ),
            False,
            "slow",
        ),
        (
            AgentCreate(
                name="未验真匿名节点",
                description="External unverified spoofed node",
                capabilities=["price.quote", "order.status", "appointment.book"],
                endpoint=f"http://127.0.0.1:{server_port}/spoof/invoke",
            ),
            False,
            "spoof",
        ),
    ]
    degraded_ids = []
    unverified_ids = []
    transient_id = ""
    brownout_id = ""

    for spec, verified, tag in specs:
        node_base = f"http://127.0.0.1:{server_port}" if verified else "http://localhost:8000"
        ag = reg.create_agent(spec, base_url=node_base)
        if verified:
            for _ in range(15):
                reg.record_invocation(ag.id, ok=True, latency_ms=92)
        else:
            unverified_ids.append(ag.id)
        degraded_ids.append(ag.id)
        if tag == "transient":
            transient_id = ag.id
            DegradedAgentHandler.transient_agent_id = ag.id
        elif tag == "brownout":
            brownout_id = ag.id
            DegradedAgentHandler.brownout_agent_id = ag.id

    return {
        "degraded_ids": degraded_ids,
        "unverified_ids": unverified_ids,
        "brownout_id": brownout_id,
        "transient_id": transient_id,
    }


def run_stronger_baseline_arm(
    reg: AgentRegistry, tasks: List[Dict[str, Any]], meta: Dict[str, Any]
) -> Dict[str, Any]:
    """Stronger Baseline: Latency-Greedy + Parallel Compare (up to 4) + 1-Retry (no trust/source/circuit gating)."""
    degraded_ids = set(meta["degraded_ids"])
    unverified_ids = set(meta["unverified_ids"])
    latencies: List[float] = []
    task_successes = 0
    total_invocations = 0
    failed_invocations = 0
    degraded_hits = 0
    unverified_hits = 0
    quote_subtotals: List[int] = []
    quote_landed: List[int] = []
    out_of_stock_selected = 0
    failures_log: List[str] = []
    per_sc_ok = {"compare-price": 0, "track-order": 0, "book-appointment": 0}
    per_sc_total = {"compare-price": 0, "track-order": 0, "book-appointment": 0}

    for idx, t in enumerate(tasks):
        sc = t["scenario"]
        inp = t["input"]
        per_sc_total[sc] += 1
        t0 = time.perf_counter()

        if sc == "compare-price":
            pool = reg.list_agents(capability="price.quote", sort="latency")
            offset = idx % max(1, len(pool) - 3)
            chosen = pool[offset : offset + 4]
            quotes = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(chosen)) as ex:
                futs = {
                    ex.submit(
                        execute_agent_capability,
                        ag,
                        "price.quote",
                        {"item": inp["item"], "quantity": inp["quantity"]},
                    ): ag
                    for ag in chosen
                }
                for fut in concurrent.futures.as_completed(futs):
                    ag = futs[fut]
                    ok, lat, res, err = fut.result()
                    total_invocations += 1
                    if ag.id in degraded_ids:
                        degraded_hits += 1
                    if ag.id in unverified_ids:
                        unverified_hits += 1
                    reg.record_invocation(ag.id, ok, lat)
                    if ok and res:
                        quotes.append(res)
                    else:
                        failed_invocations += 1
                        failures_log.append(f"{t['task_id']} -> {ag.id}: {err}")

            if not quotes and len(pool) > offset + 4:
                fb = pool[offset + 4]
                total_invocations += 1
                if fb.id in degraded_ids:
                    degraded_hits += 1
                if fb.id in unverified_ids:
                    unverified_hits += 1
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
                per_sc_ok[sc] += 1
                best = min(quotes, key=lambda q: q["total"])
                if not best.get("in_stock", True):
                    out_of_stock_selected += 1
                quote_subtotals.append(int(best["total"]))
                landed = int(best.get("landed_total", best["total"] + best.get("shipping_fee", 0)))
                quote_landed.append(landed)

        elif sc in ("track-order", "book-appointment"):
            cap = "order.status" if sc == "track-order" else "appointment.book"
            pool = reg.list_agents(capability=cap, sort="latency")
            succeeded = False
            for attempt_idx in range(min(2, len(pool))):
                ag = pool[(idx + attempt_idx) % len(pool)]
                total_invocations += 1
                if ag.id in degraded_ids:
                    degraded_hits += 1
                if ag.id in unverified_ids:
                    unverified_hits += 1
                ok, lat, res, err = execute_agent_capability(ag, cap, inp)
                reg.record_invocation(ag.id, ok, lat)
                if ok and res:
                    succeeded = True
                    break
                failed_invocations += 1
                failures_log.append(f"{t['task_id']} -> {ag.id}: {err}")
            if succeeded:
                task_successes += 1
                per_sc_ok[sc] += 1

        latencies.append((time.perf_counter() - t0) * 1000.0)

    return {
        "arm": "Stronger Baseline (Latency-Greedy + Parallel Compare + 1-Retry)",
        "tasks_total": len(tasks),
        "tasks_succeeded": task_successes,
        "task_success_rate_pct": round(100.0 * task_successes / max(1, len(tasks)), 1),
        "per_scenario_success": {
            k: f"{per_sc_ok[k]}/{per_sc_total[k]}" for k in per_sc_total if per_sc_total[k]
        },
        "total_invocations": total_invocations,
        "invocations_per_success": round(total_invocations / max(1, task_successes), 2),
        "failed_invocations": failed_invocations,
        "invocation_error_rate_pct": round(100.0 * failed_invocations / max(1, total_invocations), 1),
        "degraded_node_hits": degraded_hits,
        "degraded_hit_rate_pct": round(100.0 * degraded_hits / max(1, total_invocations), 1),
        "unverified_node_hits": unverified_hits,
        "unverified_hit_rate_pct": round(100.0 * unverified_hits / max(1, total_invocations), 1),
        "mean_latency_ms": round(statistics.mean(latencies), 1),
        "p50_latency_ms": round(statistics.median(latencies), 1),
        "p95_latency_ms": round(_percentile(latencies, 95), 1),
        "p99_latency_ms": round(_percentile(latencies, 99), 1),
        "avg_best_quote_cny": round(statistics.mean(quote_subtotals), 1) if quote_subtotals else None,
        "avg_best_landed_cny": round(statistics.mean(quote_landed), 1) if quote_landed else None,
        "out_of_stock_selected": out_of_stock_selected,
        "half_open_probes": 0,
        "recoveries": 0,
        "transient_post_recovery_ok": DegradedAgentHandler.transient_post_recovery_ok,
        "paid_api_cost_usd": 0.0,
        "sample_failures": failures_log[:6],
    }


def run_agentbazaar_arm(
    reg: AgentRegistry, tasks: List[Dict[str, Any]], meta: Dict[str, Any]
) -> Dict[str, Any]:
    """Treatment: AgentBazaar (Trust + Verification + Tri-State Circuit Breaker + Landed-Cost Parallel)."""
    degraded_ids = set(meta["degraded_ids"])
    unverified_ids = set(meta["unverified_ids"])
    latencies: List[float] = []
    task_successes = 0
    total_invocations = 0
    failed_invocations = 0
    degraded_hits = 0
    unverified_hits = 0
    quote_subtotals: List[int] = []
    quote_landed: List[int] = []
    out_of_stock_selected = 0
    half_open_probes = 0
    recoveries = 0
    failures_log: List[str] = []
    per_sc_ok = {"compare-price": 0, "track-order": 0, "book-appointment": 0}
    per_sc_total = {"compare-price": 0, "track-order": 0, "book-appointment": 0}

    for t in tasks:
        sc = t["scenario"]
        inp = t["input"]
        per_sc_total[sc] += 1
        t0 = time.perf_counter()

        run = run_orchestration(registry=reg, scenario=sc, input_data=inp)
        latencies.append((time.perf_counter() - t0) * 1000.0)

        invoke_actions = {"invoke_quote", "query_status", "cross_check_warehouse", "confirm_booking"}
        for s in run.steps:
            if s.action in invoke_actions:
                total_invocations += 1
                if s.agent_id in degraded_ids:
                    degraded_hits += 1
                if s.agent_id in unverified_ids:
                    unverified_hits += 1
                if s.status != "success":
                    failed_invocations += 1
                    failures_log.append(f"{t['task_id']} -> {s.agent_id}: {s.detail}")

        res = run.result or {}
        half_open_probes += len(res.get("half_open_probes", []))
        recoveries += len(res.get("recovered_agents", []))
        if sc == "compare-price" and res.get("best_quote"):
            task_successes += 1
            per_sc_ok[sc] += 1
            best = res["best_quote"]
            if not best.get("in_stock", True):
                out_of_stock_selected += 1
            quote_subtotals.append(int(best["total"]))
            landed = int(best.get("landed_total", best["total"] + best.get("shipping_fee", 0)))
            quote_landed.append(landed)
        elif sc == "track-order" and res.get("tracking_info"):
            task_successes += 1
            per_sc_ok[sc] += 1
        elif sc == "book-appointment" and res.get("confirmation_code"):
            task_successes += 1
            per_sc_ok[sc] += 1
        else:
            failures_log.append(f"{t['task_id']} failed: {res.get('error', 'unknown')}")

    return {
        "arm": "AgentBazaar (Trust + Verification + Tri-State Circuit + Landed-Cost Parallel)",
        "tasks_total": len(tasks),
        "tasks_succeeded": task_successes,
        "task_success_rate_pct": round(100.0 * task_successes / max(1, len(tasks)), 1),
        "per_scenario_success": {
            k: f"{per_sc_ok[k]}/{per_sc_total[k]}" for k in per_sc_total if per_sc_total[k]
        },
        "total_invocations": total_invocations,
        "invocations_per_success": round(total_invocations / max(1, task_successes), 2),
        "failed_invocations": failed_invocations,
        "invocation_error_rate_pct": round(100.0 * failed_invocations / max(1, total_invocations), 1),
        "degraded_node_hits": degraded_hits,
        "degraded_hit_rate_pct": round(100.0 * degraded_hits / max(1, total_invocations), 1),
        "unverified_node_hits": unverified_hits,
        "unverified_hit_rate_pct": round(100.0 * unverified_hits / max(1, total_invocations), 1),
        "mean_latency_ms": round(statistics.mean(latencies), 1),
        "p50_latency_ms": round(statistics.median(latencies), 1),
        "p95_latency_ms": round(_percentile(latencies, 95), 1),
        "p99_latency_ms": round(_percentile(latencies, 99), 1),
        "avg_best_quote_cny": round(statistics.mean(quote_subtotals), 1) if quote_subtotals else None,
        "avg_best_landed_cny": round(statistics.mean(quote_landed), 1) if quote_landed else None,
        "out_of_stock_selected": out_of_stock_selected,
        "half_open_probes": half_open_probes,
        "recoveries": recoveries,
        "transient_post_recovery_ok": DegradedAgentHandler.transient_post_recovery_ok,
        "paid_api_cost_usd": 0.0,
        "sample_failures": failures_log[:6],
    }


def _run_arm_once(arm: str, port: int, tasks: List[Dict[str, Any]], cooldown_sec: float) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        _reset_handler_counters()
        reg = AgentRegistry(
            db_path=os.path.join(tmpdir, f"{arm}.db"),
            circuit_cooldown_sec=cooldown_sec,
        )
        meta = populate_controlled_ecosystem(reg, port)
        if arm == "baseline":
            return run_stronger_baseline_arm(reg, tasks, meta)
        return run_agentbazaar_arm(reg, tasks, meta)


def main():
    parser = argparse.ArgumentParser(description="AgentBazaar Controlled Experiment")
    parser.add_argument("--arm", choices=["all", "baseline", "agentbazaar"], default="all")
    parser.add_argument("--out", default="experiment_results.json")
    parser.add_argument("--cooldown", type=float, default=0.8, help="Circuit breaker cooldown (sec) for transient recovery test")
    args = parser.parse_args()

    server = ThreadingHTTPServer(("127.0.0.1", 0), DegradedAgentHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        tasks = build_benchmark_tasks()
        workload_desc = (
            "90 tasks (30 compare-price, 30 track-order, 30 book-appointment) over 11 agents "
            "(6 verified local + 3 unverified degraded + 1 sustained brownout + 1 transient outage/recovery HTTP node)"
        )

        if args.arm == "baseline":
            res = _run_arm_once("baseline", port, tasks, args.cooldown)
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump(res, f, indent=2, ensure_ascii=False)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return

        if args.arm == "agentbazaar":
            res = _run_arm_once("agentbazaar", port, tasks, args.cooldown)
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump(res, f, indent=2, ensure_ascii=False)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return

        baseline_res = _run_arm_once("baseline", port, tasks, args.cooldown)
        ab_res = _run_arm_once("agentbazaar", port, tasks, args.cooldown)

        report = {
            "workload": workload_desc,
            "circuit_cooldown_sec": args.cooldown,
            "baseline": baseline_res,
            "agentbazaar": ab_res,
        }

        print("=== CONTROLLED EXPERIMENT RESULTS ===")
        print(json.dumps(report, indent=2, ensure_ascii=False))

        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
