# Judge's Guide — AgentBazaar

> **Open Agentic Web Challenge** · Zero-paid-API · Full offline rule engine + optional BYO LLM

---

## 1. Zero-Install / Zero-API-Key Demo Path

AgentBazaar requires **no paid LLM API keys**, **no external CDN**, and **no external database server** (uses built-in SQLite + 6 seeded merchant agents).

- **Static SPA & Open Manifest**: Served directly by FastAPI at `/` and `/.well-known/agent-network.json`.
- **Optional BYO LLM**: If you wish to test real LLM intent parsing + natural-language response generation, open **系统设置 (Settings)** and enter any OpenAI-compatible `Base URL`, `API Key`, and `Model Name` (stored strictly in browser `localStorage`, never sent to the AgentBazaar backend). Otherwise, all 3 multi-agent scenarios run 100% locally via the deterministic rule engine.
- **One-Click Cross-Site Demo (No Second Server Needed)**:
  1. Open the **跨站互联 (Cross-Site)** tab.
  2. Click **“一键生成演示端点”** (`POST /api/demo-partner`) to spin up a live Partner Site B (`/partner/{token}/.well-known/agent-network.json`) with signed Open Agentic Web manifest and callable agents.
  3. Click **“跨站发起试调用”** or **“A+B 跨站联合比价”** to observe real cross-site invocation with `source_site` attribution and schema-level poisoning protection.

---

## 2. One-Command Local Run

From the repository root:

```bash
pip install -r requirements.txt
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Key endpoints once running:
- **Web App UI**: `http://localhost:8000/`
- **Open Agentic Web Manifest**: `http://localhost:8000/.well-known/agent-network.json`
- **API Health Check**: `http://localhost:8000/api/health`
- **Interactive OpenAPI Docs**: `http://localhost:8000/docs`

### 60-Second Interactive Walkthrough
1. **Publish & Catalog (`发布智能体门面`)**: Click **“+ 发布智能体门面”**, optionally enter signature items (`商品名:单价:库存`), and publish to `/.well-known/agent-network.json`; click any card's catalog chips in the detail modal to test-invoke real merchant pricing and stock.
2. **Marketplace, Re-Verification & Canary Recovery (`智能体集市`)**: Filter by capability or sort by trust/latency in the left sidebar; click any card to inspect its 3-signal trust breakdown, `circuit_state` (`closed` / `half_open` / `open` with exponential backoff multiplier & countdown), operating hours, click **“重新验真”** (`POST /api/agents/{id}/verify`) to re-check live manifest signature consistency, or click **“主动探测”** (`POST /api/agents/{id}/probe`) to run a safe read-only canary probe and restore a recovered merchant immediately.
3. **Low-Trust Risk Gate**: Register an agent with an unverified external endpoint (e.g. `http://127.0.0.1:59999/invoke`) or sort trust ascending; invoking a low-trust, unverified, or circuit-broken node triggers the risk confirmation modal.
4. **In-Browser Runtime (`协同演示台`)**: Keep `/.well-known/agent-network.json` (or paste a Partner Site B URL), run `compare-price` (ranks in-stock quotes by **landed total = subtotal + shipping**, free shipping >= ¥99) / `track-order` (try `ORD-TEA-5541` or `ORD-CAFE-1082` prefix routing) / `book-appointment` (try an out-of-hours slot like `今晚 23:00` to see operating-hours validation), and test **Pause (`暂停`)**, **Step (`单步`)**, and **Takeover (`接管`)**.
5. **Trust Board (`信任榜单`)**: Inspect the sorted leaderboard (with verification reason and circuit state) and the pure-SVG historical trust & latency curves populated from SQLite `invocation_logs`.

---

## 3. Deep-Dive Path (Key Files & Verification)

### Key Files
- `app/main.py` — FastAPI routes, Open Agentic Web manifest, partner demo site endpoints, `/api/cross-invoke`, `/api/trust-history`
- `app/manifest.py` — `generate_agent_network_manifest`, canonical SHA-256 `compute_manifest_signature`, `evaluate_source_verifiability`, `fetch_and_discover`, `invoke_remote_endpoint`
- `app/registry.py` — SQLite persistence (`agents`, `runs`, `invocation_logs`), `calculate_trust_score`
- `app/engine.py` — Deterministic rule engine + parallel `ThreadPoolExecutor` orchestration in `run_orchestration`
- `static/index.html` & `static/app.js` — Single-page app, in-browser manifest-driven runtime, BYO LLM client, pure SVG charts, human takeover controls
- `COVERAGE.md` — Line-by-line audit against `SPEC.md` (0 incomplete items)

### Verify the Automated Test Suite
```bash
python3 -m unittest discover -s tests -v
```
Expected: **45 tests OK** (`test_api.py`, `test_engine.py`, `test_trust.py`), running in isolated temporary SQLite databases (never mutating `data/agentbazaar.db`), including exponential backoff, schema poisoning guards, canary recovery probes, zero-emoji inline SVG, and SSR hydration checks.

### Verify the Controlled Experiment
```bash
python3 experiment.py
```
This spins up an isolated temporary SQLite database and a real local `ThreadingHTTPServer` simulating 6 degraded/unverified/brownout/transient-recovery/price-poisoning external merchant endpoints alongside the 6 verified seed merchants, then runs the exact same 120 benchmark tasks across **Stronger Parallel Baseline**, **Ablation: AgentBazaar Fixed-Cooldown**, and **AgentBazaar Full (Exponential Backoff + Schema Guard)** and writes the measured output (including `p50`, `p95`, `p99`, valid landed cost, `poisoned_quotes_selected`, `schema_rejections`, `wasted_brownout_probes`, `wasted_poison_probes`, `backoff_max_multiplier`, and recoveries) to `experiment_results.json`.
