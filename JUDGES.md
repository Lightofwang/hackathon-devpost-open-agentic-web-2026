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
1. **Publish, Catalog & Digest Audit Trail (`发布智能体门面` / `编辑目录与营业时间` / `变更轨迹`)**: Click **“+ 发布智能体门面”**, optionally enter signature items (`商品名:单价:库存`), and publish to `/.well-known/agent-network.json`; open any card to click catalog chips, inspect its `catalog_digest` hash, update prices/stock/hours via **“编辑目录与营业时间”** (`PATCH /api/agents/{id}`) without resetting endpoint verification, and click **“变更轨迹”** (`GET /api/agents/{id}/digest-history`) to audit field-level diffs.
2. **Marketplace, Re-Verification & Canary Recovery (`智能体集市`)**: Filter by capability or sort by trust/latency in the left sidebar; click any card to inspect its 3-signal trust breakdown, `circuit_state` (`closed` / `half_open` / `open` with exponential backoff multiplier & countdown), click **“重新验真”** (`POST /api/agents/{id}/verify`), or click **“主动探测”** (`POST /api/agents/{id}/probe`) to run a safe read-only canary probe and restore a recovered merchant immediately.
3. **Low-Trust Risk Gate**: Register an agent with an unverified external endpoint (e.g. `http://127.0.0.1:59999/invoke`) or sort trust ascending; invoking a low-trust, unverified, or circuit-broken node triggers the risk confirmation modal.
4. **In-Browser Runtime & Audit Ledger (`协同演示台`)**: Keep `/.well-known/agent-network.json` (or paste a Partner Site B URL), run `compare-price` (landed total + shipping + bait-and-switch outlier quarantine + signed `ABQ-...` quote receipts) / `track-order` / `book-appointment`, test **Pause / Step / Takeover**, and scroll to **最近协作证据账本** (`GET /api/runs`) to replay historical runs with blocked/rejected/outlier counters.
5. **Trust Board, Price Consensus Priors & Receipt Verifier (`信任榜单` / `跨站互联` / `系统设置`)**: Inspect the pure-SVG trust curve (with the dashed `80` safety threshold), `catalog_digest` chips (plus clickable `变更 N 次` badges), and the **价格共识基准与防钓鱼参考带** (`GET /api/price-priors`) showing cold-quorum `35%–3.0×` guardrails; test **报价收据防篡改核验** (`POST /api/quotes/verify`) with one-click “填充最新报价” vs “模拟篡改金额”; copy the `<link rel="agent-network">` storefront embed tag in **系统设置**.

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
Expected: **59 tests OK** (`test_api.py`, `test_engine.py`, `test_trust.py`), running in isolated temporary SQLite databases (never mutating `data/agentbazaar.db`), including 3-tier cold-quorum bait quarantine + bounded backup failover, inline forged-receipt rejection (allowing unsigned external nodes), `catalog_digest_history` diffs, `GET /api/price-priors`, HMAC quote receipt verification/tamper/expiry, `PATCH /api/agents/{id}`, `GET /api/runs`, exponential backoff, canary probes, zero-emoji inline SVG, and SSR hydration checks.

### Verify the Controlled Experiment
```bash
python3 experiment.py
```
This spins up an isolated temporary SQLite database and a real local `ThreadingHTTPServer` simulating 9 degraded/unverified/brownout/transient-recovery/negative-poison/positive-bait-and-switch/extreme-markup/forged-HMAC-receipt external merchant endpoints alongside the 6 verified seed merchants, then runs the exact same 200 benchmark tasks across **Stronger Parallel Baseline**, **Ablation 1: Schema-Only (`unit_price > 0`)**, **Ablation 2: Peer-Only Integrity + Fixed Cooldown**, **Ablation 3: Peer-Only Integrity + Exp-Backoff**, and **AgentBazaar Full v2 (3-Tier Cold-Quorum Prior + Backup Failover + Inline Receipt Guard + Exp-Backoff)**, writing measured results to `experiment_results.json`.
