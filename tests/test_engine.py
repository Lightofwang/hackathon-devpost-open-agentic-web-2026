"""Unit tests for local deterministic rule engine in AgentBazaar."""

import os
import tempfile
import unittest
from app.engine import execute_agent_capability, run_orchestration
from app.models import Agent, AgentCreate, CatalogItem, TrustBreakdown
from app.registry import AgentRegistry


class TestRuleEngine(unittest.TestCase):
    def setUp(self):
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
        """Test multi-agent compare-price scenario end to end."""
        registry = AgentRegistry()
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


if __name__ == "__main__":
    unittest.main()
