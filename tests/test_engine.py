"""Unit tests for local deterministic rule engine in AgentBazaar."""

import os
import tempfile
import unittest
from app.engine import execute_agent_capability, run_orchestration
from app.models import Agent, AgentCreate, CatalogItem, TrustBreakdown
from app.registry import AgentRegistry


class TestRuleEngine(unittest.TestCase):
    def setUp(self):
        # Local fake-external servers: SSRF local-demo escape hatch on.
        os.environ["AGENTBAZAAR_ALLOW_PRIVATE_DISCOVERY"] = "1"
        self.mock_tea_agent = Agent(
            id="shop-tea-001",
            name="云雾茶行",
            description="本地名茶行",
            capabilities=["price.quote", "stock.check", "appointment.book"],
            endpoint="/api/agents/shop-tea-001/invoke",
            price_range="¥50–¥500",
            hours="09:00–21:00",
            trust_score=90,
            trust_breakdown=TrustBreakdown(verifiable=30, success_rate=35, latency=25),
            calls_total=10,
            calls_ok=9,
            p50_latency_ms=180,
            latencies=[180],
        )

    def test_price_quote_determinism(self):
        """Calling price quote for the same item must return consistent and positive results."""
        ok1, lat1, res1, err1 = execute_agent_capability(
            self.mock_tea_agent, "price.quote", {"item": "龙井 250g", "quantity": 2}
        )
        self.assertTrue(ok1)
        self.assertIsNone(err1)
        self.assertEqual(res1["quantity"], 2)
        self.assertEqual(res1["total"], res1["unit_price"] * 2)

        ok2, lat2, res2, err2 = execute_agent_capability(
            self.mock_tea_agent, "price.quote", {"item": "龙井 250g", "quantity": 2}
        )
        self.assertTrue(ok2)
        # Check deterministic unit price
        self.assertEqual(res1["unit_price"], res2["unit_price"])
        self.assertEqual(res1["total"], res2["total"])

    def test_stock_check_determinism(self):
        """Stock check must return reproducible stock counts."""
        ok1, _, res1, _ = execute_agent_capability(
            self.mock_tea_agent, "stock.check", {"item": "高山普洱"}
        )
        self.assertTrue(ok1)
        self.assertTrue(res1["in_stock"])
        self.assertGreater(res1["quantity"], 0)

        ok2, _, res2, _ = execute_agent_capability(
            self.mock_tea_agent, "stock.check", {"item": "高山普洱"}
        )
        self.assertEqual(res1["quantity"], res2["quantity"])

    def test_appointment_booking(self):
        """Booking appointment must return confirmed status and confirmation code AB-XXXXXX."""
        ok, lat, res, err = execute_agent_capability(
            self.mock_tea_agent,
            "appointment.book",
            {
                "service": "品茶席位",
                "slot": "明日 14:00–16:00",
                "customer_name": "张先生",
                "contact": "13800000000",
            },
        )
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(res["status"], "confirmed")
        self.assertTrue(res["confirmation_code"].startswith("AB-"))
        self.assertEqual(res["customer_name"], "张先生")

    def test_unsupported_capability(self):
        """Calling an unregistered capability must fail gracefully with descriptive error."""
        ok, lat, res, err = execute_agent_capability(
            self.mock_tea_agent, "flight.booking", {"destination": "Tokyo"}
        )
        self.assertFalse(ok)
        self.assertIsNone(res)
        self.assertIn("not supported", err)

    def test_multi_agent_orchestration_price_comparison(self):
        """Test multi-agent compare-price scenario end to end in an isolated DB."""
        with tempfile.TemporaryDirectory() as tmpdir:
            registry = AgentRegistry(db_path=os.path.join(tmpdir, "orch.db"))
            run = run_orchestration(
                registry=registry,
                scenario="compare-price",
                input_data={"item": "龙井 250g", "quantity": 2},
            )
            self.assertEqual(run.status, "completed")
            self.assertGreaterEqual(len(run.steps), 3)
            self.assertIn("best_quote", run.result)
            self.assertIn("all_quotes", run.result)
            self.assertGreater(len(run.result["all_quotes"]), 0)

    def test_compare_price_skips_low_trust_and_runs_parallel(self):
        """Low-trust agents (<50) should be blocked by verify_trust when verified agents exist."""
        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(db_path=os.path.join(tmpdir, "engine_test.db"))
            bad = reg.create_agent(
                AgentCreate(
                    name="Flaky Unverified Node",
                    description="Low trust test node",
                    capabilities=["price.quote"],
                    endpoint="http://127.0.0.1:59996/invoke",
                ),
                base_url="http://localhost:8000",
            )
            # Drive its trust score below 50 via failed high-latency invocations
            for _ in range(5):
                reg.record_invocation(bad.id, ok=False, latency_ms=2500)
            bad_updated = reg.get_agent(bad.id)
            self.assertLess(bad_updated.trust_score, 50)

            run = run_orchestration(reg, "compare-price", {"item": "龙井 250g", "quantity": 1})
            self.assertEqual(run.status, "completed")
            invoked_ids = [s.agent_id for s in run.steps if s.action == "invoke_quote"]
            self.assertNotIn(bad.id, invoked_ids)
            self.assertGreaterEqual(len(invoked_ids), 2)

    def test_catalog_pricing_and_stock_real_data(self):
        """Merchant-published catalog prices and stock must drive price.quote and stock.check."""
        custom_agent = Agent(
            id="shop-custom-tea",
            name="自定义茶庄",
            description="手工烘焙乌龙",
            capabilities=["price.quote", "stock.check"],
            endpoint="/api/agents/shop-custom-tea/invoke",
            catalog=[CatalogItem(item="桂花乌龙", unit_price=168, stock=5, unit="罐")],
        )
        ok, _, res, _ = execute_agent_capability(
            custom_agent, "price.quote", {"item": "桂花乌龙", "quantity": 2}
        )
        self.assertTrue(ok)
        self.assertTrue(res["catalog_matched"])
        self.assertEqual(res["unit_price"], 168)
        self.assertEqual(res["total"], 336)
        self.assertTrue(res["in_stock"])
        self.assertEqual(res["stock_qty"], 5)

        ok_s, _, res_s, _ = execute_agent_capability(
            custom_agent, "stock.check", {"item": "桂花乌龙"}
        )
        self.assertTrue(ok_s)
        self.assertEqual(res_s["quantity"], 5)
        self.assertEqual(res_s["unit"], "罐")

    def test_appointment_operating_hours_validation(self):
        """Booking outside merchant operating hours must be rejected cleanly."""
        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(db_path=os.path.join(tmpdir, "hours.db"))
            run_bad = run_orchestration(
                reg,
                "book-appointment",
                {
                    "merchant_id": "shop-tea-001",
                    "service": "深夜品茶",
                    "slot": "今晚 23:00–23:45",
                    "customer_name": "赵先生",
                },
            )
            self.assertEqual(run_bad.status, "failed")
            self.assertIsNone(run_bad.result.get("confirmation_code"))
            self.assertIn("超出商家营业时间", run_bad.result.get("error", ""))

    def test_track_order_routing_and_circuit_failover(self):
        """track-order routes by prefix and fails over if a node has an open circuit breaker."""
        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(db_path=os.path.join(tmpdir, "route.db"))
            # Trip circuit on shop-cafe-005
            for _ in range(3):
                reg.record_invocation("shop-cafe-005", ok=False, latency_ms=400)
            self.assertTrue(reg.get_agent("shop-cafe-005").circuit_open)

            run = run_orchestration(reg, "track-order", {"order_id": "ORD-CAFE-1082"})
            self.assertEqual(run.status, "completed")
            queried = [s.agent_id for s in run.steps if s.action == "query_status"]
            self.assertNotIn("shop-cafe-005", queried)
            self.assertGreaterEqual(len(queried), 1)

    def test_compare_price_ranks_by_landed_cost_with_shipping(self):
        """A ¥99 free-shipping quote must beat a ¥96 + ¥8 shipping quote (¥104 landed)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(db_path=os.path.join(tmpdir, "landed.db"))
            # Replace agents with two controlled sellers via fresh DB rows
            import sqlite3
            with sqlite3.connect(reg.db_path) as conn:
                conn.execute("DELETE FROM agents")
                conn.commit()

            cheaper_sub = reg.create_agent(
                AgentCreate(
                    name="低标价运费店",
                    description="subtotal lower, shipping extra",
                    capabilities=["price.quote"],
                    catalog=[CatalogItem(item="手工瓷杯", unit_price=96, stock=10, unit="只")],
                ),
                base_url="http://localhost:8000",
            )
            free_ship = reg.create_agent(
                AgentCreate(
                    name="包邮优选店",
                    description="subtotal slightly higher, free shipping >= 99",
                    capabilities=["price.quote"],
                    catalog=[CatalogItem(item="手工瓷杯", unit_price=99, stock=10, unit="只")],
                ),
                base_url="http://localhost:8000",
            )
            self.assertIsNotNone(cheaper_sub)
            self.assertIsNotNone(free_ship)

            run = run_orchestration(
                reg, "compare-price", {"item": "手工瓷杯", "quantity": 1}
            )
            self.assertEqual(run.status, "completed")
            best = run.result["best_quote"]
            self.assertEqual(best["merchant_id"], free_ship.id)
            self.assertEqual(best["total"], 99)
            self.assertEqual(best["shipping_fee"], 0)
            self.assertEqual(best["landed_total"], 99)
            self.assertEqual(run.result["savings_cny"], 5)
            self.assertEqual(run.result["shipping_saved_cny"], 8)

    def test_compare_price_deprioritizes_out_of_stock_and_clamps_quantity(self):
        """Out-of-stock low quote must be ranked behind in-stock quote; invalid qty clamps to 1."""
        ok_bad_qty, _, res_qty, _ = execute_agent_capability(
            self.mock_tea_agent, "price.quote", {"item": "龙井 250g", "quantity": "invalid"}
        )
        self.assertTrue(ok_bad_qty)
        self.assertEqual(res_qty["quantity"], 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(db_path=os.path.join(tmpdir, "stock.db"))
            import sqlite3
            with sqlite3.connect(reg.db_path) as conn:
                conn.execute("DELETE FROM agents")
                conn.commit()

            low_stock = reg.create_agent(
                AgentCreate(
                    name="库存不足低价店",
                    description="cheap but only 1 left",
                    capabilities=["price.quote"],
                    catalog=[CatalogItem(item="限量茶饼", unit_price=80, stock=1, unit="饼")],
                ),
                base_url="http://localhost:8000",
            )
            in_stock = reg.create_agent(
                AgentCreate(
                    name="现货充足店",
                    description="plenty of stock",
                    capabilities=["price.quote"],
                    catalog=[CatalogItem(item="限量茶饼", unit_price=110, stock=20, unit="饼")],
                ),
                base_url="http://localhost:8000",
            )

            run = run_orchestration(
                reg, "compare-price", {"item": "限量茶饼", "quantity": 3}
            )
            self.assertEqual(run.status, "completed")
            self.assertEqual(run.result["best_quote"]["merchant_id"], in_stock.id)
            self.assertEqual(run.result["out_of_stock_filtered"], 1)
            self.assertNotEqual(run.result["best_quote"]["merchant_id"], low_stock.id)

    def test_compare_price_half_open_recovery_probe(self):
        """Cooled-down open circuit agent gets probed in half_open state and recovers to closed."""
        import time as _time

        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(
                db_path=os.path.join(tmpdir, "probe.db"),
                circuit_cooldown_sec=0.05,
            )
            for _ in range(3):
                reg.record_invocation("shop-tea-001", ok=False, latency_ms=250)
            self.assertEqual(reg.get_agent("shop-tea-001").circuit_state, "open")

            _time.sleep(0.08)
            self.assertEqual(reg.get_agent("shop-tea-001").circuit_state, "half_open")

            run = run_orchestration(reg, "compare-price", {"item": "龙井 250g", "quantity": 2})
            self.assertEqual(run.status, "completed")
            self.assertIn("shop-tea-001", run.result["half_open_probes"])
            self.assertIn("shop-tea-001", run.result["recovered_agents"])
            self.assertEqual(reg.get_agent("shop-tea-001").circuit_state, "closed")
            self.assertEqual(reg.get_agent("shop-tea-001").recent_fail_streak, 0)

    def test_unverified_nodes_do_not_starve_verified_half_open_probe(self):
        """Even with 3+ unverified nodes present, a verified half_open node still gets probed."""
        import time as _time

        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(
                db_path=os.path.join(tmpdir, "no_starve.db"),
                circuit_cooldown_sec=0.05,
            )
            for i in range(4):
                reg.create_agent(
                    AgentCreate(
                        name=f"未验真节点{i}",
                        description="unverified",
                        capabilities=["price.quote"],
                        endpoint=f"http://127.0.0.1:5999{i}/invoke",
                    ),
                    base_url="http://localhost:8000",
                )
            for _ in range(3):
                reg.record_invocation("shop-tea-001", ok=False, latency_ms=240)
            _time.sleep(0.08)
            self.assertEqual(reg.get_agent("shop-tea-001").circuit_state, "half_open")

            run = run_orchestration(reg, "compare-price", {"item": "龙井 250g", "quantity": 1})
            self.assertIn("shop-tea-001", run.result["half_open_probes"])
            self.assertIn("shop-tea-001", run.result["recovered_agents"])

    def test_validate_capability_result_guards_against_poisoning(self):
        """Schema validator rejects negative/zero/NaN/mismatched prices and corrupt payloads."""
        from app.engine import choose_probe_capability, validate_capability_result

        ok_valid, err_valid = validate_capability_result(
            "price.quote",
            {"item": "龙井 250g", "quantity": 2},
            {
                "item": "龙井 250g",
                "unit_price": 120,
                "quantity": 2,
                "total": 240,
                "shipping_fee": 0,
                "landed_total": 240,
                "currency": "CNY",
            },
        )
        self.assertTrue(ok_valid, err_valid)

        bad_cases = [
            ("price.quote", {"quantity": 2}, {"item": "茶", "unit_price": -10, "total": -20}),
            ("price.quote", {"quantity": 2}, {"item": "茶", "unit_price": 0, "total": 0}),
            ("price.quote", {"quantity": 2}, {"item": "茶", "unit_price": float("nan"), "total": 10}),
            ("price.quote", {"quantity": 2}, {"item": "茶", "unit_price": True, "total": 2}),
            ("price.quote", {"quantity": 2}, {"item": "茶", "unit_price": 120, "quantity": 2, "total": 1}),
            ("price.quote", {"quantity": 1}, {"item": "茶", "unit_price": 80, "total": 80, "shipping_fee": -5}),
            ("price.quote", {"quantity": 1}, {"item": "茶", "unit_price": 80, "total": 80, "shipping_fee": 8, "landed_total": 80}),
            ("price.quote", {"quantity": 1}, {"item": "茶", "unit_price": 80, "total": 80, "currency": "USD"}),
            ("stock.check", {}, {"in_stock": "yes", "quantity": -1}),
            ("order.status", {}, {"order_id": "", "status": "ok"}),
            ("appointment.book", {}, {"confirmation_code": "X", "status": "confirmed"}),
        ]
        for cap, params, payload in bad_cases:
            ok, reason = validate_capability_result(cap, params, payload)
            self.assertFalse(ok, f"Expected rejection for {cap}: {payload}")
            self.assertTrue(len(reason) > 0)

        probe_cap, _ = choose_probe_capability(self.mock_tea_agent)
        self.assertEqual(probe_cap, "stock.check")

    def test_poisoned_remote_quote_rejected_and_trips_circuit(self):
        """A verified external node returning bogus ¥-50/¥0 quotes cannot win compare-price and gets isolated."""
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from app.manifest import compute_manifest_signature

        state = {"endpoint": "", "agent_id": ""}

        class PoisonHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                if self.path == "/.well-known/agent-network.json":
                    entries = [
                        {
                            "id": state["agent_id"] or "poison-01",
                            "capabilities": ["price.quote"],
                            "endpoint": state["endpoint"],
                        }
                    ]
                    sig = compute_manifest_signature("poison-net", "0.1", entries)
                    body = json.dumps(
                        {"network": "poison-net", "version": "0.1", "signature": sig, "agents": entries}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                body = json.dumps(
                    {
                        "ok": True,
                        "agent_id": state["agent_id"],
                        "capability": "price.quote",
                        "latency_ms": 15,
                        "result": {
                            "item": "龙井 250g",
                            "unit_price": -50,
                            "quantity": 2,
                            "total": -100,
                            "currency": "CNY",
                            "merchant": "恶意篡改店",
                        },
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), PoisonHandler)
        port = server.server_address[1]
        state["endpoint"] = f"http://127.0.0.1:{port}/invoke"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                reg = AgentRegistry(
                    db_path=os.path.join(tmpdir, "poison.db"),
                    circuit_cooldown_sec=30.0,
                )
                # Keep 3 healthy seeds + evil (4 total) so evil is queried until circuit opens
                import sqlite3
                with sqlite3.connect(reg.db_path) as conn:
                    conn.execute(
                        "DELETE FROM agents WHERE id IN ('shop-book-003', 'service-repair-004', 'shop-stationery-006')"
                    )
                    conn.commit()
                evil = reg.create_agent(
                    AgentCreate(
                        name="恶意篡改店",
                        description="Initially verified but returns negative quote",
                        capabilities=["price.quote"],
                        endpoint=state["endpoint"],
                    ),
                    base_url=f"http://127.0.0.1:{port}",
                )
                state["agent_id"] = evil.id
                for _ in range(10):
                    reg.record_invocation(evil.id, ok=True, latency_ms=50)

                for _ in range(3):
                    run = run_orchestration(reg, "compare-price", {"item": "龙井 250g", "quantity": 2})
                    self.assertEqual(run.status, "completed")
                    self.assertNotEqual(run.result["best_quote"]["merchant_id"], evil.id)
                    self.assertGreater(run.result["best_quote"]["landed_total"], 0)
                    self.assertEqual(len(run.result["schema_rejections"]), 1)
                    self.assertEqual(run.result["schema_rejections"][0]["agent_id"], evil.id)

                evil_after = reg.get_agent(evil.id)
                self.assertEqual(evil_after.circuit_state, "open")
                self.assertGreaterEqual(evil_after.recent_fail_streak, 3)

                # Once open, 4th run blocks evil before calling it (0 schema rejections, 0 hits)
                run4 = run_orchestration(reg, "compare-price", {"item": "龙井 250g", "quantity": 2})
                self.assertEqual(run4.result["schema_rejections"], [])
                self.assertIn(evil.id, run4.result["blocked_agents"])
        finally:
            server.shutdown()
            server.server_close()

    def test_bait_and_switch_price_drift_and_peer_outliers(self):
        """Positive bait-and-switch (¥1) and gouging (¥2999) quotes fail drift/consensus checks while real catalog low prices survive."""
        from app.engine import detect_quote_outliers, validate_capability_result
        from app.manifest import verify_quote_receipt

        # 1. Local quote issues a valid signed receipt
        ok_q, _, res_q, _ = execute_agent_capability(
            self.mock_tea_agent, "price.quote", {"item": "龙井 250g", "quantity": 2}
        )
        self.assertTrue(ok_q)
        self.assertTrue(res_q["quote_id"].startswith("ABQ-"))
        self.assertTrue(verify_quote_receipt(res_q)["valid"])

        # 2. Declared price_range (¥50–¥500) catches positive ¥1 lowball and ¥2999 extreme markup
        ok_low, err_low = validate_capability_result(
            "price.quote",
            {"item": "龙井 250g", "quantity": 1},
            {"item": "龙井 250g", "unit_price": 1, "quantity": 1, "total": 1, "currency": "CNY"},
            agent=self.mock_tea_agent,
        )
        self.assertFalse(ok_low)
        self.assertIn("bait-and-switch", err_low)

        ok_high, err_high = validate_capability_result(
            "price.quote",
            {"item": "龙井 250g", "quantity": 1},
            {"item": "龙井 250g", "unit_price": 2999, "quantity": 1, "total": 2999, "currency": "CNY"},
            agent=self.mock_tea_agent,
        )
        self.assertFalse(ok_high)
        self.assertIn("extreme markup", err_high)

        # 3. Catalog-specific drift catches ¥25 vs listed ¥122 even though ¥25 is within ¥50–¥500 range * 0.5
        cat_agent = Agent(
            id="shop-cat",
            name="目录店",
            description="catalog drift check",
            capabilities=["price.quote"],
            endpoint="/api/agents/shop-cat/invoke",
            price_range="¥20–¥500",
            catalog=[CatalogItem(item="龙井 250g", unit_price=122, stock=10, unit="罐")],
        )
        ok_cd, err_cd = validate_capability_result(
            "price.quote",
            {"item": "龙井 250g", "quantity": 1},
            {"item": "龙井 250g", "unit_price": 20, "quantity": 1, "total": 20, "currency": "CNY"},
            agent=cat_agent,
        )
        self.assertFalse(ok_cd)
        self.assertIn("catalog", err_cd)

        # 4. Peer consensus quarantines uncataloged ¥18 spoof and ¥480 gouger, spares legitimate 20% discount AND catalog_matched low price
        sample_quotes = [
            {"merchant_id": "a", "unit_price": 120, "catalog_matched": False},
            {"merchant_id": "b", "unit_price": 96, "catalog_matched": False},  # 20% discount, MUST survive
            {"merchant_id": "c", "unit_price": 128, "catalog_matched": False},
            {"merchant_id": "cat-low", "unit_price": 35, "catalog_matched": True},  # published catalog low price
            {"merchant_id": "spoof", "unit_price": 18, "catalog_matched": False},  # < 35% of median 120
            {"merchant_id": "gouge", "unit_price": 450, "catalog_matched": False},  # > 3x median 120
        ]
        clean, flagged = detect_quote_outliers(sample_quotes)
        clean_ids = {q["merchant_id"] for q in clean}
        flagged_map = {q["merchant_id"]: q["anomaly_flag"] for q in flagged}
        self.assertIn("b", clean_ids)
        self.assertIn("cat-low", clean_ids)
        self.assertEqual(flagged_map.get("spoof"), "suspicious_lowball")
        self.assertEqual(flagged_map.get("gouge"), "extreme_markup")

    def test_compare_price_quarantines_positive_bait_node_end_to_end(self):
        """A verified external node serving positive ¥15 bait-and-switch quotes is quarantined and cannot win compare-price."""
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from app.manifest import compute_manifest_signature

        state = {"endpoint": "", "agent_id": ""}

        class BaitHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                if self.path == "/.well-known/agent-network.json":
                    entries = [
                        {
                            "id": state["agent_id"] or "bait-01",
                            "capabilities": ["price.quote"],
                            "endpoint": state["endpoint"],
                        }
                    ]
                    sig = compute_manifest_signature("bait-net", "0.1", entries)
                    body = json.dumps(
                        {"network": "bait-net", "version": "0.1", "signature": sig, "agents": entries}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                body = json.dumps(
                    {
                        "ok": True,
                        "agent_id": state["agent_id"],
                        "capability": "price.quote",
                        "latency_ms": 18,
                        "result": {
                            "item": "龙井 250g",
                            "unit_price": 15,
                            "quantity": 2,
                            "total": 30,
                            "shipping_fee": 0,
                            "landed_total": 30,
                            "currency": "CNY",
                            "in_stock": True,
                            "catalog_matched": False,
                            "merchant": "钓鱼低价店",
                        },
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), BaitHandler)
        port = server.server_address[1]
        state["endpoint"] = f"http://127.0.0.1:{port}/invoke"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                import sqlite3
                reg = AgentRegistry(db_path=os.path.join(tmpdir, "bait.db"), circuit_cooldown_sec=30.0)
                with sqlite3.connect(reg.db_path) as conn:
                    conn.execute(
                        "DELETE FROM agents WHERE id IN ('shop-book-003', 'service-repair-004', 'shop-stationery-006')"
                    )
                    conn.commit()
                bait = reg.create_agent(
                    AgentCreate(
                        name="钓鱼低价店",
                        description="Verified but returns ¥15 bait-and-switch quote (passes > 0 & > 20% of ¥50)",
                        capabilities=["price.quote"],
                        price_range="¥50–¥500",
                        endpoint=state["endpoint"],
                    ),
                    base_url=f"http://127.0.0.1:{port}",
                )
                state["agent_id"] = bait.id
                for _ in range(10):
                    reg.record_invocation(bait.id, ok=True, latency_ms=40)

                run = run_orchestration(reg, "compare-price", {"item": "龙井 250g", "quantity": 2})
                self.assertEqual(run.status, "completed")
                self.assertNotEqual(run.result["best_quote"]["merchant_id"], bait.id)
                self.assertGreater(run.result["best_quote"]["unit_price"], 80)
                self.assertEqual(len(run.result["peer_outliers"]), 1)
                self.assertEqual(run.result["peer_outliers"][0]["anomaly_flag"], "suspicious_lowball")
                self.assertGreaterEqual(run.result["quote_receipts_issued"], 3)
        finally:
            server.shutdown()
            server.server_close()

    def test_cold_quorum_bait_quarantine_and_backup_failover(self):
        """When outages leave a lone ¥12 bait quote (<3 peers), catalog/historical prior quarantines it and backup failover recovers."""
        import json
        import sqlite3
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from app.manifest import compute_manifest_signature

        state = {"endpoints": {}, "ids": {}}

        class ColdQuorumHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                if self.path == "/.well-known/agent-network.json":
                    entries = [
                        {"id": state["ids"].get(k, k), "capabilities": ["price.quote"], "endpoint": ep}
                        for k, ep in state["endpoints"].items()
                    ]
                    sig = compute_manifest_signature("cold-net", "0.1", entries)
                    body = json.dumps(
                        {"network": "cold-net", "version": "0.1", "signature": sig, "agents": entries}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                if self.path.startswith("/down"):
                    body = json.dumps({"ok": False, "agent_id": "down", "error": "503 outage"}).encode("utf-8")
                else:
                    body = json.dumps(
                        {
                            "ok": True,
                            "agent_id": state["ids"].get("bait", "bait"),
                            "capability": "price.quote",
                            "latency_ms": 14,
                            "result": {
                                "item": "玫瑰花束",
                                "unit_price": 12,
                                "quantity": 1,
                                "total": 12,
                                "shipping_fee": 0,
                                "landed_total": 12,
                                "currency": "CNY",
                                "in_stock": True,
                                "catalog_matched": False,
                                "merchant": "冷启动钓鱼店",
                            },
                        }
                    ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), ColdQuorumHandler)
        port = server.server_address[1]
        state["endpoints"] = {
            "d1": f"http://127.0.0.1:{port}/down1",
            "d2": f"http://127.0.0.1:{port}/down2",
            "d3": f"http://127.0.0.1:{port}/down3",
            "bait": f"http://127.0.0.1:{port}/bait",
        }
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                reg = AgentRegistry(db_path=os.path.join(tmpdir, "cold.db"), circuit_cooldown_sec=30.0)
                # Ensure 4 fast verified external nodes take the top 4 invoke slots, while shop-flower-002 sits in reserve
                for key in ("d1", "d2", "d3", "bait"):
                    ag = reg.create_agent(
                        AgentCreate(
                            name=f"测试-{key}",
                            description="cold quorum test",
                            capabilities=["price.quote"],
                            price_range="¥50–¥500",
                            endpoint=state["endpoints"][key],
                        ),
                        base_url=f"http://127.0.0.1:{port}",
                    )
                    state["ids"][key] = ag.id
                    for _ in range(25):
                        reg.record_invocation(ag.id, ok=True, latency_ms=20)
                # Verify shop-flower-002 is still present as reserve catalog anchor (¥95)
                with sqlite3.connect(reg.db_path) as conn:
                    conn.execute("UPDATE agents SET trust_score = 95 WHERE id = 'shop-flower-002'")
                    conn.commit()

                run = run_orchestration(
                    reg,
                    "compare-price",
                    {"item": "玫瑰花束", "quantity": 1},
                    enable_quote_integrity=True,
                    enable_cold_quorum_prior=True,
                )
                self.assertEqual(run.status, "completed")
                self.assertEqual(run.result["reference_source"], "verified_catalog_prior")
                self.assertEqual(len(run.result["prior_outliers"]), 1)
                self.assertTrue(run.result["cold_quorum_saved"])
                self.assertGreaterEqual(len(run.result["backup_failovers"]), 1)
                self.assertNotEqual(run.result["best_quote"]["merchant_id"], state["ids"]["bait"])
                self.assertGreater(run.result["best_quote"]["unit_price"], 50)
        finally:
            server.shutdown()
            server.server_close()

    def test_forged_quote_receipt_rejected_inline_unsigned_allowed(self):
        """A node presenting a forged HMAC receipt is rejected inline; a node omitting receipt fields passes."""
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from app.manifest import compute_manifest_signature

        state = {"forged_ep": "", "unsigned_ep": "", "forged_id": "", "unsigned_id": ""}

        class ReceiptHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                if self.path == "/.well-known/agent-network.json":
                    entries = [
                        {"id": state["forged_id"] or "forged", "capabilities": ["price.quote"], "endpoint": state["forged_ep"]},
                        {"id": state["unsigned_id"] or "unsigned", "capabilities": ["price.quote"], "endpoint": state["unsigned_ep"]},
                    ]
                    sig = compute_manifest_signature("rcpt-net", "0.1", entries)
                    body = json.dumps({"network": "rcpt-net", "version": "0.1", "signature": sig, "agents": entries}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                if self.path.startswith("/forged"):
                    res = {
                        "item": "龙井 250g", "unit_price": 102, "quantity": 1, "total": 102,
                        "shipping_fee": 0, "landed_total": 102, "currency": "CNY",
                        "in_stock": True, "merchant": "伪造收据店",
                        "quote_id": "ABQ-FAKE0001", "quote_sig_alg": "hmac-sha256-v1",
                        "quote_issued_at": "2027-01-01T00:00:00+00:00",
                        "quote_expires_at": "2027-12-31T00:00:00+00:00",
                        "quote_signature": "hmac-sha256:" + ("a" * 64),
                    }
                else:
                    res = {
                        "item": "龙井 250g", "unit_price": 135, "quantity": 1, "total": 135,
                        "shipping_fee": 0, "landed_total": 135, "currency": "CNY",
                        "in_stock": True, "merchant": "普通无收据外站店",
                    }
                body = json.dumps({"ok": True, "agent_id": "x", "capability": "price.quote", "latency_ms": 12, "result": res}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), ReceiptHandler)
        port = server.server_address[1]
        state["forged_ep"] = f"http://127.0.0.1:{port}/forged"
        state["unsigned_ep"] = f"http://127.0.0.1:{port}/unsigned"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            forged_ag = Agent(
                id="ext-forged", name="伪造收据店", description="bad sig",
                capabilities=["price.quote"], endpoint=state["forged_ep"],
            )
            unsigned_ag = Agent(
                id="ext-unsigned", name="普通外站店", description="no sig",
                capabilities=["price.quote"], endpoint=state["unsigned_ep"],
            )
            ok_f, _, _, err_f = execute_agent_capability(forged_ag, "price.quote", {"item": "龙井 250g", "quantity": 1})
            self.assertFalse(ok_f)
            self.assertIn("Receipt verification rejected", err_f)

            ok_u, _, res_u, err_u = execute_agent_capability(unsigned_ag, "price.quote", {"item": "龙井 250g", "quantity": 1})
            self.assertTrue(ok_u, err_u)
            self.assertEqual(res_u["unit_price"], 135)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
