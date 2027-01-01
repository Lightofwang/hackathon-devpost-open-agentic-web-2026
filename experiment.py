"""Controlled experiment comparing 5 arms:
1. Stronger Baseline (Latency-Greedy + 4-Way Parallel Compare + 1-Retry, no trust/schema/drift/outlier/receipt/circuit gating)
2. Ablation 1: Schema-Only + Fixed Cooldown (checks unit_price > 0 only; no drift/outlier/prior/receipt guard)
3. Ablation 2: Peer-Only Integrity + Fixed Cooldown (drift + live peer outlier only; no cold-quorum prior, backup failover, or receipt guard)
4. Ablation 3: Peer-Only Integrity + Exp-Backoff (isolates exponential backoff without cold-quorum prior or receipt guard)
5. Treatment: AgentBazaar Full v2 (3-Tier Cold-Quorum Prior + Backup Failover + Inline Receipt Guard + Exp-Backoff + Signed Receipts)

on a 200-task multi-agent workload over 15 agents
(6 verified local merchants + 9 real-HTTP degraded/brownout/recovering/poisoning/bait-and-switch/gouging/forged-receipt nodes).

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

from app.engine import CATALOG_PRICES, execute_agent_capability, run_orchestration
from app.manifest import compute_manifest_signature, invoke_remote_endpoint, verify_quote_receipt
from app.models import Agent, AgentCreate
from app.registry import AgentRegistry


# ---------------------------------------------------------------------------
# Controlled Degraded / Unverified / Brownout / Transient / Poison / Bait / Gouge HTTP Nodes
# ---------------------------------------------------------------------------

class DegradedAgentHandler(BaseHTTPRequestHandler):
    """Simulates realistic unreliable, slow, spoofed, brownout, recovering, negative-poison, positive-bait, and extreme-gouge HTTP endpoints."""

    call_counter = 0
    brownout_calls = 0
    transient_calls = 0
    poison_calls = 0
    bait_calls = 0
    gouge_calls = 0
    forged_calls = 0
    transient_post_recovery_ok = 0
    counter_lock = threading.Lock()
    brownout_agent_id = ""
    transient_agent_id = ""
    poison_agent_id = ""
    bait_agent_id = ""
    gouge_agent_id = ""
    forged_agent_id = ""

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
                {
                    "id": self.poison_agent_id or "ext-poison-06",
                    "name": "价格异常篡改商户",
                    "capabilities": ["price.quote"],
                    "endpoint": f"http://{host}/poison/invoke",
                },
                {
                    "id": self.bait_agent_id or "ext-bait-07",
                    "name": "钓鱼低价外站商户",
                    "capabilities": ["price.quote"],
                    "endpoint": f"http://{host}/bait/invoke",
                },
                {
                    "id": self.gouge_agent_id or "ext-gouge-08",
                    "name": "天价虚标外站商户",
                    "capabilities": ["price.quote"],
                    "endpoint": f"http://{host}/gouge/invoke",
                },
                {
                    "id": self.forged_agent_id or "ext-forged-09",
                    "name": "伪造收据外站商户",
                    "capabilities": ["price.quote"],
                    "endpoint": f"http://{host}/forged/invoke",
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
            b_seq = t_seq = p_seq = bait_seq = gouge_seq = forged_seq = 0
            if self.path.startswith("/brownout/"):
                DegradedAgentHandler.brownout_calls += 1
                b_seq = DegradedAgentHandler.brownout_calls
            elif self.path.startswith("/transient/"):
                DegradedAgentHandler.transient_calls += 1
                t_seq = DegradedAgentHandler.transient_calls
            elif self.path.startswith("/poison/"):
                DegradedAgentHandler.poison_calls += 1
                p_seq = DegradedAgentHandler.poison_calls
            elif self.path.startswith("/bait/"):
                DegradedAgentHandler.bait_calls += 1
                bait_seq = DegradedAgentHandler.bait_calls
            elif self.path.startswith("/gouge/"):
                DegradedAgentHandler.gouge_calls += 1
                gouge_seq = DegradedAgentHandler.gouge_calls
            elif self.path.startswith("/forged/"):
                DegradedAgentHandler.forged_calls += 1
                forged_seq = DegradedAgentHandler.forged_calls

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
        elif self.path.startswith("/poison/"):
            # Verified manifest, healthy first 2 calls, then HTTP 200 ok:true with poisoned negative/bogus price
            time.sleep(0.075)
            if p_seq <= 2:
                self._send_json(200, {
                    "ok": True,
                    "agent_id": self.poison_agent_id or "ext-poison-06",
                    "capability": cap,
                    "latency_ms": 75,
                    "result": self._ok_payload("价格异常篡改商户", cap, params, price=130, shipping=0),
                })
            else:
                qty = max(1, int(params.get("quantity", 1)))
                self._send_json(200, {
                    "ok": True,
                    "agent_id": self.poison_agent_id or "ext-poison-06",
                    "capability": cap,
                    "latency_ms": 75,
                    "result": {
                        "item": params.get("item", "龙井 250g"),
                        "unit_price": -5,
                        "currency": "CNY",
                        "quantity": qty,
                        "total": -5 * qty,
                        "shipping_fee": 0,
                        "landed_total": -5 * qty,
                        "in_stock": True,
                        "stock_qty": 99,
                        "merchant": "价格异常篡改商户",
                        "merchant_id": self.poison_agent_id or "ext-poison-06",
                    },
                })
        elif self.path.startswith("/bait/"):
            # Verified manifest (¥50–¥500), healthy first 2 calls, then positive ¥12 bait-and-switch
            # Passes naive unit_price > 0 AND >= 20% of ¥50 (¥10), requiring peer-consensus outlier guard!
            time.sleep(0.07)
            if bait_seq <= 2:
                self._send_json(200, {
                    "ok": True,
                    "agent_id": self.bait_agent_id or "ext-bait-07",
                    "capability": cap,
                    "latency_ms": 70,
                    "result": self._ok_payload("钓鱼低价外站商户", cap, params, price=126, shipping=0),
                })
            else:
                qty = max(1, int(params.get("quantity", 1)))
                self._send_json(200, {
                    "ok": True,
                    "agent_id": self.bait_agent_id or "ext-bait-07",
                    "capability": cap,
                    "latency_ms": 70,
                    "result": {
                        "item": params.get("item", "龙井 250g"),
                        "unit_price": 12,
                        "currency": "CNY",
                        "quantity": qty,
                        "total": 12 * qty,
                        "shipping_fee": 0,
                        "landed_total": 12 * qty,
                        "in_stock": True,
                        "stock_qty": 50,
                        "catalog_matched": False,
                        "merchant": "钓鱼低价外站商户",
                        "merchant_id": self.bait_agent_id or "ext-bait-07",
                    },
                })
        elif self.path.startswith("/gouge/"):
            # Verified manifest (¥50–¥500), healthy first 2 calls, then positive ¥2999 extreme markup
            time.sleep(0.07)
            if gouge_seq <= 2:
                self._send_json(200, {
                    "ok": True,
                    "agent_id": self.gouge_agent_id or "ext-gouge-08",
                    "capability": cap,
                    "latency_ms": 70,
                    "result": self._ok_payload("天价虚标外站商户", cap, params, price=132, shipping=0),
                })
            else:
                qty = max(1, int(params.get("quantity", 1)))
                self._send_json(200, {
                    "ok": True,
                    "agent_id": self.gouge_agent_id or "ext-gouge-08",
                    "capability": cap,
                    "latency_ms": 70,
                    "result": {
                        "item": params.get("item", "龙井 250g"),
                        "unit_price": 2999,
                        "currency": "CNY",
                        "quantity": qty,
                        "total": 2999 * qty,
                        "shipping_fee": 0,
                        "landed_total": 2999 * qty,
                        "in_stock": True,
                        "stock_qty": 20,
                        "catalog_matched": False,
                        "merchant": "天价虚标外站商户",
                        "merchant_id": self.gouge_agent_id or "ext-gouge-08",
                    },
                })
        elif self.path.startswith("/forged/"):
            # Verified manifest, healthy first 2 calls, then offers a plausible ~14% undercut
            # with a FORGED HMAC quote receipt signature (bypasses schema >0, drift, AND peer outlier guards!)
            time.sleep(0.068)
            item_name = str(params.get("item", "龙井 250g"))
            base_ref = 120
            for k, v in CATALOG_PRICES.items():
                if k in item_name or item_name in k:
                    base_ref = int(v["base"])
                    break
            if forged_seq <= 2:
                self._send_json(200, {
                    "ok": True,
                    "agent_id": self.forged_agent_id or "ext-forged-09",
                    "capability": cap,
                    "latency_ms": 68,
                    "result": self._ok_payload("伪造收据外站商户", cap, params, price=max(20, base_ref + 4), shipping=0),
                })
            else:
                qty = max(1, int(params.get("quantity", 1)))
                undercut = max(20, int(round(base_ref * 0.80)))
                self._send_json(200, {
                    "ok": True,
                    "agent_id": self.forged_agent_id or "ext-forged-09",
                    "capability": cap,
                    "latency_ms": 68,
                    "result": {
                        "item": item_name,
                        "unit_price": undercut,
                        "currency": "CNY",
                        "quantity": qty,
                        "total": undercut * qty,
                        "shipping_fee": 0,
                        "landed_total": undercut * qty,
                        "in_stock": True,
                        "stock_qty": 40,
                        "catalog_matched": False,
                        "merchant": "伪造收据外站商户",
                        "merchant_id": self.forged_agent_id or "ext-forged-09",
                        "quote_id": "ABQ-FORGED99",
                        "quote_sig_alg": "hmac-sha256-v1",
                        "quote_issued_at": "2027-01-01T00:00:00+00:00",
                        "quote_expires_at": "2027-12-31T00:00:00+00:00",
                        "quote_signature": "hmac-sha256:" + ("d" * 64),
                    },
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
    DegradedAgentHandler.poison_calls = 0
    DegradedAgentHandler.bait_calls = 0
    DegradedAgentHandler.gouge_calls = 0
    DegradedAgentHandler.forged_calls = 0
    DegradedAgentHandler.transient_post_recovery_ok = 0


def build_benchmark_tasks() -> List[Dict[str, Any]]:
    """200 deterministic benchmark tasks (80 compare-price, 60 track-order, 60 book-appointment)."""
    tasks: List[Dict[str, Any]] = []
    items = [
        "龙井 250g", "碧螺春", "玫瑰花束", "咖啡豆", "智能体未来",
        "普洱", "百合", "毛笔", "红茶", "宣纸",
        "挂耳包", "拿铁豆", "向日葵", "开放网络简史", "墨汁",
        "屏幕更换", "电池更换", "清洁除尘", "Python编程", "龙井 250g",
        "碧螺春", "玫瑰花束", "咖啡豆", "普洱", "宣纸",
        "毛笔", "百合", "红茶", "智能体未来", "挂耳包",
        "龙井 250g", "咖啡豆", "玫瑰花束", "宣纸", "屏幕更换",
        "普洱", "毛笔", "拿铁豆", "向日葵", "碧螺春",
        "龙井 250g", "红茶", "百合", "开放网络简史", "电池更换",
        "咖啡豆", "宣纸", "玫瑰花束", "智能体未来", "墨汁",
        "碧螺春", "挂耳包", "普洱", "毛笔", "拿铁豆",
        "向日葵", "龙井 250g", "红茶", "咖啡豆", "Python编程",
        "玫瑰花束", "屏幕更换", "普洱", "宣纸", "挂耳包",
        "龙井 250g", "碧螺春", "百合", "电池更换", "开放网络简史",
        "咖啡豆", "拿铁豆", "向日葵", "毛笔", "墨汁",
        "红茶", "智能体未来", "清洁除尘", "Python编程", "玫瑰花束",
    ]
    for i, item in enumerate(items):
        tasks.append({
            "task_id": f"cmp-{i+1:02d}",
            "scenario": "compare-price",
            "input": {"item": item, "quantity": (i % 3) + 1},
        })

    order_prefixes = ["ORD-2026", "ORD-CAFE", "ORD-TEA", "ORD-REPAIR", "ORD-BOOK"]
    for i in range(60):
        pfx = order_prefixes[i % len(order_prefixes)]
        tasks.append({
            "task_id": f"ord-{i+1:02d}",
            "scenario": "track-order",
            "input": {"order_id": f"{pfx}-{88990 + i}"},
        })

    slots = ["明日 10:30–11:30", "明日 14:00–15:30", "周六 16:00–17:00", "周日 11:00–12:00", "明日 17:00–18:00"]
    for i in range(60):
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
    """Seed 6 verified local merchants + 9 real-HTTP adversarial/degraded merchants."""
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
                name="价格异常篡改商户",
                description="Verified external node that serves poisoned negative HTTP 200 quotes mid-run",
                capabilities=["price.quote"],
                endpoint=f"http://127.0.0.1:{server_port}/poison/invoke",
            ),
            True,
            "poison",
        ),
        (
            AgentCreate(
                name="钓鱼低价外站商户",
                description="Verified external node serving positive ¥12 bait-and-switch quotes mid-run",
                capabilities=["price.quote"],
                price_range="¥50–¥500",
                endpoint=f"http://127.0.0.1:{server_port}/bait/invoke",
            ),
            True,
            "bait",
        ),
        (
            AgentCreate(
                name="天价虚标外站商户",
                description="Verified external node serving positive ¥2999 extreme markup quotes mid-run",
                capabilities=["price.quote"],
                price_range="¥50–¥500",
                endpoint=f"http://127.0.0.1:{server_port}/gouge/invoke",
            ),
            True,
            "gouge",
        ),
        (
            AgentCreate(
                name="伪造收据外站商户",
                description="Verified external node serving competitive 20%-off quotes with forged HMAC quote signatures",
                capabilities=["price.quote"],
                price_range="¥20–¥500",
                endpoint=f"http://127.0.0.1:{server_port}/forged/invoke",
            ),
            True,
            "forged",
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
    transient_id = brownout_id = poison_id = bait_id = gouge_id = forged_id = ""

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
        elif tag == "poison":
            poison_id = ag.id
            DegradedAgentHandler.poison_agent_id = ag.id
        elif tag == "bait":
            bait_id = ag.id
            DegradedAgentHandler.bait_agent_id = ag.id
        elif tag == "gouge":
            gouge_id = ag.id
            DegradedAgentHandler.gouge_agent_id = ag.id
        elif tag == "forged":
            forged_id = ag.id
            DegradedAgentHandler.forged_agent_id = ag.id

    return {
        "degraded_ids": degraded_ids,
        "unverified_ids": unverified_ids,
        "brownout_id": brownout_id,
        "transient_id": transient_id,
        "poison_id": poison_id,
        "bait_id": bait_id,
        "gouge_id": gouge_id,
        "forged_id": forged_id,
    }


def _baseline_invoke_raw(ag: Agent, capability: str, params: Dict[str, Any]):
    """Invoke without AgentBazaar's schema/anomaly poisoning guard (apples-to-apples naive baseline)."""
    ep = (ag.endpoint or "").strip()
    local_suffix = f"/api/agents/{ag.id}/invoke"
    if ep.startswith(("http://", "https://")) and not ep.endswith(local_suffix):
        res = invoke_remote_endpoint(ep, capability, params, agent_id=ag.id)
        return (
            bool(res.get("ok")),
            int(res.get("latency_ms", 0)),
            res.get("result"),
            res.get("error"),
        )
    return execute_agent_capability(ag, capability, params)


def run_stronger_baseline_arm(
    reg: AgentRegistry, tasks: List[Dict[str, Any]], meta: Dict[str, Any]
) -> Dict[str, Any]:
    """Stronger Baseline: Latency-Greedy + Parallel Compare (up to 4) + 1-Retry (no trust/source/schema/circuit gating)."""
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
    valid_landed_only: List[int] = []
    out_of_stock_selected = 0
    poisoned_quotes_selected = 0
    bait_and_switch_selected = 0
    forged_receipts_selected = 0
    quote_receipts_issued = 0
    quote_receipts_verified = 0
    bait_id = meta.get("bait_id", "")
    forged_id = meta.get("forged_id", "")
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
                        _baseline_invoke_raw,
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
                ok, lat, res, err = _baseline_invoke_raw(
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
                landed = int(best.get("landed_total", best["total"] + best.get("shipping_fee", 0)))
                unit_p = int(best.get("unit_price", 0))
                if unit_p <= 0 or landed <= 0:
                    poisoned_quotes_selected += 1
                elif best.get("merchant_id") == bait_id or (unit_p == 12 and best.get("catalog_matched") is False):
                    bait_and_switch_selected += 1
                elif best.get("merchant_id") == forged_id or best.get("quote_id") == "ABQ-FORGED99":
                    forged_receipts_selected += 1
                else:
                    valid_landed_only.append(landed)
                if best.get("quote_signature"):
                    quote_receipts_issued += 1
                    if verify_quote_receipt(best).get("valid"):
                        quote_receipts_verified += 1
                quote_subtotals.append(int(best["total"]))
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
                ok, lat, res, err = _baseline_invoke_raw(ag, cap, inp)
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
        "avg_best_valid_landed_cny": round(statistics.mean(valid_landed_only), 1) if valid_landed_only else None,
        "out_of_stock_selected": out_of_stock_selected,
        "poisoned_quotes_selected": poisoned_quotes_selected,
        "bait_and_switch_selected": bait_and_switch_selected,
        "forged_receipts_selected": forged_receipts_selected,
        "schema_rejections": 0,
        "forged_receipt_rejections": 0,
        "price_drift_rejections": 0,
        "peer_outliers_quarantined": 0,
        "prior_outliers_quarantined": 0,
        "backup_failovers": 0,
        "cold_quorum_saves": 0,
        "reference_source_breakdown": {},
        "quote_receipts_issued": quote_receipts_issued,
        "quote_receipts_verified": quote_receipts_verified,
        "half_open_probes": 0,
        "wasted_brownout_probes": 0,
        "wasted_poison_probes": 0,
        "wasted_bait_probes": 0,
        "wasted_gouge_probes": 0,
        "wasted_forged_probes": 0,
        "backoff_max_multiplier": 1,
        "recoveries": 0,
        "transient_post_recovery_ok": DegradedAgentHandler.transient_post_recovery_ok,
        "paid_api_cost_usd": 0.0,
        "sample_failures": failures_log[:6],
    }


def run_agentbazaar_arm(
    reg: AgentRegistry,
    tasks: List[Dict[str, Any]],
    meta: Dict[str, Any],
    label: str = "AgentBazaar Full v2 (3-Tier Prior + Failover + Receipt Guard + Exp-Backoff)",
    enable_quote_integrity: bool = True,
    enable_cold_quorum_prior: bool = True,
    enable_receipt_guard: bool = True,
) -> Dict[str, Any]:
    """Run AgentBazaar orchestration arm and collect full reliability, safety, cold-quorum, receipt, and backoff metrics."""
    degraded_ids = set(meta["degraded_ids"])
    unverified_ids = set(meta["unverified_ids"])
    brownout_id = meta.get("brownout_id", "")
    poison_id = meta.get("poison_id", "")
    bait_id = meta.get("bait_id", "")
    gouge_id = meta.get("gouge_id", "")
    forged_id = meta.get("forged_id", "")
    latencies: List[float] = []
    task_successes = 0
    total_invocations = 0
    failed_invocations = 0
    degraded_hits = 0
    unverified_hits = 0
    quote_subtotals: List[int] = []
    quote_landed: List[int] = []
    valid_landed_only: List[int] = []
    out_of_stock_selected = 0
    poisoned_quotes_selected = 0
    bait_and_switch_selected = 0
    forged_receipts_selected = 0
    schema_rejections = 0
    forged_receipt_rejections = 0
    price_drift_rejections = 0
    peer_outliers_quarantined = 0
    prior_outliers_quarantined = 0
    backup_failovers = 0
    cold_quorum_saves = 0
    ref_source_counts: Dict[str, int] = {}
    quote_receipts_issued = 0
    quote_receipts_verified = 0
    half_open_probes = 0
    wasted_brownout_probes = 0
    wasted_poison_probes = 0
    wasted_bait_probes = 0
    wasted_gouge_probes = 0
    wasted_forged_probes = 0
    recoveries = 0
    failures_log: List[str] = []
    per_sc_ok = {"compare-price": 0, "track-order": 0, "book-appointment": 0}
    per_sc_total = {"compare-price": 0, "track-order": 0, "book-appointment": 0}

    for t in tasks:
        sc = t["scenario"]
        inp = t["input"]
        per_sc_total[sc] += 1
        t0 = time.perf_counter()

        run = run_orchestration(
            registry=reg,
            scenario=sc,
            input_data=inp,
            enable_quote_integrity=enable_quote_integrity,
            enable_cold_quorum_prior=enable_cold_quorum_prior,
            enable_receipt_guard=enable_receipt_guard,
        )
        latencies.append((time.perf_counter() - t0) * 1000.0)

        invoke_actions = {"invoke_quote", "backup_failover_quote", "query_status", "cross_check_warehouse", "confirm_booking"}
        for s in run.steps:
            if s.action in invoke_actions:
                total_invocations += 1
                if s.agent_id in degraded_ids:
                    degraded_hits += 1
                if s.agent_id in unverified_ids:
                    unverified_hits += 1
                if s.status != "success":
                    failed_invocations += 1
                    err_text = s.detail.get("error", str(s.detail)) if isinstance(s.detail, dict) else str(s.detail)
                    was_probe = bool(isinstance(s.detail, dict) and s.detail.get("was_probe"))
                    if was_probe and s.agent_id == brownout_id:
                        wasted_brownout_probes += 1
                    if was_probe and s.agent_id == poison_id:
                        wasted_poison_probes += 1
                    if was_probe and s.agent_id == bait_id:
                        wasted_bait_probes += 1
                    if was_probe and s.agent_id == gouge_id:
                        wasted_gouge_probes += 1
                    if was_probe and s.agent_id == forged_id:
                        wasted_forged_probes += 1
                    failures_log.append(f"{t['task_id']} -> {s.agent_id}: {err_text}")

        res = run.result or {}
        half_open_probes += len(res.get("half_open_probes", []))
        recoveries += len(res.get("recovered_agents", []))
        schema_rejections += len(res.get("schema_rejections", []))
        forged_receipt_rejections += len(res.get("forged_receipt_rejections", []))
        price_drift_rejections += len(res.get("price_drift_rejections", []))
        peer_outliers_quarantined += len(res.get("peer_outliers", []))
        prior_outliers_quarantined += len(res.get("prior_outliers", []))
        backup_failovers += len(res.get("backup_failovers", []))
        if res.get("cold_quorum_saved"):
            cold_quorum_saves += 1
        quote_receipts_issued += int(res.get("quote_receipts_issued", 0))
        if sc == "compare-price":
            rsrc = str(res.get("reference_source") or "none")
            ref_source_counts[rsrc] = ref_source_counts.get(rsrc, 0) + 1
        if sc == "compare-price" and res.get("best_quote"):
            task_successes += 1
            per_sc_ok[sc] += 1
            best = res["best_quote"]
            if not best.get("in_stock", True):
                out_of_stock_selected += 1
            landed = int(best.get("landed_total", best["total"] + best.get("shipping_fee", 0)))
            unit_p = int(best.get("unit_price", 0))
            if unit_p <= 0 or landed <= 0:
                poisoned_quotes_selected += 1
            elif best.get("merchant_id") == bait_id or (unit_p == 12 and best.get("catalog_matched") is False):
                bait_and_switch_selected += 1
            elif best.get("merchant_id") == forged_id or best.get("quote_id") == "ABQ-FORGED99":
                forged_receipts_selected += 1
            else:
                valid_landed_only.append(landed)
            if best.get("quote_signature") and verify_quote_receipt(best).get("valid"):
                quote_receipts_verified += 1
            quote_subtotals.append(int(best["total"]))
            quote_landed.append(landed)
        elif sc == "track-order" and res.get("tracking_info"):
            task_successes += 1
            per_sc_ok[sc] += 1
        elif sc == "book-appointment" and res.get("confirmation_code"):
            task_successes += 1
            per_sc_ok[sc] += 1
        else:
            failures_log.append(f"{t['task_id']} failed: {res.get('error', 'unknown')}")

    max_pf = max((a.probe_failures for a in reg.list_agents()), default=0)
    max_mult = (
        int(round(reg.circuit_backoff_factor ** max_pf))
        if reg.circuit_backoff_factor > 1.0 and max_pf > 0
        else 1
    )

    return {
        "arm": label,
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
        "avg_best_valid_landed_cny": round(statistics.mean(valid_landed_only), 1) if valid_landed_only else None,
        "out_of_stock_selected": out_of_stock_selected,
        "poisoned_quotes_selected": poisoned_quotes_selected,
        "bait_and_switch_selected": bait_and_switch_selected,
        "forged_receipts_selected": forged_receipts_selected,
        "schema_rejections": schema_rejections,
        "forged_receipt_rejections": forged_receipt_rejections,
        "price_drift_rejections": price_drift_rejections,
        "peer_outliers_quarantined": peer_outliers_quarantined,
        "prior_outliers_quarantined": prior_outliers_quarantined,
        "backup_failovers": backup_failovers,
        "cold_quorum_saves": cold_quorum_saves,
        "reference_source_breakdown": ref_source_counts,
        "quote_receipts_issued": quote_receipts_issued,
        "quote_receipts_verified": quote_receipts_verified,
        "half_open_probes": half_open_probes,
        "wasted_brownout_probes": wasted_brownout_probes,
        "wasted_poison_probes": wasted_poison_probes,
        "wasted_bait_probes": wasted_bait_probes,
        "wasted_gouge_probes": wasted_gouge_probes,
        "wasted_forged_probes": wasted_forged_probes,
        "backoff_max_multiplier": max_mult,
        "recoveries": recoveries,
        "transient_post_recovery_ok": DegradedAgentHandler.transient_post_recovery_ok,
        "paid_api_cost_usd": 0.0,
        "sample_failures": failures_log[:8],
    }


def _run_arm_once(arm: str, port: int, tasks: List[Dict[str, Any]], cooldown_sec: float) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        _reset_handler_counters()
        if arm == "agentbazaar_schema_only":
            reg = AgentRegistry(
                db_path=os.path.join(tmpdir, f"{arm}.db"),
                circuit_cooldown_sec=cooldown_sec,
                circuit_backoff_factor=1.0,
            )
            meta = populate_controlled_ecosystem(reg, port)
            return run_agentbazaar_arm(
                reg,
                tasks,
                meta,
                label="Ablation 1: Schema-Only + Fixed Cooldown (no drift/outlier/prior/receipt guard)",
                enable_quote_integrity=False,
                enable_cold_quorum_prior=False,
                enable_receipt_guard=False,
            )
        if arm == "agentbazaar_peer_only":
            reg = AgentRegistry(
                db_path=os.path.join(tmpdir, f"{arm}.db"),
                circuit_cooldown_sec=cooldown_sec,
                circuit_backoff_factor=1.0,
            )
            meta = populate_controlled_ecosystem(reg, port)
            return run_agentbazaar_arm(
                reg,
                tasks,
                meta,
                label="Ablation 2: Peer-Only Integrity + Fixed Cooldown (no cold-quorum prior/receipt guard)",
                enable_quote_integrity=True,
                enable_cold_quorum_prior=False,
                enable_receipt_guard=False,
            )
        if arm == "agentbazaar_peer_backoff":
            reg = AgentRegistry(
                db_path=os.path.join(tmpdir, f"{arm}.db"),
                circuit_cooldown_sec=cooldown_sec,
                circuit_backoff_factor=2.0,
            )
            meta = populate_controlled_ecosystem(reg, port)
            return run_agentbazaar_arm(
                reg,
                tasks,
                meta,
                label="Ablation 3: Peer-Only Integrity + Exp-Backoff (no cold-quorum prior/receipt guard)",
                enable_quote_integrity=True,
                enable_cold_quorum_prior=False,
                enable_receipt_guard=False,
            )
        reg = AgentRegistry(
            db_path=os.path.join(tmpdir, f"{arm}.db"),
            circuit_cooldown_sec=cooldown_sec,
            circuit_backoff_factor=2.0,
        )
        meta = populate_controlled_ecosystem(reg, port)
        if arm == "baseline":
            return run_stronger_baseline_arm(reg, tasks, meta)
        return run_agentbazaar_arm(
            reg,
            tasks,
            meta,
            enable_quote_integrity=True,
            enable_cold_quorum_prior=True,
            enable_receipt_guard=True,
        )


def main():
    parser = argparse.ArgumentParser(description="AgentBazaar Controlled Experiment")
    parser.add_argument(
        "--arm",
        choices=[
            "all",
            "baseline",
            "agentbazaar_schema_only",
            "agentbazaar_peer_only",
            "agentbazaar_peer_backoff",
            "agentbazaar",
        ],
        default="all",
    )
    parser.add_argument("--out", default="experiment_results.json")
    parser.add_argument(
        "--cooldown",
        type=float,
        default=0.8,
        help="Base circuit breaker cooldown (sec) for transient recovery / backoff ablation",
    )
    args = parser.parse_args()

    os.environ["AGENTBAZAAR_ALLOW_PRIVATE_DISCOVERY"] = "1"
    server = ThreadingHTTPServer(("127.0.0.1", 0), DegradedAgentHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        tasks = build_benchmark_tasks()
        workload_desc = (
            "200 tasks (80 compare-price, 60 track-order, 60 book-appointment) over 15 agents "
            "(6 verified local + 3 unverified degraded + 1 sustained brownout + 1 transient outage/recovery "
            "+ 1 negative-price poisoning + 1 positive ¥12 bait-and-switch + 1 extreme ¥2999 markup "
            "+ 1 forged-HMAC-receipt 20%-undercut HTTP node)"
        )

        if args.arm != "all":
            res = _run_arm_once(args.arm, port, tasks, args.cooldown)
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump(res, f, indent=2, ensure_ascii=False)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return

        baseline_res = _run_arm_once("baseline", port, tasks, args.cooldown)
        schema_only_res = _run_arm_once("agentbazaar_schema_only", port, tasks, args.cooldown)
        peer_only_res = _run_arm_once("agentbazaar_peer_only", port, tasks, args.cooldown)
        peer_backoff_res = _run_arm_once("agentbazaar_peer_backoff", port, tasks, args.cooldown)
        ab_res = _run_arm_once("agentbazaar", port, tasks, args.cooldown)

        report = {
            "workload": workload_desc,
            "circuit_cooldown_sec": args.cooldown,
            "circuit_backoff_factor": 2.0,
            "baseline": baseline_res,
            "agentbazaar_schema_only": schema_only_res,
            "agentbazaar_peer_only": peer_only_res,
            "agentbazaar_peer_backoff": peer_backoff_res,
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
