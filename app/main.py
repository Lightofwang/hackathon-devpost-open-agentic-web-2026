"""Main FastAPI application for AgentBazaar."""

import html
import json
import os
import re
import secrets
from typing import Any, Dict, Optional
import urllib.parse
from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.engine import (
    choose_probe_capability,
    execute_agent_capability,
    run_orchestration,
    validate_capability_result,
)
from app.manifest import (
    compute_catalog_digest,
    evaluate_source_verifiability,
    fetch_and_discover,
    generate_agent_network_manifest,
    invoke_remote_endpoint,
    verify_quote_receipt,
)
from app.models import (
    Agent,
    AgentCreate,
    AgentUpdate,
    CrossInvokeRequest,
    InvokeRequest,
    QuoteVerifyRequest,
    RunCreate,
    TrustBreakdown,
)
from app.registry import AgentRegistry

app = FastAPI(
    title="AgentBazaar API",
    description="Open Agentic Web marketplace and trust registry for autonomous agents",
    version="0.1.0",
)

# Enable CORS for open agentic web interactions
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

registry = AgentRegistry()

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")

# In-memory registry of generated callable Partner Site B demo instances
DEMO_PARTNERS: Dict[str, Dict[str, Agent]] = {}


def _build_partner_agents(token: str) -> Dict[str, Agent]:
    """Deterministically build Partner Site B agents for a given demo token."""
    return {
        f"partner-tea-{token[:4]}": Agent(
            id=f"partner-tea-{token[:4]}",
            name="江南茗茶·跨站节点 (Site B)",
            description="合作站点 B 茶叶直供智能体：支持跨站实时报价、库存查询与源站溯源",
            capabilities=["price.quote", "stock.check"],
            endpoint=f"/partner/{token}/agents/partner-tea-{token[:4]}/invoke",
            price_range="¥45–¥420",
            hours="08:30–21:30",
            trust_score=91,
            trust_breakdown=TrustBreakdown(verifiable=28, success_rate=36, latency=27),
            calls_total=74,
            calls_ok=71,
            p50_latency_ms=165,
            latencies=[155, 165, 175],
        ),
        f"partner-flower-{token[:4]}": Agent(
            id=f"partner-flower-{token[:4]}",
            name="花间集·跨站节点 (Site B)",
            description="合作站点 B 花艺与礼品直配智能体：提供实时报价与到店预约",
            capabilities=["price.quote", "appointment.book"],
            endpoint=f"/partner/{token}/agents/partner-flower-{token[:4]}/invoke",
            price_range="¥40–¥280",
            hours="09:00–20:30",
            trust_score=86,
            trust_breakdown=TrustBreakdown(verifiable=28, success_rate=34, latency=24),
            calls_total=48,
            calls_ok=44,
            p50_latency_ms=220,
            latencies=[210, 220, 235],
        ),
    }


def _get_partner_agents(token: str) -> Dict[str, Agent]:
    if token not in DEMO_PARTNERS:
        if token.startswith("demo-"):
            DEMO_PARTNERS[token] = _build_partner_agents(token)
        else:
            raise HTTPException(status_code=404, detail=f"Demo partner '{token}' not found")
    return DEMO_PARTNERS[token]


@app.get("/api/health")
@app.head("/api/health", include_in_schema=False)
def health_check():
    return {"status": "ok", "version": "0.1.0"}


@app.get("/.well-known/agent-network.json")
def get_manifest(request: Request):
    base_url = str(request.base_url).rstrip("/")
    agents = registry.list_agents()
    manifest_data = generate_agent_network_manifest(agents, base_url=base_url)
    return JSONResponse(
        content=manifest_data,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )


def _serialize_agent(agent: Agent, history: Optional[list] = None) -> Dict[str, Any]:
    """Serialize an Agent model cleanly for REST responses."""
    data = {
        "id": agent.id,
        "name": agent.name,
        "description": agent.description,
        "capabilities": agent.capabilities,
        "endpoint": agent.endpoint,
        "price_range": agent.price_range,
        "hours": agent.hours,
        "catalog": [c.model_dump() for c in (agent.catalog or [])],
        "trust_score": agent.trust_score,
        "trust_breakdown": agent.trust_breakdown.model_dump(),
        "calls_total": agent.calls_total,
        "calls_ok": agent.calls_ok,
        "p50_latency_ms": agent.p50_latency_ms,
        "recent_fail_streak": agent.recent_fail_streak,
        "circuit_open": agent.circuit_open,
        "circuit_state": agent.circuit_state,
        "probe_failures": agent.probe_failures,
        "effective_cooldown_sec": agent.effective_cooldown_sec,
        "next_probe_at": agent.next_probe_at,
        "cooldown_remaining_sec": agent.cooldown_remaining_sec,
        "last_failure_at": agent.last_failure_at,
        "verify_reason": agent.verify_reason,
        "verified_at": agent.verified_at,
        "catalog_digest": compute_catalog_digest(agent),
        "previous_catalog_digest": agent.previous_catalog_digest,
        "digest_change_count": agent.digest_change_count,
        "last_catalog_change_at": agent.last_catalog_change_at,
    }
    if history is not None:
        data["history"] = history
    return data


@app.get("/api/agents")
def list_agents(
    capability: Optional[str] = Query(None, description="Filter by capability name"),
    q: Optional[str] = Query(None, description="Search query string"),
    sort: str = Query("trust_score", description="Sort field: trust_score, trust_asc, latency, calls"),
):
    agents = registry.list_agents(capability=capability, q=q, sort=sort)
    return {"agents": [_serialize_agent(a) for a in agents]}


@app.post("/api/agents", status_code=status.HTTP_201_CREATED)
def create_agent(payload: AgentCreate, request: Request):
    base_url = str(request.base_url).rstrip("/")
    agent = registry.create_agent(payload, base_url=base_url)
    if not agent:
        raise HTTPException(status_code=500, detail="Failed to create agent")
    return _serialize_agent(agent)


@app.get("/api/agents/{agent_id}")
def get_agent_detail(agent_id: str):
    agent = registry.get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    history = registry.get_agent_history(agent_id, limit=20)
    return _serialize_agent(agent, history=history)


@app.get("/api/agents/{agent_id}/digest-history")
def get_agent_digest_history(agent_id: str, limit: int = Query(20, ge=1, le=50)):
    """Return catalog_digest change history with field-level diffs for auditing silent storefront edits."""
    agent = registry.get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return {
        "agent_id": agent_id,
        "current_digest": compute_catalog_digest(agent),
        "change_count": agent.digest_change_count,
        "history": registry.get_digest_history(agent_id, limit=limit),
    }


@app.get("/api/price-priors")
def list_price_priors(limit: int = Query(20, ge=1, le=50)):
    """Return active 3-tier cold-quorum reference price bands (historical clean quotes + verified peer catalogs)."""
    return {"priors": registry.list_price_priors(limit=limit)}


@app.patch("/api/agents/{agent_id}")
def update_agent_profile(agent_id: str, payload: AgentUpdate):
    """Update a merchant's mutable storefront details (catalog, hours, price_range, description, capabilities)."""
    updated = registry.update_agent(agent_id, payload)
    if not updated:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return _serialize_agent(updated)


@app.post("/api/quotes/verify")
def verify_quote(payload: QuoteVerifyRequest):
    """Verify the HMAC-SHA256 integrity and expiry of a signed price.quote receipt."""
    return verify_quote_receipt(payload.quote)


@app.post("/api/agents/{agent_id}/verify")
def verify_agent_source(agent_id: str, request: Request):
    """Re-verify an agent's live endpoint/manifest signature and persist updated trust score."""
    agent = registry.get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    base_url = str(request.base_url).rstrip("/")
    verifiable_before = agent.trust_breakdown.verifiable
    trust_before = agent.trust_score

    parsed = urllib.parse.urlparse((agent.endpoint or "").strip())
    path_parts = [p for p in parsed.path.split("/") if p]
    if (
        len(path_parts) >= 2
        and path_parts[0] == "partner"
        and (path_parts[1] in DEMO_PARTNERS or path_parts[1].startswith("demo-"))
    ):
        token = path_parts[1]
        agents_map = _get_partner_agents(token)
        matched = any(
            agent.endpoint.endswith(a.endpoint) for a in agents_map.values()
        )
        if matched:
            verifiable, reason = (
                30 if parsed.scheme == "https" else 26,
                "verified_external_manifest",
            )
        else:
            verifiable, reason = 14, "domain_manifest_mismatch"
    else:
        verifiable, reason = evaluate_source_verifiability(agent.endpoint, base_url=base_url)

    updated = registry.update_verification(
        agent_id=agent_id, verifiable=verifiable, verify_reason=reason
    )
    return {
        "ok": True,
        "agent_id": agent_id,
        "verifiable_before": verifiable_before,
        "verifiable_after": updated.trust_breakdown.verifiable,
        "verify_reason": updated.verify_reason,
        "verified_at": updated.verified_at,
        "trust_score_before": trust_before,
        "trust_score_after": updated.trust_score,
        "agent": _serialize_agent(updated),
    }


@app.post("/api/agents/{agent_id}/probe")
def probe_agent_recovery(agent_id: str):
    """Run a single safe canary probe to test recovery and clear/advance circuit backoff."""
    agent = registry.get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    state_before = agent.circuit_state
    trust_before = agent.trust_score
    cooldown_before = agent.effective_cooldown_sec
    probe_cap, probe_params = choose_probe_capability(agent)

    ok, latency_ms, result, err = execute_agent_capability(
        agent=agent, capability=probe_cap, params=probe_params
    )
    was_circuit_probe = state_before in ("open", "half_open")
    updated = registry.record_invocation(
        agent_id=agent_id,
        ok=ok,
        latency_ms=latency_ms,
        was_probe=was_circuit_probe,
    )
    return {
        "ok": ok,
        "agent_id": agent_id,
        "probe_capability": probe_cap,
        "probe_params": probe_params,
        "latency_ms": latency_ms,
        "circuit_state_before": state_before,
        "circuit_state_after": updated.circuit_state,
        "cooldown_before_sec": cooldown_before,
        "cooldown_after_sec": updated.effective_cooldown_sec,
        "probe_failures": updated.probe_failures,
        "trust_score_before": trust_before,
        "trust_score_after": updated.trust_score,
        "recovered": state_before in ("open", "half_open") and updated.circuit_state == "closed",
        "result": result,
        "error": err,
        "agent": _serialize_agent(updated),
    }


@app.get("/api/trust-history")
def get_trust_history(limit: int = Query(15, ge=2, le=50)):
    """Return historical invocation/trust trajectories for all registered agents."""
    return {"histories": registry.get_all_trust_histories(limit=limit)}


@app.post("/api/agents/{agent_id}/invoke")
def invoke_agent(agent_id: str, payload: InvokeRequest):
    agent = registry.get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    ok, latency_ms, result, err = execute_agent_capability(
        agent=agent, capability=payload.capability, params=payload.params
    )

    # Record invocation and update trust stats
    was_circuit_probe = agent.circuit_state == "half_open"
    registry.record_invocation(
        agent_id=agent_id, ok=ok, latency_ms=latency_ms, was_probe=was_circuit_probe
    )

    return {
        "agent_id": agent_id,
        "capability": payload.capability,
        "ok": ok,
        "latency_ms": latency_ms,
        "result": result,
        "error": err,
    }


@app.get("/api/discover")
def discover_external_agents(url: str = Query(..., description="Target site URL"), request: Request = None):
    raw = (url or "").strip()
    if "://" in raw and not raw.startswith(("http://", "https://")):
        return {"ok": False, "url": raw,
                "error": "Blocked non-http(s) URL scheme"}
    parsed = urllib.parse.urlparse(raw if raw.startswith(("http://", "https://")) else f"http://{raw}")
    # Support in-process resolution for /partner/{token} even under TestClient
    if parsed.path.startswith("/partner/"):
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "partner":
            token = parts[1]
            if token in DEMO_PARTNERS or token.startswith("demo-"):
                base_url = f"{parsed.scheme}://{parsed.netloc}/partner/{token}"
                agents_map = _get_partner_agents(token)
                manifest_data = generate_agent_network_manifest(
                    list(agents_map.values()),
                    base_url=f"{parsed.scheme}://{parsed.netloc}",
                    network_name=f"partner-{token}",
                    site_name=f"AgentBazaar Partner Site ({token})",
                    site_description="Callable Partner Site B demo node for cross-site Open Agentic Web invocation",
                )
                return {
                    "ok": True,
                    "url": f"{base_url}/.well-known/agent-network.json",
                    "source_site": f"{parsed.netloc}/partner/{token}",
                    "network": manifest_data["network"],
                    "version": manifest_data["version"],
                    "name": manifest_data["name"],
                    "description": manifest_data["description"],
                    "signature": manifest_data["signature"],
                    "signature_valid": True,
                    "agents_count": len(manifest_data["agents"]),
                    "agents": [
                        {**ag, "source_site": f"{parsed.netloc}/partner/{token}"}
                        for ag in manifest_data["agents"]
                    ],
                }
    result = fetch_and_discover(url)
    return result


@app.post("/api/cross-invoke")
def cross_invoke_agent(payload: CrossInvokeRequest):
    """Invoke a discovered external agent endpoint with source-site attribution."""
    parsed = urllib.parse.urlparse(payload.endpoint.strip())
    # If targeting a local /partner/{token}/agents/{agent_id}/invoke endpoint on same instance,
    # execute directly to support TestClient and avoid single-process loopback overhead.
    path_parts = [p for p in parsed.path.split("/") if p]
    if len(path_parts) == 5 and path_parts[0] == "partner" and path_parts[2] == "agents" and path_parts[4] == "invoke":
        token = path_parts[1]
        target_agent_id = path_parts[3]
        if token in DEMO_PARTNERS or token.startswith("demo-"):
            agents_map = _get_partner_agents(token)
            if target_agent_id not in agents_map:
                raise HTTPException(status_code=404, detail=f"Partner agent '{target_agent_id}' not found")
            ag = agents_map[target_agent_id]
            ok, lat, res, err = execute_agent_capability(
                agent=Agent(**{**ag.model_dump(), "endpoint": f"/api/agents/{ag.id}/invoke"}),
                capability=payload.capability,
                params=payload.params,
            )
            source_site = payload.source_site or f"{parsed.netloc}/partner/{token}"
            if isinstance(res, dict):
                res["source_site"] = source_site
            return {
                "agent_id": target_agent_id,
                "capability": payload.capability,
                "source_site": source_site,
                "endpoint": payload.endpoint,
                "ok": ok,
                "latency_ms": lat,
                "result": res,
                "error": err,
            }

    remote_res = invoke_remote_endpoint(
        endpoint=payload.endpoint,
        capability=payload.capability,
        params=payload.params,
        agent_id=payload.agent_id,
        source_site=payload.source_site,
    )
    if remote_res.get("ok"):
        valid, schema_err = validate_capability_result(
            payload.capability, payload.params, remote_res.get("result")
        )
        if not valid:
            remote_res["ok"] = False
            remote_res["result"] = None
            remote_res["error"] = f"Schema validation rejected: {schema_err}"
            remote_res["schema_rejected"] = True
        elif (
            payload.capability == "price.quote"
            and isinstance(remote_res.get("result"), dict)
            and (
                remote_res["result"].get("quote_signature")
                or remote_res["result"].get("quote_sig_alg") == "hmac-sha256-v1"
            )
        ):
            vr = verify_quote_receipt(remote_res["result"])
            if not vr.get("valid"):
                remote_res["ok"] = False
                remote_res["result"] = None
                remote_res["error"] = f"Receipt verification rejected: {vr.get('reason')}"
                remote_res["receipt_rejected"] = True
            else:
                remote_res["result"]["receipt_verified"] = True
    return remote_res


@app.post("/api/demo-partner", status_code=status.HTTP_201_CREATED)
def create_demo_partner(request: Request):
    """One-click generate a live callable Partner Site B manifest & agent endpoints for cross-site demo."""
    token = f"demo-{secrets.token_hex(3)}"
    agents_map = _build_partner_agents(token)
    DEMO_PARTNERS[token] = agents_map

    base_url = str(request.base_url).rstrip("/")
    partner_url = f"{base_url}/partner/{token}"
    manifest_url = f"{partner_url}/.well-known/agent-network.json"
    agents_list = list(agents_map.values())
    sample_agent = agents_list[0]

    return {
        "ok": True,
        "token": token,
        "partner_url": partner_url,
        "manifest_url": manifest_url,
        "source_site": f"{urllib.parse.urlparse(base_url).netloc}/partner/{token}",
        "sample_invoke_url": f"{base_url}{sample_agent.endpoint}",
        "agents": [
            {
                "id": a.id,
                "name": a.name,
                "capabilities": a.capabilities,
                "endpoint": f"{base_url}{a.endpoint}",
                "trust_score": a.trust_score,
            }
            for a in agents_list
        ],
    }


@app.get("/partner/{token}/.well-known/agent-network.json")
def get_partner_manifest(token: str, request: Request):
    agents_map = _get_partner_agents(token)
    base_url = str(request.base_url).rstrip("/")
    manifest_data = generate_agent_network_manifest(
        list(agents_map.values()),
        base_url=base_url,
        network_name=f"partner-{token}",
        site_name=f"AgentBazaar Partner Site ({token})",
        site_description="Callable Partner Site B demo node for cross-site Open Agentic Web invocation",
    )
    return JSONResponse(
        content=manifest_data,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )


@app.post("/partner/{token}/agents/{agent_id}/invoke")
def invoke_partner_agent(token: str, agent_id: str, payload: InvokeRequest, request: Request):
    agents_map = _get_partner_agents(token)
    if agent_id not in agents_map:
        raise HTTPException(status_code=404, detail=f"Partner agent '{agent_id}' not found")
    ag = agents_map[agent_id]
    # Run using local rule engine (avoiding self-HTTP loop)
    local_ag = Agent(**{**ag.model_dump(), "endpoint": f"/api/agents/{ag.id}/invoke"})
    ok, latency_ms, result, err = execute_agent_capability(
        agent=local_ag, capability=payload.capability, params=payload.params
    )
    source_site = f"{urllib.parse.urlparse(str(request.base_url)).netloc}/partner/{token}"
    if isinstance(result, dict):
        result["source_site"] = source_site
    return {
        "agent_id": agent_id,
        "capability": payload.capability,
        "source_site": source_site,
        "ok": ok,
        "latency_ms": latency_ms,
        "result": result,
        "error": err,
    }


@app.get("/api/runs")
def list_runs(
    limit: int = Query(20, ge=1, le=100),
    scenario: Optional[str] = Query(None, description="Optional scenario filter"),
):
    """List recent multi-agent collaboration runs with audit evidence counters."""
    return {"runs": registry.list_runs(limit=limit, scenario=scenario)}


@app.post("/api/runs", status_code=status.HTTP_201_CREATED)
def create_run(payload: RunCreate):
    run = run_orchestration(
        registry=registry, scenario=payload.scenario, input_data=payload.input
    )
    return {
        "run_id": run.run_id,
        "scenario": run.scenario,
        "status": run.status,
        "steps_count": len(run.steps),
        "steps": [s.model_dump() for s in run.steps],
        "result": run.result,
        "created_at": run.created_at,
    }


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    run = registry.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")
    return {
        "run_id": run.run_id,
        "scenario": run.scenario,
        "input": run.input,
        "status": run.status,
        "steps": [s.model_dump() for s in run.steps],
        "result": run.result,
        "created_at": run.created_at,
    }


@app.post("/api/reset")
def reset_demo_data(request: Request):
    """Reset demo data. Disabled on public deployments by default.

    Enable for local demos with AGENTBAZAAR_ENABLE_RESET=1, or set
    AGENTBAZAAR_RESET_TOKEN and send it as the X-Reset-Token header.
    """
    token = os.environ.get("AGENTBAZAAR_RESET_TOKEN", "")
    provided = request.headers.get("x-reset-token", "")
    enabled = os.environ.get("AGENTBAZAAR_ENABLE_RESET") == "1"
    if not enabled and not (
            token and provided
            and secrets.compare_digest(token, provided)):
        raise HTTPException(
            status_code=403,
            detail="Reset is disabled on public deployments. "
                   "Set AGENTBAZAAR_ENABLE_RESET=1 for local demos "
                   "or send a valid X-Reset-Token header.")
    registry.reset_to_seeds()
    return {"ok": True, "message": "Demo agents and statistics reset to seed data."}


def _agent_icon_name(agent_id: str) -> str:
    if "tea" in agent_id:
        return "leaf"
    if "flower" in agent_id:
        return "flower"
    if "book" in agent_id:
        return "book"
    if "repair" in agent_id:
        return "wrench"
    if "cafe" in agent_id:
        return "coffee"
    if "stationery" in agent_id:
        return "pen-tool"
    return "store"


def _render_ssr_agent_cards(agents: list) -> str:
    cards = []
    for a in agents:
        icon_name = _agent_icon_name(a.id)
        trust_cls = "trust-high" if a.trust_score >= 80 else ("trust-mid" if a.trust_score >= 50 else "trust-low")
        sr = round((a.calls_ok / a.calls_total) * 100) if a.calls_total > 0 else 100
        caps = "".join(f'<span class="cap-badge">{html.escape(c)}</span>' for c in a.capabilities)
        status_badge = ""
        if a.circuit_state == "open":
            backoff_lbl = f" 退避×{2 ** a.probe_failures}" if a.probe_failures > 0 else ""
            status_badge = f'<span class="badge badge-danger"><svg class="icon-svg" aria-hidden="true"><use href="#icon-shield-alert"/></svg>熔断隔离{backoff_lbl}</span>'
        elif a.circuit_state == "half_open":
            status_badge = '<span class="badge badge-warning"><svg class="icon-svg" aria-hidden="true"><use href="#icon-refresh"/></svg>半开探测</span>'
        elif a.trust_breakdown.verifiable < 15:
            status_badge = '<span class="badge badge-warning"><svg class="icon-svg" aria-hidden="true"><use href="#icon-alert-triangle"/></svg>未验真</span>'
        aid = html.escape(a.id)
        cards.append(
            f'<div class="agent-card" role="button" tabindex="0" onclick="app.openAgentDetail(\'{aid}\')" '
            f'onkeydown="if(event.key===\'Enter\'||event.key===\' \'){{event.preventDefault();app.openAgentDetail(\'{aid}\');}}">'
            f'<div><div class="agent-card-top"><div class="agent-card-title">'
            f'<span class="agent-avatar-box"><svg class="icon-svg" aria-hidden="true"><use href="#icon-{icon_name}"/></svg></span>'
            f'<div><h3>{html.escape(a.name)}</h3><span class="mono-id">{aid}</span></div></div>'
            f'<div style="display:flex; flex-direction:column; align-items:flex-end; gap:0.25rem;">'
            f'<span class="trust-badge tabular {trust_cls}"><svg class="icon-svg" aria-hidden="true"><use href="#icon-shield"/></svg> {a.trust_score} 分</span>'
            f'{status_badge}</div></div>'
            f'<p class="agent-desc">{html.escape(a.description)}</p>'
            f'<div class="caps-row">{caps}</div></div>'
            f'<div class="agent-card-bottom tabular">'
            f'<span>成功率: <strong>{sr}%</strong> ({a.calls_ok}/{a.calls_total})</span>'
            f'<span>p50: <strong>{a.p50_latency_ms}ms</strong></span>'
            f'<span>{html.escape(a.price_range)}</span></div></div>'
        )
    return "\n".join(cards)


# Serve root index.html with initial server-side hydration for instant first paint
@app.get("/")
@app.head("/", include_in_schema=False)
def serve_index():
    index_file = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_file):
        with open(index_file, encoding="utf-8") as f:
            page = f.read()
        agents = registry.list_agents(sort="trust_score")
        total = len(agents)
        avg_trust = round(sum(a.trust_score for a in agents) / total) if total else 0
        verified_cnt = sum(1 for a in agents if a.trust_breakdown.verifiable >= 15)
        open_cnt = sum(1 for a in agents if a.circuit_state == "open")

        page = page.replace('id="stat-agent-count" class="tabular">6<', f'id="stat-agent-count" class="tabular">{total}<')
        page = page.replace('id="stat-verified-count" class="tabular">6/6<', f'id="stat-verified-count" class="tabular">{verified_cnt}/{total}<')
        page = page.replace('id="stat-avg-trust" class="tabular">97<', f'id="stat-avg-trust" class="tabular">{avg_trust}<')
        page = page.replace('id="stat-open-circuits" class="tabular">0<', f'id="stat-open-circuits" class="tabular">{open_cnt}<')

        cards_html = _render_ssr_agent_cards(agents)
        page = re.sub(
            r"<!--SSR_INITIAL_AGENTS_CARDS-->.*?<!--/SSR_INITIAL_AGENTS_CARDS-->",
            cards_html,
            page,
            flags=re.DOTALL,
        )
        serialized = json.dumps([_serialize_agent(a) for a in agents], ensure_ascii=False).replace("</", "<\\/")
        page = page.replace(
            "<!--SSR_INITIAL_AGENTS_JSON-->",
            f'<script id="initial-agents-data" type="application/json">{serialized}</script>',
        )
        return HTMLResponse(content=page)
    return {"message": "AgentBazaar is running. Please add static/index.html"}


# Mount static directory if it exists
if os.path.exists(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
