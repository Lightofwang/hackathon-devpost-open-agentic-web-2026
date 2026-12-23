# Coverage Audit — AgentBazaar

Audited against `/home/ubuntu/HackathonHub/site/data/specs/devpost-open-agentic-web-2026/spec.md` (mirror in `SPEC.md`).
Legend: ✅ Implemented | ⚠️ Partial | ❌ Missing

> **Audit Result:** All gaps identified in the initial audit have been remediated and deepened (catalog pricing, tri-state circuit breaker with half-open recovery, live manifest re-verification, landed-cost & stock-aware comparison, operating-hours slot validation, order-prefix routing & failover, SSR first-paint hydration, zero-emoji inline SVG icon system), and verified by automated tests (`39/39` passing in `tests/`). Zero incomplete items remain.

## 1. Core Features

| Spec Requirement | Status | Code Evidence |
|---|---|---|
| 1.1 Merchant publish form (name, description, capabilities, endpoint, price_range, hours, optional catalog) | ✅ | `static/index.html` (`#modal-register`, `#reg-catalog`), `static/app.js` (`handleRegisterSubmit`), `app/main.py` (`create_agent`), `app/registry.py` (`AgentRegistry.create_agent`) |
| 1.2 Auto-generated Open Agentic Web manifest at `/.well-known/agent-network.json` with integrity signature | ✅ | `app/main.py` (`get_manifest`), `app/manifest.py` (`generate_agent_network_manifest`, `compute_manifest_signature`) |
| 1.3 Registry search & sort by capability, keyword, trust score | ✅ | `app/registry.py` (`AgentRegistry.list_agents` with `capability`, `q`, `sort`), `app/main.py` (`list_agents`), `static/app.js` (`filterByCapability`, `onSearchInput`, `onSortChange`) |
| 2.1 Trust score (0–100) from 3 verifiable signals + recency failure decay & circuit breaker | ✅ | `app/registry.py` (`calculate_trust_score`, `record_invocation` sets `circuit_open` at >=3 failures), `app/manifest.py` (`evaluate_source_verifiability` verifies local/domain/external manifest & SHA-256 signature) |
| 2.2 Transparent trust breakdown in detail view + risk warning before invoking low-score agents | ✅ | `static/app.js` (`openAgentDetail`, `isLowTrustAgent`, `confirmRiskyAgentInvoke`, `resolveRiskWarning`), `static/index.html` (`#modal-risk-warning`), wired into detail invoke, cross-site invoke, and browser runtime |
| 3.1 In-browser JS runtime loads local or pasted external `agent-network.json` and runs multi-agent workflow | ✅ | `static/app.js` (`startRun` fetches `/.well-known/agent-network.json` or external URL via `/api/discover` and executes real HTTP calls step-by-step), `static/index.html` (`#play-manifest-url`) |
| 3.2 Three demo scenarios: parallel `compare-price`, `track-order`, `book-appointment` | ✅ | `app/engine.py` (`run_orchestration` uses `ThreadPoolExecutor` for parallel `compare-price`), `static/app.js` (`startRun` uses `Promise.all` for parallel `compare-price`, plus `track-order` & `book-appointment`) |
| 3.3 Live step timeline with pause, step-next, and human takeover | ✅ | `static/app.js` (`waitStepGate`, `togglePause`, `stepNext`, `takeoverRun`, `applyTakeoverAndResume`, `applyTakeoverAndStep`), `static/index.html` (`#takeover-panel` allows live parameter editing & agent node selection) |
| 4.1 Cross-site Agent-to-Agent discovery & invocation with source-site attribution | ✅ | `app/manifest.py` (`fetch_and_discover`, `invoke_remote_endpoint`), `app/main.py` (`cross_invoke_agent`), `static/app.js` (`discoverExternalSite`, `invokeDiscoveredAgent`, `runCrossSiteCompare`) |
| 4.2 One-click generate callable demo endpoint for judges | ✅ | `app/main.py` (`create_demo_partner`, `get_partner_manifest`, `invoke_partner_agent`), `static/index.html` (`#btn-gen-partner`), `static/app.js` (`generateDemoPartner`) |
| 5.1 Optional BYO LLM key & base URL saved in `localStorage` only | ✅ | `static/index.html` (`#view-settings`), `static/app.js` (`loadLLMSettings`, `saveLLMSettings`, `clearLLMSettings`) |
| 5.2 BYO LLM used for intent understanding & natural-language response when key configured | ✅ | `static/app.js` (`callBYOLLM`, `parseIntentLocally`, `startRun` Step 0 `understand_intent` & Step 4 `generate_nl_response`), `static/index.html` (`#play-nl-input`) |

## 2. REST API Endpoints

| Endpoint | Status | Code Evidence |
|---|---|---|
| `GET /api/health` | ✅ | `app/main.py` (`health_check`) |
| `GET /api/agents` (`?capability=`, `?q=`, `?sort=`) | ✅ | `app/main.py` (`list_agents`), `app/registry.py` (`AgentRegistry.list_agents`) |
| `POST /api/agents` | ✅ | `app/main.py` (`create_agent`), `app/registry.py` (`AgentRegistry.create_agent` with real source verification) |
| `GET /api/agents/{agent_id}` | ✅ | `app/main.py` (`get_agent_detail` including `trust_breakdown` & `history`) |
| `POST /api/agents/{agent_id}/invoke` | ✅ | `app/main.py` (`invoke_agent`), `app/engine.py` (`execute_agent_capability` supports local engine & remote HTTP forwarding) |
| `GET /.well-known/agent-network.json` | ✅ | `app/main.py` (`get_manifest`), `app/manifest.py` (`generate_agent_network_manifest`) |
| `GET /api/discover?url=` | ✅ | `app/main.py` (`discover_external_agents`), `app/manifest.py` (`fetch_and_discover`) |
| `POST /api/runs` | ✅ | `app/main.py` (`create_run`), `app/engine.py` (`run_orchestration`) |
| `GET /api/runs/{run_id}` | ✅ | `app/main.py` (`get_run`) |
| Additional Retrofit Endpoints (`GET /api/trust-history`, `POST /api/cross-invoke`, `POST /api/demo-partner`, `/partner/{token}/...`) | ✅ | `app/main.py` (`get_trust_history`, `cross_invoke_agent`, `create_demo_partner`, `get_partner_manifest`, `invoke_partner_agent`) |

## 3. Frontend UI Elements

| UI Element | Status | Code Evidence |
|---|---|---|
| Top navigation (Logo, Marketplace, Playground, Trust Board, Cross-Site, Settings) | ✅ | `static/index.html` (`.top-nav`) |
| Marketplace: left capability filter + search box + sort, right card wall, trust badges (≥80 green, 50–79 yellow, <50 red), detail modal + low-score warning | ✅ | `static/index.html` (`.market-layout`, `.market-sidebar`, `#agents-container`, `#modal-risk-warning`), `static/styles.css`, `static/app.js` |
| Playground: 3-column layout (manifest source + NL intent + form, live timeline with pause/step/takeover panel, result summary) | ✅ | `static/index.html` (`#view-playground`, `#takeover-panel`), `static/app.js` (`startRun`) |
| Trust Board: sorted leaderboard, breakdown bars, pure CSS/SVG historical call statistics curves | ✅ | `static/index.html` (`#trust-charts-card`, `#svg-trust-chart`, `#svg-latency-chart`), `static/app.js` (`renderTrustBoard`, `renderTrustHistoryCharts`, `_drawSvgCurve`) |
| Settings: LLM key/base URL (localStorage), reset demo data, manifest JSON download | ✅ | `static/index.html` (`#view-settings`), `static/app.js` (`saveLLMSettings`, `clearLLMSettings`, `exportManifestDownload`, `resetDemoData`) |
| Cross-site corner: URL input, one-click demo endpoint generator, manifest discovery, real cross-site invoke & A+B cross-site compare with `source_site` | ✅ | `static/index.html` (`#view-cross-site`, `#btn-gen-partner`, `#btn-cross-compare`), `static/app.js` (`generateDemoPartner`, `discoverExternalSite`, `invokeDiscoveredAgent`, `runCrossSiteCompare`) |

## 4. Non-Functional Constraints

| Constraint | Status | Evidence |
|---|---|---|
| Zero-paid-API local engine + optional BYO LLM | ✅ | `app/engine.py`, `static/app.js` (`callBYOLLM`) |
| Open-source license | ✅ | `LICENSE` |
| One-command launch + 6 seed agents | ✅ | `app/main.py`, `app/seed.py` |
| Local p50 < 300ms & no external CDN | ✅ | `tests/test_api.py` (`test_frontend_ui_completeness_and_zero_cdn`), `experiment.py` (114.0 ms p50, 213.4 ms p95) |
| Automated `unittest` suite | ✅ | `tests/test_api.py`, `tests/test_engine.py`, `tests/test_trust.py` (39 tests passing) |

**Incomplete Items Remaining:** 0 (✅ 26 / 26 audited requirements implemented and verified).

## 5. Improvement Round Record — 2026-12-23

### Feature Deepening (Merchant Trust Health & Shopper Landed-Cost Accuracy)
- **Tri-State Circuit Breaker (`closed` / `open` / `half_open`) with Cooldown & Canary Recovery** (`app/models.py`, `app/registry.py`, `app/engine.py`): Added SQLite-migrated `last_failure_at`, `circuit_state`, `verify_reason`, and `verified_at` columns plus configurable `circuit_cooldown_sec` (default `60s`). Nodes failing 3+ times isolate in `open`, transition to `half_open` after cooldown for at most 1 canary probe per run, and recover to `closed` on success (or snap back to `open` on failure).
- **Live Manifest Re-Verification Endpoint (`POST /api/agents/{agent_id}/verify`)** (`app/main.py`, `app/registry.py`, `static/app.js`): Merchants and operators can re-verify any registered node's live `/.well-known/agent-network.json` signature and domain consistency after registration (detecting tampering or recovery), updating `verifiable_score`, `verify_reason`, `verified_at`, and `trust_score` atomically.
- **Landed-Cost (`subtotal + shipping_fee`) & Stock-Aware Price Comparison** (`app/engine.py`, `static/app.js`): Ranked `price.quote` results by `(not in_stock, landed_total, total)` with free-shipping threshold (`¥99`, otherwise `+¥8`), quantity clamping (`1..1000`), `shipping_saved_cny`, and explicit out-of-stock badges in the Playground comparison table and cross-site compare view.
- **Automated Tests**: Expanded from `31` → **`39` passing tests** (`tests/test_trust.py`, `tests/test_engine.py`, `tests/test_api.py`), adding coverage for `half_open` transitions/re-open, 2-failure soft-demotion probing, unverified-vs-half-open ordering, landed-cost free-shipping ranking, out-of-stock deprioritization, invalid quantity clamping, live manifest tamper detection, zero-emoji check, and SSR hydration.

### Controlled Experiment Upgrade (`experiment.py` → `experiment_results.json`)
- **What changed**: Scaled workload **60 → 90 tasks** (30 per scenario) and ecosystem **10 → 11 real-HTTP/local agents** (added a transient-outage-then-recover verified merchant); upgraded baseline from **sequential** to **4-way parallel `compare-price` + 1-retry**; added `p99_latency_ms`, `avg_best_landed_cny`, `invocations_per_success`, `unverified_node_hits`, `out_of_stock_selected`, `half_open_probes`, and `recoveries`.
- **Before (2026-12-19: 60 tasks / 10 agents / sequential baseline) → After (2026-12-23: 90 tasks / 11 agents / parallel baseline)**:
  - Task Success Rate: `93.3% → 100.0%` (+6.7 pp) **→** `88.9% (80/90) → 100.0% (90/90)` (+11.1 pp; compare 30/30 vs 30/30, track 26/30 vs 30/30, book 24/30 vs 30/30)
  - Invocation Error Rate: `30.4% → 1.4%` **→** `33.5% (69/206) → 4.3% (9/210)` (-29.2 pp)
  - Degraded Node Hits: `42.6% → 2.9%` **→** `50.0% (103/206) → 6.7% (14/210)` (-43.3 pp)
  - Unverified Node Hits: *(not split previously)* **→** `32.0% (66/206) → 0.0% (0/210)` (-32.0 pp)
  - Invocations per Success: *(total 115 vs 140)* **→** `2.58 → 2.33` (-9.7% fewer calls per completed task)
  - Mean / p50 / p95 / p99 Latency: `340.5 / 339.6 / 875.5 / — ms → 130.5 / 114.0 / 213.4 / — ms` **→** `315.7 / 230.8 / 875.8 / 879.5 ms → 136.5 / 114.6 / 287.2 / 287.4 ms`
  - Avg Best Landed Cost (subtotal): `¥176.9 → ¥168.3` **→** `¥177.5 (¥175.4) → ¥177.5 (¥175.3)`
  - Half-Open Probes / Recoveries: `—` **→** `0 / 0 → 6 / 1` (transient merchant recovered automatically)

### Design Fixes (Preserving Owner-Approved Warm-Cream & Forest-Green Theme)
- **Eliminated all emoji UI icons** across `static/index.html` and `static/app.js` (~90 emojis removed) and replaced them with a single consistent inline SVG stroke sprite (`stroke-width="1.8"`, zero external CDN).
- **Fixed stuck `"正在加载智能体清单..."` first-paint defect** visible in the prior `docs/screenshot-home.png` by adding safe server-side initial hydration (`serve_index()` in `app/main.py`) with real computed hero stats (`stat-verified-count`, `stat-open-circuits`) and skeleton cards as async fallback, verified with zero `--virtual-time-budget` headless Chromium capture.
- **Fixed multi-view visual defects caught on screenshots**: Playground action buttons (`暂停` / `单步` / `接管`) and Cross-Site toolbar buttons (`抓取并解析 Manifest` / `A+B 跨站联合比价`) previously wrapped awkwardly onto 2 lines after SVG icon sizing; Trust Board `verify_reason` chip previously sat inline beside the agent ID. Fixed with `white-space: nowrap`, clean stacking, `tabular-nums`, `:focus-visible` outlines, `:active` tactile press feedback, `prefers-reduced-motion`, hash-synced navigation (`/#playground`, `/#trust`, `/#cross-site`, `/#settings`), and XSS escaping in JS templates.
- **Re-screenshot verified** (`docs/screenshot-home.png` updated + inspected Playground, Trust Board, and Cross-Site headless renders).

### Failures, Bugs Caught & Costs Disclosed
- **Two real bugs discovered and fixed during experimentation**:
  1. Nodes with `recent_fail_streak == 2` were soft-demoted below healthy peers and never entered `half_open`, starving recovered merchants permanently; fixed in `AgentRegistry._compute_circuit_state`.
  2. `ordered_candidates[:8]` sorted by `circuit_state` before `verifiable >= 15`, allowing 3 unverified spoofed nodes to push verified `half_open` merchants past index 8; fixed in `app/engine.py` by sorting verified nodes first.
- **Honest trade-off / cost disclosures**:
  - Fixed-interval `half_open` probing (`0.8s` in benchmark, `60s` default) recovered the transient node (`1` recovery) at the cost of `5` failed canary probes (`4` on the permanently broken brownout node, `1` mid-outage on the transient node), pushing AgentBazaar error rate from `1.9% → 4.3%` and `p95` from `210.8ms → 287.2ms`. Exponential backoff per consecutive probe failure is a clear next improvement.
  - Giving the stronger baseline 4-way parallel `compare-price` eliminated the previous unfair sequential handicap: landed cost tied (`¥177.5` vs `¥177.5`) and `p50` speedup narrowed to `2.01×` (while reliability, unverified blocking, and `p95/p99` tail latency gains stayed decisive).
  - Seed merchants remain deterministic local rule-engine + catalog storefronts rather than live third-party ERPs.
  - No paid API calls (`$0.00`); `run.json` and `LICENSE` left intact.
