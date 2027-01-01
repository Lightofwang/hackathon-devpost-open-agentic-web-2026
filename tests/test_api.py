"""API integration tests for AgentBazaar endpoints using FastAPI TestClient."""

import os
import tempfile
import unittest.mock
import unittest
from fastapi.testclient import TestClient
import app.main as app_main
from app.registry import AgentRegistry


class TestAPIEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._orig_registry = app_main.registry
        cls.registry = AgentRegistry(db_path=os.path.join(cls._tmpdir.name, "api_test.db"))
        app_main.registry = cls.registry
        cls.client = TestClient(app_main.app)
        # Local fake-external test servers run on 127.0.0.1; the SSRF
        # guard's local-demo escape hatch is on for this suite, and the
        # security tests below explicitly clear it.
        os.environ["AGENTBAZAAR_ALLOW_PRIVATE_DISCOVERY"] = "1"

    @classmethod
    def tearDownClass(cls):
        app_main.registry = cls._orig_registry
        os.environ.pop("AGENTBAZAAR_ALLOW_PRIVATE_DISCOVERY", None)
        cls._tmpdir.cleanup()

    def test_health_check(self):
        """GET and HEAD /api/health must return 200 with status ok."""
        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["version"], "0.1.0")
        head_res = self.client.head("/api/health")
        self.assertEqual(head_res.status_code, 200)

    def test_list_agents(self):
        """GET /api/agents returns seed agents and supports filtering."""
        # Unfiltered list
        res = self.client.get("/api/agents")
        self.assertEqual(res.status_code, 200)
        agents = res.json()["agents"]
        self.assertGreaterEqual(len(agents), 6)

        # Filter by capability
        res_cap = self.client.get("/api/agents?capability=appointment.book")
        self.assertEqual(res_cap.status_code, 200)
        filtered_caps = res_cap.json()["agents"]
        for a in filtered_caps:
            self.assertIn("appointment.book", a["capabilities"])

        # Filter by search query
        res_q = self.client.get("/api/agents?q=茶行")
        self.assertEqual(res_q.status_code, 200)
        filtered_q = res_q.json()["agents"]
        self.assertTrue(any("茶行" in a["name"] for a in filtered_q))

    def test_create_and_get_agent(self):
        """POST /api/agents creates new merchant agent and GET /api/agents/{id} returns details."""
        payload = {
            "name": "天工木作工坊",
            "description": "传统榫卯木艺手作，定制茶几与文房木器",
            "capabilities": ["price.quote", "appointment.book"],
            "price_range": "¥100–¥1200",
            "hours": "10:00–19:00",
        }
        res = self.client.post("/api/agents", json=payload)
        self.assertEqual(res.status_code, 201)
        created = res.json()
        self.assertEqual(created["name"], payload["name"])
        self.assertTrue(created["id"].startswith("shop-"))
        self.assertIn("trust_breakdown", created)

        # Retrieve detail
        agent_id = created["id"]
        res_get = self.client.get(f"/api/agents/{agent_id}")
        self.assertEqual(res_get.status_code, 200)
        detail = res_get.json()
        self.assertEqual(detail["id"], agent_id)
        self.assertEqual(detail["name"], payload["name"])
        self.assertIn("verifiable", detail["trust_breakdown"])

    def test_invoke_agent_capability(self):
        """POST /api/agents/{id}/invoke executes capability and updates stats."""
        # 1. Valid invocation
        res = self.client.post(
            "/api/agents/shop-tea-001/invoke",
            json={"capability": "price.quote", "params": {"item": "西湖龙井", "quantity": 2}},
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["capability"], "price.quote")
        self.assertGreater(data["latency_ms"], 0)
        self.assertIn("unit_price", data["result"])

        # 2. Unsupported capability
        res_inv = self.client.post(
            "/api/agents/shop-tea-001/invoke",
            json={"capability": "drone.delivery", "params": {}},
        )
        self.assertEqual(res_inv.status_code, 200)
        data_inv = res_inv.json()
        self.assertFalse(data_inv["ok"])
        self.assertIsNotNone(data_inv["error"])

        # 3. Non-existent agent ID
        res_404 = self.client.post(
            "/api/agents/shop-nonexistent-999/invoke",
            json={"capability": "price.quote", "params": {}},
        )
        self.assertEqual(res_404.status_code, 404)

    def test_agent_network_manifest(self):
        """GET /.well-known/agent-network.json must conform to Open Agentic Web specification."""
        res = self.client.get("/.well-known/agent-network.json")
        self.assertEqual(res.status_code, 200)
        manifest = res.json()
        self.assertEqual(manifest["network"], "agentbazaar")
        self.assertEqual(manifest["version"], "0.1")
        self.assertEqual(manifest["protocol"], "open-agentic-web")
        self.assertIn("agents", manifest)
        self.assertGreaterEqual(len(manifest["agents"]), 6)

        first = manifest["agents"][0]
        self.assertIn("id", first)
        self.assertIn("capabilities", first)
        self.assertIn("endpoint", first)
        self.assertIn("trust_score", first)

    def test_discover_endpoint(self):
        """GET /api/discover parses external Open Agentic Web URLs."""
        # Test self discovery with a mocked request
        # Invalid host should return ok: false without crashing
        res_err = self.client.get("/api/discover?url=http://127.0.0.1:59999")
        self.assertEqual(res_err.status_code, 200)
        self.assertFalse(res_err.json()["ok"])
        self.assertIn("error", res_err.json())

    def test_run_scenarios(self):
        """POST /api/runs must support all three demo multi-agent scenarios."""
        # Scenario 1: compare-price
        res1 = self.client.post(
            "/api/runs",
            json={"scenario": "compare-price", "input": {"item": "龙井 250g", "quantity": 2}},
        )
        self.assertEqual(res1.status_code, 201)
        data1 = res1.json()
        self.assertEqual(data1["status"], "completed")
        self.assertIn("run_id", data1)
        self.assertGreaterEqual(data1["steps_count"], 4)

        # Query run by ID
        run_id = data1["run_id"]
        res_query = self.client.get(f"/api/runs/{run_id}")
        self.assertEqual(res_query.status_code, 200)
        self.assertEqual(res_query.json()["run_id"], run_id)

        # Scenario 2: track-order
        res2 = self.client.post(
            "/api/runs",
            json={"scenario": "track-order", "input": {"order_id": "ORD-2026-88992"}},
        )
        self.assertEqual(res2.status_code, 201)
        data2 = res2.json()
        self.assertEqual(data2["status"], "completed")
        self.assertIn("tracking_info", data2["result"])

        # Scenario 3: book-appointment
        res3 = self.client.post(
            "/api/runs",
            json={
                "scenario": "book-appointment",
                "input": {
                    "merchant_id": "shop-tea-001",
                    "service": "品茶预约",
                    "slot": "明日 15:00",
                    "customer_name": "王先生",
                },
            },
        )
        self.assertEqual(res3.status_code, 201)
        data3 = res3.json()
        self.assertEqual(data3["status"], "completed")
        self.assertTrue(data3["result"]["confirmation_code"].startswith("AB-"))

    def test_reset_endpoint(self):
        """POST /api/reset works when explicitly enabled (local demo)."""
        with unittest.mock.patch.dict(
                os.environ, {"AGENTBAZAAR_ENABLE_RESET": "1"}):
            res = self.client.post("/api/reset")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["ok"])

    def test_reset_disabled_on_public_deployment(self):
        """POST /api/reset is refused by default; token header unlocks."""
        env = {k: v for k, v in os.environ.items()
               if k not in ("AGENTBAZAAR_ENABLE_RESET",
                            "AGENTBAZAAR_RESET_TOKEN")}
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            res = self.client.post("/api/reset")
            self.assertEqual(res.status_code, 403)
        with unittest.mock.patch.dict(
                os.environ, {"AGENTBAZAAR_RESET_TOKEN": "s3cret-test"}):
            bad = self.client.post(
                "/api/reset", headers={"X-Reset-Token": "wrong"})
            self.assertEqual(bad.status_code, 403)
            good = self.client.post(
                "/api/reset", headers={"X-Reset-Token": "s3cret-test"})
            self.assertEqual(good.status_code, 200)
            self.assertTrue(good.json()["ok"])

    def test_discover_blocks_private_addresses(self):
        """SSRF guard: private/loopback/link-local discovery is refused."""
        env = {k: v for k, v in os.environ.items()
               if k != "AGENTBAZAAR_ALLOW_PRIVATE_DISCOVERY"}
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            self._assert_discover_blocked()

    def _assert_discover_blocked(self):
        for target in ("http://127.0.0.1:59999", "http://10.0.0.5",
                       "http://192.168.1.1", "http://169.254.169.254",
                       "http://[::1]", "http://localhost:8000",
                       "file:///etc/passwd"):
            res = self.client.get(f"/api/discover?url={target}")
            self.assertEqual(res.status_code, 200, target)
            self.assertFalse(res.json()["ok"], target)
            self.assertIn("Blocked", res.json()["error"], target)

    def test_validate_public_url_dns(self):
        """Public hostnames pass; DNS rebinding to private IPs is blocked."""
        from app.manifest import validate_public_url
        env = {k: v for k, v in os.environ.items()
               if k != "AGENTBAZAAR_ALLOW_PRIVATE_DISCOVERY"}
        with unittest.mock.patch.dict(os.environ, env, clear=True):
            self._validate_public_url_dns(validate_public_url)

    def _validate_public_url_dns(self, validate_public_url):

        def fake_dns(ip):
            return lambda *a, **k: [
                (2, 1, 6, "", (ip, a[1] if len(a) > 1 else 443))]

        with unittest.mock.patch(
                "app.manifest.socket.getaddrinfo",
                fake_dns("93.184.216.34")):
            self.assertIsNone(
                validate_public_url("https://example.com/site"))
        with unittest.mock.patch(
                "app.manifest.socket.getaddrinfo",
                fake_dns("10.1.2.3")):
            err = validate_public_url("https://rebind.example.com/")
            self.assertIsNotNone(err)
            self.assertIn("Blocked", err)

    def test_manifest_signature_and_sorting(self):
        """Manifest includes verifiable signature and /api/agents supports sorting."""
        res = self.client.get("/.well-known/agent-network.json")
        self.assertEqual(res.status_code, 200)
        manifest = res.json()
        self.assertIn("signature", manifest)
        self.assertTrue(manifest["signature"].startswith("sha256:"))

        res_lat = self.client.get("/api/agents?sort=latency")
        self.assertEqual(res_lat.status_code, 200)
        lats = [a["p50_latency_ms"] for a in res_lat.json()["agents"]]
        self.assertEqual(lats, sorted(lats))

        res_asc = self.client.get("/api/agents?sort=trust_asc")
        self.assertEqual(res_asc.status_code, 200)
        scores = [a["trust_score"] for a in res_asc.json()["agents"]]
        self.assertEqual(scores, sorted(scores))

    def test_trust_history_endpoints(self):
        """GET /api/trust-history and /api/agents/{id} return invocation history curves."""
        res_all = self.client.get("/api/trust-history")
        self.assertEqual(res_all.status_code, 200)
        histories = res_all.json()["histories"]
        self.assertIn("shop-tea-001", histories)
        self.assertGreaterEqual(len(histories["shop-tea-001"]), 2)

        res_detail = self.client.get("/api/agents/shop-tea-001")
        self.assertEqual(res_detail.status_code, 200)
        self.assertIn("history", res_detail.json())
        self.assertGreaterEqual(len(res_detail.json()["history"]), 2)

    def test_demo_partner_cross_site_discovery_and_invoke(self):
        """One-click demo partner generates a callable Site B manifest and cross-invoke works."""
        res_gen = self.client.post("/api/demo-partner")
        self.assertEqual(res_gen.status_code, 201)
        partner = res_gen.json()
        self.assertTrue(partner["ok"])
        token = partner["token"]

        # Partner manifest endpoint
        res_mf = self.client.get(f"/partner/{token}/.well-known/agent-network.json")
        self.assertEqual(res_mf.status_code, 200)
        mf = res_mf.json()
        self.assertEqual(mf["network"], f"partner-{token}")
        self.assertGreaterEqual(len(mf["agents"]), 2)

        # Discover partner via /api/discover
        res_disc = self.client.get(f"/api/discover?url={partner['partner_url']}")
        self.assertEqual(res_disc.status_code, 200)
        disc = res_disc.json()
        self.assertTrue(disc["ok"])
        self.assertTrue(disc["signature_valid"])
        first_agent = disc["agents"][0]

        # Cross-site invoke via /api/cross-invoke
        res_ci = self.client.post(
            "/api/cross-invoke",
            json={
                "endpoint": first_agent["endpoint"],
                "agent_id": first_agent["id"],
                "capability": "price.quote",
                "params": {"item": "龙井 250g", "quantity": 2},
                "source_site": disc["source_site"],
            },
        )
        self.assertEqual(res_ci.status_code, 200)
        ci = res_ci.json()
        self.assertTrue(ci["ok"])
        self.assertEqual(ci["source_site"], disc["source_site"])
        self.assertIn("total", ci["result"])

    def test_create_agent_with_catalog_and_quote(self):
        """POST /api/agents with catalog persists catalog and serves real listed price."""
        payload = {
            "name": "山野小茶馆",
            "description": "高山茶直供",
            "capabilities": ["price.quote", "stock.check"],
            "catalog": [{"item": "高山金萱", "unit_price": 155, "stock": 9, "unit": "罐"}],
        }
        res = self.client.post("/api/agents", json=payload)
        self.assertEqual(res.status_code, 201)
        created = res.json()
        self.assertEqual(len(created["catalog"]), 1)
        self.assertEqual(created["catalog"][0]["unit_price"], 155)

        res_inv = self.client.post(
            f"/api/agents/{created['id']}/invoke",
            json={"capability": "price.quote", "params": {"item": "高山金萱", "quantity": 2}},
        )
        self.assertEqual(res_inv.status_code, 200)
        inv = res_inv.json()
        self.assertTrue(inv["ok"])
        self.assertEqual(inv["result"]["unit_price"], 155)
        self.assertEqual(inv["result"]["total"], 310)
        self.assertEqual(inv["result"]["stock_qty"], 9)

    def test_verify_agent_endpoint_live_manifest_and_tamper(self):
        """POST /api/agents/{id}/verify re-checks live manifests and detects tampering."""
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from app.manifest import compute_manifest_signature

        state = {"tamper": False, "endpoint": ""}

        class ManifestHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                if self.path == "/.well-known/agent-network.json":
                    entries = [
                        {
                            "id": "ext-verify-01",
                            "capabilities": ["price.quote"],
                            "endpoint": state["endpoint"],
                        }
                    ]
                    sig = compute_manifest_signature("verify-net", "0.1", entries)
                    if state["tamper"]:
                        sig = "sha256:" + ("0" * 64)
                    body = json.dumps(
                        {"network": "verify-net", "version": "0.1", "signature": sig, "agents": entries}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), ManifestHandler)
        port = server.server_address[1]
        state["endpoint"] = f"http://127.0.0.1:{port}/invoke"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            res_create = self.client.post(
                "/api/agents",
                json={
                    "name": "外站可验真测试店",
                    "description": "Manifest verify test",
                    "capabilities": ["price.quote"],
                    "endpoint": state["endpoint"],
                },
            )
            self.assertEqual(res_create.status_code, 201)
            created = res_create.json()
            self.assertEqual(created["verify_reason"], "verified_external_manifest")
            self.assertEqual(created["trust_breakdown"]["verifiable"], 26)
            self.assertEqual(created["circuit_state"], "closed")

            # Tamper signature and re-verify
            state["tamper"] = True
            res_ver = self.client.post(f"/api/agents/{created['id']}/verify")
            self.assertEqual(res_ver.status_code, 200)
            vdata = res_ver.json()
            self.assertEqual(vdata["verifiable_before"], 26)
            self.assertEqual(vdata["verifiable_after"], 18)
            self.assertEqual(vdata["verify_reason"], "external_signature_unverified")
            self.assertLess(vdata["trust_score_after"], vdata["trust_score_before"])

            # Local agent re-verify and 404 check
            res_local = self.client.post("/api/agents/shop-tea-001/verify")
            self.assertEqual(res_local.status_code, 200)
            self.assertEqual(res_local.json()["verifiable_after"], 30)
            self.assertEqual(res_local.json()["verify_reason"], "verified_local_manifest")
            self.assertEqual(self.client.post("/api/agents/nope-999/verify").status_code, 404)
        finally:
            server.shutdown()
            server.server_close()

    def test_frontend_ui_completeness_and_zero_cdn(self):
        """Root HTML must include all required UI elements and zero external CDN links."""
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        html = res.text
        required_ids = [
            "market-sort-select",
            "play-manifest-url",
            "play-nl-input",
            "takeover-panel",
            "svg-trust-chart",
            "svg-latency-chart",
            "btn-gen-partner",
            "btn-cross-compare",
            "modal-risk-warning",
            "reg-catalog",
            "modal-agent-catalog",
            "toast-container",
            "btn-reverify-agent",
            "btn-probe-agent",
            "modal-circuit-badge",
            "initial-agents-data",
            "stat-verified-count",
            "stat-open-circuits",
            "recent-runs-card",
            "quote-verifier-card",
            "merchant-embed-card",
            "edit-storefront-panel",
            "btn-edit-storefront",
            "btn-verify-quote-receipt",
            "price-priors-card",
            "modal-digest-history-panel",
            "btn-toggle-digest-history",
        ]
        for elem_id in required_ids:
            self.assertIn(elem_id, html)
        self.assertNotIn("cdn.", html.lower())
        self.assertNotIn("unpkg.com", html.lower())
        self.assertNotIn("jsdelivr.net", html.lower())
        # Verify SSR rendered real agent cards immediately (no loading flash)
        self.assertIn("shop-tea-001", html)
        self.assertNotIn("正在加载智能体清单", html)
        # Verify zero emoji icons in UI markup & script
        import re
        pat = re.compile(r'[\U0001F000-\U0001FAFF\U00002600-\U000027BF\u23F0-\u23FF\u2B50-\u2B55\u25B6\u23F8\u23ED\u2705\u274C\u26A0\uFE0F\u2713\u2714\u2716\u2794]')
        self.assertEqual(pat.findall(html), [])
        with open("static/app.js", encoding="utf-8") as f:
            js_text = f.read()
        self.assertEqual(pat.findall(js_text), [])

    def test_probe_agent_endpoint_recovery_and_backoff(self):
        """POST /api/agents/{id}/probe recovers healthy open node and backs off failing external node."""
        # Trip circuit on shop-tea-001 in isolated test DB
        for _ in range(3):
            self.registry.record_invocation("shop-tea-001", ok=False, latency_ms=260)
        self.assertEqual(self.registry.get_agent("shop-tea-001").circuit_state, "open")

        res_rec = self.client.post("/api/agents/shop-tea-001/probe")
        self.assertEqual(res_rec.status_code, 200)
        pdata = res_rec.json()
        self.assertTrue(pdata["ok"])
        self.assertTrue(pdata["recovered"])
        self.assertEqual(pdata["probe_capability"], "stock.check")
        self.assertEqual(pdata["circuit_state_before"], "open")
        self.assertEqual(pdata["circuit_state_after"], "closed")
        self.assertEqual(pdata["probe_failures"], 0)

        # Unreachable node probe increments probe_failures and doubles cooldown
        res_bad = self.client.post(
            "/api/agents",
            json={
                "name": "不可达探针节点",
                "description": "probe backoff test",
                "capabilities": ["price.quote"],
                "endpoint": "http://127.0.0.1:59991/invoke",
            },
        )
        bad_id = res_bad.json()["id"]
        for _ in range(3):
            self.registry.record_invocation(bad_id, ok=False, latency_ms=200)
        before_cd = self.registry.get_agent(bad_id).effective_cooldown_sec
        res_p2 = self.client.post(f"/api/agents/{bad_id}/probe")
        self.assertEqual(res_p2.status_code, 200)
        p2 = res_p2.json()
        self.assertFalse(p2["ok"])
        self.assertEqual(p2["probe_failures"], 1)
        self.assertAlmostEqual(p2["cooldown_after_sec"], before_cd * 2, places=2)
        self.assertEqual(self.client.post("/api/agents/nope-999/probe").status_code, 404)

    def test_cross_invoke_rejects_poisoned_schema(self):
        """POST /api/cross-invoke blocks poisoned negative-price response from remote node."""
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class BadPriceHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                body = json.dumps(
                    {
                        "ok": True,
                        "agent_id": "ext-bad-price",
                        "capability": "price.quote",
                        "latency_ms": 12,
                        "result": {"item": "龙井", "unit_price": -1, "quantity": 1, "total": -1},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), BadPriceHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            res = self.client.post(
                "/api/cross-invoke",
                json={
                    "endpoint": f"http://127.0.0.1:{port}/invoke",
                    "agent_id": "ext-bad-price",
                    "capability": "price.quote",
                    "params": {"item": "龙井", "quantity": 1},
                },
            )
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertFalse(data["ok"])
            self.assertTrue(data.get("schema_rejected"))
            self.assertIn("Schema validation rejected", data["error"])
        finally:
            server.shutdown()
            server.server_close()

    def test_patch_agent_and_catalog_digest_in_manifest(self):
        """PATCH /api/agents/{id} updates catalog/hours, changes manifest catalog_digest, and keeps endpoint intact."""
        before = self.client.get("/api/agents/shop-tea-001").json()
        old_digest = before["catalog_digest"]
        old_endpoint = before["endpoint"]

        res_patch = self.client.patch(
            "/api/agents/shop-tea-001",
            json={
                "hours": "08:30–21:30",
                "catalog": [
                    {"item": "龙井 250g", "unit_price": 126, "stock": 30, "unit": "罐"},
                    {"item": "白毫银针", "unit_price": 168, "stock": 12, "unit": "罐"},
                ],
            },
        )
        self.assertEqual(res_patch.status_code, 200)
        after = res_patch.json()
        self.assertEqual(after["hours"], "08:30–21:30")
        self.assertEqual(after["endpoint"], old_endpoint)
        self.assertNotEqual(after["catalog_digest"], old_digest)

        mf = self.client.get("/.well-known/agent-network.json").json()
        tea_entry = next(a for a in mf["agents"] if a["id"] == "shop-tea-001")
        self.assertEqual(tea_entry["verification"]["catalog_digest"], after["catalog_digest"])
        self.assertEqual(self.client.patch("/api/agents/no-such-agent", json={"hours": "10:00–18:00"}).status_code, 404)

    def test_quote_verify_and_runs_ledger_endpoints(self):
        """POST /api/quotes/verify checks signed receipts and GET /api/runs lists persisted audit summaries."""
        res_run = self.client.post(
            "/api/runs",
            json={"scenario": "compare-price", "input": {"item": "龙井 250g", "quantity": 2}},
        )
        self.assertEqual(res_run.status_code, 201)
        run_data = res_run.json()
        best = run_data["result"]["best_quote"]
        self.assertIn("quote_signature", best)

        v_ok = self.client.post("/api/quotes/verify", json={"quote": best}).json()
        self.assertTrue(v_ok["valid"])
        self.assertEqual(v_ok["reason"], "verified_valid_receipt")

        tampered = dict(best, unit_price=1, total=2, landed_total=2)
        v_bad = self.client.post("/api/quotes/verify", json={"quote": tampered}).json()
        self.assertFalse(v_bad["valid"])
        self.assertEqual(v_bad["reason"], "signature_mismatch_tampered")

        res_list = self.client.get("/api/runs?limit=5&scenario=compare-price")
        self.assertEqual(res_list.status_code, 200)
        runs = res_list.json()["runs"]
        self.assertGreaterEqual(len(runs), 1)
        self.assertEqual(runs[0]["run_id"], run_data["run_id"])
        self.assertEqual(runs[0]["quote_receipt_id"], best["quote_id"])

    def test_price_priors_and_digest_history_endpoints(self):
        """GET /api/price-priors and GET /api/agents/{id}/digest-history expose audit & cold-quorum data."""
        res_priors = self.client.get("/api/price-priors?limit=15")
        self.assertEqual(res_priors.status_code, 200)
        priors = res_priors.json()["priors"]
        self.assertGreaterEqual(len(priors), 1)
        self.assertIn("median_price", priors[0])
        self.assertIn("safe_low", priors[0])
        self.assertIn("source", priors[0])

        # Mutate shop-flower-002 and check digest history diff endpoint
        patch_res = self.client.patch(
            "/api/agents/shop-flower-002",
            json={
                "hours": "08:00–21:00",
                "catalog": [{"item": "玫瑰花束", "unit_price": 98, "stock": 20, "unit": "束"}],
            },
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertGreaterEqual(patch_res.json()["digest_change_count"], 1)

        dh = self.client.get("/api/agents/shop-flower-002/digest-history")
        self.assertEqual(dh.status_code, 200)
        dh_data = dh.json()
        self.assertEqual(dh_data["agent_id"], "shop-flower-002")
        self.assertGreaterEqual(len(dh_data["history"]), 2)
        self.assertFalse(dh_data["history"][0]["is_baseline"])
        self.assertTrue(dh_data["history"][0]["changed_fields"])
        self.assertEqual(self.client.get("/api/agents/no-such-agent/digest-history").status_code, 404)

    def test_cross_invoke_rejects_forged_quote_receipt(self):
        """POST /api/cross-invoke blocks a remote price.quote presenting a forged HMAC signature."""
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class ForgedReceiptHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                body = json.dumps(
                    {
                        "ok": True,
                        "agent_id": "ext-forged",
                        "capability": "price.quote",
                        "latency_ms": 10,
                        "result": {
                            "item": "龙井 250g",
                            "unit_price": 105,
                            "quantity": 1,
                            "total": 105,
                            "shipping_fee": 0,
                            "landed_total": 105,
                            "currency": "CNY",
                            "quote_id": "ABQ-BAD00001",
                            "quote_sig_alg": "hmac-sha256-v1",
                            "quote_issued_at": "2027-01-01T00:00:00+00:00",
                            "quote_expires_at": "2027-12-31T00:00:00+00:00",
                            "quote_signature": "hmac-sha256:" + ("f" * 64),
                        },
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), ForgedReceiptHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            res = self.client.post(
                "/api/cross-invoke",
                json={
                    "endpoint": f"http://127.0.0.1:{port}/invoke",
                    "agent_id": "ext-forged",
                    "capability": "price.quote",
                    "params": {"item": "龙井 250g", "quantity": 1},
                },
            )
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertFalse(data["ok"])
            self.assertTrue(data.get("receipt_rejected"))
            self.assertIn("Receipt verification rejected", data["error"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
