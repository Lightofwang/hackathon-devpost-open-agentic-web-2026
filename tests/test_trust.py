"""Unit tests for Trust Score calculation and verifiable source checks in AgentBazaar."""

import os
import tempfile
import unittest
from app.manifest import compute_manifest_signature, evaluate_source_verifiability
from app.models import AgentCreate
from app.registry import AgentRegistry, calculate_trust_score


class TestTrustScore(unittest.TestCase):
    def test_ideal_agent(self):
        """Test agent with perfect verification, 100% success rate, and ultra-low latency."""
        score, breakdown = calculate_trust_score(
            verifiable=30,
            calls_ok=100,
            calls_total=100,
            p50_latency_ms=120,
        )
        self.assertEqual(breakdown.verifiable, 30)
        self.assertEqual(breakdown.success_rate, 40)
        self.assertEqual(breakdown.latency, 30)
        self.assertEqual(score, 100)

    def test_zero_calls_new_agent(self):
        """Test newly registered agent with zero calls."""
        score, breakdown = calculate_trust_score(
            verifiable=30,
            calls_ok=0,
            calls_total=0,
            p50_latency_ms=150,
        )
        self.assertEqual(breakdown.verifiable, 30)
        self.assertEqual(breakdown.success_rate, 35)  # Base initial success rate
        self.assertEqual(breakdown.latency, 30)
        self.assertEqual(score, 95)

    def test_all_calls_failed(self):
        """Test agent where all calls failed."""
        score, breakdown = calculate_trust_score(
            verifiable=30,
            calls_ok=0,
            calls_total=50,
            p50_latency_ms=200,
        )
        self.assertEqual(breakdown.verifiable, 30)
        self.assertEqual(breakdown.success_rate, 0)
        self.assertEqual(breakdown.latency, 30)
        self.assertEqual(score, 60)

    def test_high_latency_extremes(self):
        """Test agent exceeding latency thresholds."""
        # > 2000ms latency gets 0 points
        score, breakdown = calculate_trust_score(
            verifiable=30,
            calls_ok=100,
            calls_total=100,
            p50_latency_ms=2500,
        )
        self.assertEqual(breakdown.latency, 0)
        self.assertEqual(breakdown.success_rate, 40)
        self.assertEqual(score, 70)

        # Mid-tier latency: 1100ms should get around 15 points
        score_mid, breakdown_mid = calculate_trust_score(
            verifiable=30,
            calls_ok=100,
            calls_total=100,
            p50_latency_ms=1100,
        )
        self.assertTrue(13 <= breakdown_mid.latency <= 17)

    def test_unverifiable_source(self):
        """Test unverified or external agent with zero verification score."""
        score, breakdown = calculate_trust_score(
            verifiable=0,
            calls_ok=50,
            calls_total=100,
            p50_latency_ms=3000,
        )
        self.assertEqual(breakdown.verifiable, 0)
        self.assertEqual(breakdown.success_rate, 20)
        self.assertEqual(breakdown.latency, 0)
        self.assertEqual(score, 20)

    def test_score_boundaries(self):
        """Test clamping to 0-100 regardless of arbitrary input values."""
        score_low, _ = calculate_trust_score(
            verifiable=-50,
            calls_ok=-10,
            calls_total=10,
            p50_latency_ms=9999,
        )
        self.assertEqual(score_low, 0)

        score_high, _ = calculate_trust_score(
            verifiable=100,
            calls_ok=200,
            calls_total=100,
            p50_latency_ms=10,
        )
        self.assertLessEqual(score_high, 100)

    def test_source_verifiability_and_signature(self):
        """Test real domain/manifest verifiability scoring and canonical SHA-256 signature."""
        score_local, reason_local = evaluate_source_verifiability("/api/agents/shop-tea-001/invoke")
        self.assertEqual(score_local, 30)
        self.assertEqual(reason_local, "verified_local_manifest")

        score_bad, _ = evaluate_source_verifiability("not-a-valid-url")
        self.assertEqual(score_bad, 0)

        score_ext, reason_ext = evaluate_source_verifiability("http://127.0.0.1:59998/invoke")
        self.assertLess(score_ext, 15)
        self.assertEqual(reason_ext, "unverified_external_domain")

        agents = [{"id": "a1", "capabilities": ["price.quote"], "endpoint": "/api/agents/a1/invoke"}]
        sig1 = compute_manifest_signature("agentbazaar", "0.1", agents)
        sig2 = compute_manifest_signature("agentbazaar", "0.1", agents)
        self.assertEqual(sig1, sig2)
        self.assertTrue(sig1.startswith("sha256:"))
        tampered = [{"id": "a1", "capabilities": ["price.quote"], "endpoint": "http://evil.invalid/invoke"}]
        self.assertNotEqual(sig1, compute_manifest_signature("agentbazaar", "0.1", tampered))

    def test_registry_external_agent_verifiability_and_history(self):
        """External unverified agent gets lower verifiable score and invocation logs record history."""
        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(db_path=os.path.join(tmpdir, "test.db"))
            ext_agent = reg.create_agent(
                AgentCreate(
                    name="Unverified Shop",
                    description="External unverified endpoint",
                    capabilities=["price.quote"],
                    endpoint="http://127.0.0.1:59997/invoke",
                ),
                base_url="http://localhost:8000",
            )
            self.assertLess(ext_agent.trust_breakdown.verifiable, 15)
            self.assertLess(ext_agent.trust_score, 85)

            before_hist = reg.get_agent_history("shop-tea-001")
            reg.record_invocation("shop-tea-001", ok=False, latency_ms=1500)
            after_hist = reg.get_agent_history("shop-tea-001")
            self.assertEqual(len(after_hist), len(before_hist) + 1)
            self.assertFalse(after_hist[-1]["ok"])
            self.assertEqual(after_hist[-1]["latency_ms"], 1500)

    def test_circuit_breaker_on_consecutive_failures_and_recovery(self):
        """3 consecutive failures on a previously high-trust agent must trip circuit_open and decay trust."""
        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(db_path=os.path.join(tmpdir, "circuit.db"))
            initial = reg.get_agent("shop-tea-001")
            self.assertFalse(initial.circuit_open)
            self.assertGreaterEqual(initial.trust_score, 80)

            for _ in range(3):
                reg.record_invocation("shop-tea-001", ok=False, latency_ms=300)

            tripped = reg.get_agent("shop-tea-001")
            self.assertTrue(tripped.circuit_open)
            self.assertEqual(tripped.recent_fail_streak, 3)
            self.assertLess(tripped.trust_score, initial.trust_score - 25)

            # One successful recovery call clears the circuit breaker
            reg.record_invocation("shop-tea-001", ok=True, latency_ms=140)
            recovered = reg.get_agent("shop-tea-001")
            self.assertFalse(recovered.circuit_open)
            self.assertEqual(recovered.circuit_state, "closed")
            self.assertEqual(recovered.recent_fail_streak, 0)

    def test_circuit_breaker_half_open_cooldown_and_reopen(self):
        """After cooldown elapses, open circuit transitions to half_open; probe failure reopens it."""
        import time as _time

        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(
                db_path=os.path.join(tmpdir, "half_open.db"),
                circuit_cooldown_sec=0.08,
            )
            for _ in range(3):
                reg.record_invocation("shop-tea-001", ok=False, latency_ms=320)

            opened = reg.get_agent("shop-tea-001")
            self.assertEqual(opened.circuit_state, "open")
            self.assertTrue(opened.circuit_open)
            self.assertIsNotNone(opened.last_failure_at)

            _time.sleep(0.12)
            half = reg.get_agent("shop-tea-001")
            self.assertEqual(half.circuit_state, "half_open")
            self.assertFalse(half.circuit_open)

            # Failed canary probe re-opens circuit and refreshes last_failure_at
            reg.record_invocation("shop-tea-001", ok=False, latency_ms=410)
            reopened = reg.get_agent("shop-tea-001")
            self.assertEqual(reopened.circuit_state, "open")
            self.assertTrue(reopened.circuit_open)
            self.assertEqual(reopened.recent_fail_streak, 4)

            _time.sleep(0.12)
            self.assertEqual(reg.get_agent("shop-tea-001").circuit_state, "half_open")
            reg.record_invocation("shop-tea-001", ok=True, latency_ms=130)
            closed = reg.get_agent("shop-tea-001")
            self.assertEqual(closed.circuit_state, "closed")
            self.assertEqual(closed.recent_fail_streak, 0)
            self.assertIsNone(closed.last_failure_at)

    def test_two_failure_soft_demotion_enters_half_open_after_cooldown(self):
        """A 2-failure blip stays closed (penalized) during cooldown, then probes via half_open."""
        import time as _time

        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(
                db_path=os.path.join(tmpdir, "soft_half_open.db"),
                circuit_cooldown_sec=0.08,
            )
            for _ in range(2):
                reg.record_invocation("shop-tea-001", ok=False, latency_ms=260)
            mid = reg.get_agent("shop-tea-001")
            self.assertEqual(mid.circuit_state, "closed")
            self.assertFalse(mid.circuit_open)
            _time.sleep(0.11)
            self.assertEqual(reg.get_agent("shop-tea-001").circuit_state, "half_open")

    def test_update_verification_recomputes_trust(self):
        """Updating verification score persists verify_reason and recomputes trust_score."""
        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(db_path=os.path.join(tmpdir, "verify.db"))
            before = reg.get_agent("shop-tea-001")
            updated = reg.update_verification(
                "shop-tea-001",
                verifiable=8,
                verify_reason="unverified_external_domain",
            )
            self.assertEqual(updated.trust_breakdown.verifiable, 8)
            self.assertEqual(updated.verify_reason, "unverified_external_domain")
            self.assertIsNotNone(updated.verified_at)
            self.assertEqual(updated.trust_score, before.trust_score - (before.trust_breakdown.verifiable - 8))

    def test_circuit_breaker_exponential_backoff_and_cap(self):
        """Repeated failed half_open probes double cooldown up to max cap, then reset on recovery."""
        import time as _time

        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(
                db_path=os.path.join(tmpdir, "backoff.db"),
                circuit_cooldown_sec=0.06,
                circuit_max_cooldown_sec=0.24,
                circuit_backoff_factor=2.0,
            )
            for _ in range(3):
                reg.record_invocation("shop-tea-001", ok=False, latency_ms=260)
            s0 = reg.get_agent("shop-tea-001")
            self.assertEqual(s0.circuit_state, "open")
            self.assertEqual(s0.probe_failures, 0)
            self.assertAlmostEqual(s0.effective_cooldown_sec, 0.06, places=2)
            self.assertIsNotNone(s0.next_probe_at)
            self.assertGreater(s0.cooldown_remaining_sec, 0.0)

            _time.sleep(0.08)
            self.assertEqual(reg.get_agent("shop-tea-001").circuit_state, "half_open")

            # Failed probe #1 -> cooldown doubles to 0.12s
            reg.record_invocation("shop-tea-001", ok=False, latency_ms=300, was_probe=True)
            s1 = reg.get_agent("shop-tea-001")
            self.assertEqual(s1.circuit_state, "open")
            self.assertEqual(s1.probe_failures, 1)
            self.assertAlmostEqual(s1.effective_cooldown_sec, 0.12, places=2)

            # Failed probe #2 -> cooldown doubles to 0.24s (cap)
            reg.record_invocation("shop-tea-001", ok=False, latency_ms=310, was_probe=True)
            s2 = reg.get_agent("shop-tea-001")
            self.assertEqual(s2.probe_failures, 2)
            self.assertAlmostEqual(s2.effective_cooldown_sec, 0.24, places=2)

            # Failed probe #3 -> remains capped at 0.24s
            reg.record_invocation("shop-tea-001", ok=False, latency_ms=320, was_probe=True)
            s3 = reg.get_agent("shop-tea-001")
            self.assertEqual(s3.probe_failures, 3)
            self.assertAlmostEqual(s3.effective_cooldown_sec, 0.24, places=2)

            # Recovery clears streak, probe_failures, and resets cooldown to base
            reg.record_invocation("shop-tea-001", ok=True, latency_ms=120, was_probe=True)
            rec = reg.get_agent("shop-tea-001")
            self.assertEqual(rec.circuit_state, "closed")
            self.assertEqual(rec.probe_failures, 0)
            self.assertEqual(rec.recent_fail_streak, 0)
            self.assertAlmostEqual(rec.effective_cooldown_sec, 0.06, places=2)
            self.assertIsNone(rec.next_probe_at)

    def test_legacy_sqlite_migration_adds_probe_failures(self):
        """Opening a legacy DB missing probe_failures migrates safely with default 0."""
        import sqlite3

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "legacy.db")
            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    """
                    CREATE TABLE agents (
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
                        latencies TEXT NOT NULL
                    )
                    """
                )
                conn.commit()
            reg = AgentRegistry(db_path=db_path)
            agents = reg.list_agents()
            self.assertGreaterEqual(len(agents), 6)
            self.assertEqual(agents[0].probe_failures, 0)

    def test_catalog_digest_detects_silent_price_or_hours_mutation(self):
        """Catalog digest must change when price, stock, or operating hours mutate."""
        from app.manifest import compute_catalog_digest
        from app.models import AgentUpdate, CatalogItem

        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(db_path=os.path.join(tmpdir, "digest.db"))
            tea = reg.get_agent("shop-tea-001")
            d1 = compute_catalog_digest(tea)
            self.assertTrue(d1.startswith("sha256:"))

            updated = reg.update_agent(
                "shop-tea-001",
                AgentUpdate(
                    hours="08:00–22:00",
                    catalog=[CatalogItem(item="龙井 250g", unit_price=135, stock=20, unit="罐")],
                ),
            )
            d2 = compute_catalog_digest(updated)
            self.assertNotEqual(d1, d2)
            # Endpoint and verifiable_score remain unchanged (cannot bypass verification via PATCH)
            self.assertEqual(updated.endpoint, tea.endpoint)
            self.assertEqual(updated.trust_breakdown.verifiable, tea.trust_breakdown.verifiable)

    def test_signed_quote_receipt_verify_tamper_and_expiry(self):
        """Signed quote receipts verify when intact, fail on tampered price/shipping, and flag expiry."""
        from app.manifest import sign_quote_receipt, verify_quote_receipt

        raw = {
            "merchant_id": "shop-tea-001",
            "item": "龙井 250g",
            "unit_price": 122,
            "quantity": 2,
            "total": 244,
            "shipping_fee": 0,
            "landed_total": 244,
            "currency": "CNY",
        }
        signed = sign_quote_receipt(raw, ttl_sec=600)
        self.assertTrue(signed["quote_id"].startswith("ABQ-"))
        self.assertTrue(signed["quote_signature"].startswith("hmac-sha256:"))

        ok_res = verify_quote_receipt(signed)
        self.assertTrue(ok_res["valid"])
        self.assertTrue(ok_res["signature_valid"])
        self.assertFalse(ok_res["expired"])
        self.assertEqual(ok_res["reason"], "verified_valid_receipt")

        tampered = dict(signed, total=1, landed_total=1)
        bad_res = verify_quote_receipt(tampered)
        self.assertFalse(bad_res["valid"])
        self.assertFalse(bad_res["signature_valid"])
        self.assertEqual(bad_res["reason"], "signature_mismatch_tampered")

        expired_quote = sign_quote_receipt(raw, ttl_sec=1)
        expired_quote["quote_expires_at"] = "2020-01-01T00:00:00+00:00"
        # Re-sign? Without re-signing it's mismatch; test missing/invalid sig cleanly too
        self.assertFalse(verify_quote_receipt(expired_quote)["valid"])
        self.assertEqual(
            verify_quote_receipt({"item": "x"})["reason"], "missing_signature_or_quote_id"
        )
        # Test true expiry with matching signature
        import datetime, hashlib, hmac
        from app.manifest import _canonical_quote_payload, _quote_signing_secret

        old_q = dict(signed, quote_expires_at="2020-01-01T00:00:00+00:00")
        old_mac = hmac.new(
            _quote_signing_secret(), _canonical_quote_payload(old_q), hashlib.sha256
        ).hexdigest()
        old_q["quote_signature"] = f"hmac-sha256:{old_mac}"
        exp_res = verify_quote_receipt(old_q)
        self.assertFalse(exp_res["valid"])
        self.assertTrue(exp_res["signature_valid"])
        self.assertTrue(exp_res["expired"])
        self.assertEqual(exp_res["reason"], "quote_expired")

    def test_catalog_digest_history_and_item_price_priors(self):
        """Digest history records field-level diffs only on real mutations; price priors ignore non-positive prices."""
        from app.models import AgentUpdate, CatalogItem

        with tempfile.TemporaryDirectory() as tmpdir:
            reg = AgentRegistry(db_path=os.path.join(tmpdir, "audit.db"))
            base_hist = reg.get_digest_history("shop-tea-001")
            self.assertEqual(len(base_hist), 1)
            self.assertTrue(base_hist[0]["is_baseline"])

            # No-op patch should not duplicate digest snapshot
            reg.update_agent("shop-tea-001", AgentUpdate(hours="09:00–21:00"))
            self.assertEqual(len(reg.get_digest_history("shop-tea-001")), 1)

            # Real price + hours edit creates a new snapshot with diff metadata
            updated = reg.update_agent(
                "shop-tea-001",
                AgentUpdate(
                    hours="08:00–22:00",
                    catalog=[CatalogItem(item="龙井 250g", unit_price=136, stock=25, unit="罐")],
                ),
            )
            self.assertEqual(updated.digest_change_count, 1)
            self.assertIsNotNone(updated.previous_catalog_digest)
            hist = reg.get_digest_history("shop-tea-001")
            self.assertEqual(len(hist), 2)
            self.assertFalse(hist[0]["is_baseline"])
            self.assertTrue(any("hours:" in f for f in hist[0]["changed_fields"]))
            self.assertTrue(any("catalog:" in f for f in hist[0]["changed_fields"]))

            # Historical price prior requires >= 2 clean positive samples
            reg.record_clean_item_price("shop-tea-001", "手冲特选豆", -10)
            reg.record_clean_item_price("shop-tea-001", "手冲特选豆", 80)
            self.assertIsNone(reg.get_item_price_prior("手冲特选豆", min_samples=2))
            reg.record_clean_item_price("shop-cafe-005", "手冲特选豆", 90)
            prior = reg.get_item_price_prior("手冲特选豆", min_samples=2)
            self.assertIsNotNone(prior)
            self.assertEqual(prior["source"], "historical_item_prior")
            self.assertAlmostEqual(prior["median_price"], 85.0, places=1)
            self.assertEqual(prior["sample_count"], 2)

            # Catalog fallback prior excludes suspect merchant so bait cannot anchor itself
            cat_prior = reg.get_catalog_price_prior("玫瑰花束", exclude_agent_ids={"ext-bait"})
            self.assertIsNotNone(cat_prior)
            self.assertEqual(cat_prior["source"], "verified_catalog_prior")
            self.assertAlmostEqual(cat_prior["median_price"], 95.0, places=1)


if __name__ == "__main__":
    unittest.main()
