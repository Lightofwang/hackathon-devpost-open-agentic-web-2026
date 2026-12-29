"""Manifest generation conforming to Open Agentic Web specification and external discovery."""

import datetime
import hashlib
import hmac
import ipaddress
import json
import os
import socket
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from app.models import Agent


def _quote_signing_secret() -> bytes:
    """Secret key for local demo HMAC quote receipts (env-overridable)."""
    return os.environ.get(
        "AGENTBAZAAR_SIGNING_SECRET", "agentbazaar-local-demo-hmac-v1"
    ).encode("utf-8")


def compute_catalog_digest(agent: Agent) -> str:
    """Compute a SHA-256 canonical digest over storefront metadata & published catalog."""
    catalog_entries = sorted(
        [
            {
                "item": c.item,
                "unit_price": int(c.unit_price),
                "stock": int(c.stock),
                "unit": c.unit,
            }
            for c in (agent.catalog or [])
        ],
        key=lambda x: x["item"],
    )
    payload = json.dumps(
        {
            "id": agent.id,
            "name": agent.name,
            "price_range": agent.price_range,
            "hours": agent.hours,
            "catalog": catalog_entries,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"sha256:{hashlib.sha256(payload.encode('utf-8')).hexdigest()}"


def _canonical_quote_payload(quote: Dict[str, Any]) -> bytes:
    fields = {
        "quote_id": str(quote.get("quote_id") or ""),
        "merchant_id": str(quote.get("merchant_id") or ""),
        "item": str(quote.get("item") or ""),
        "unit_price": quote.get("unit_price"),
        "quantity": quote.get("quantity"),
        "total": quote.get("total"),
        "shipping_fee": quote.get("shipping_fee", 0),
        "landed_total": quote.get("landed_total", quote.get("total")),
        "currency": str(quote.get("currency") or "CNY"),
        "quote_issued_at": str(quote.get("quote_issued_at") or ""),
        "quote_expires_at": str(quote.get("quote_expires_at") or ""),
    }
    return json.dumps(
        fields, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def sign_quote_receipt(quote: Dict[str, Any], ttl_sec: int = 1800) -> Dict[str, Any]:
    """Attach an HMAC-SHA256 integrity receipt to a locally issued price.quote."""
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    expires = now + datetime.timedelta(seconds=max(1, int(ttl_sec)))
    signed = dict(quote)
    issued_iso = now.isoformat()
    expires_iso = expires.isoformat()
    seed = f"{signed.get('merchant_id')}:{signed.get('item')}:{signed.get('total')}:{issued_iso}"
    quote_id = f"ABQ-{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:8].upper()}"
    signed["quote_id"] = quote_id
    signed["quote_issued_at"] = issued_iso
    signed["quote_expires_at"] = expires_iso
    signed["quote_sig_alg"] = "hmac-sha256-v1"
    mac = hmac.new(
        _quote_signing_secret(), _canonical_quote_payload(signed), hashlib.sha256
    ).hexdigest()
    signed["quote_signature"] = f"hmac-sha256:{mac}"
    return signed


def verify_quote_receipt(quote: Dict[str, Any]) -> Dict[str, Any]:
    """Verify HMAC-SHA256 integrity and expiry of a signed quote receipt."""
    if not isinstance(quote, dict):
        return {
            "valid": False,
            "signature_valid": False,
            "expired": False,
            "quote_id": None,
            "reason": "invalid_quote_object",
        }
    quote_id = quote.get("quote_id")
    sig = str(quote.get("quote_signature") or "")
    if not quote_id or not sig.startswith("hmac-sha256:"):
        return {
            "valid": False,
            "signature_valid": False,
            "expired": False,
            "quote_id": quote_id,
            "reason": "missing_signature_or_quote_id",
        }
    expected_mac = hmac.new(
        _quote_signing_secret(), _canonical_quote_payload(quote), hashlib.sha256
    ).hexdigest()
    expected_sig = f"hmac-sha256:{expected_mac}"
    sig_ok = hmac.compare_digest(sig, expected_sig)

    expired = False
    exp_raw = str(quote.get("quote_expires_at") or "").replace("Z", "+00:00")
    if exp_raw:
        try:
            exp_dt = datetime.datetime.fromisoformat(exp_raw)
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=datetime.timezone.utc)
            expired = datetime.datetime.now(datetime.timezone.utc) > exp_dt
        except ValueError:
            return {
                "valid": False,
                "signature_valid": sig_ok,
                "expired": False,
                "quote_id": quote_id,
                "reason": "invalid_expiry_timestamp",
            }
    else:
        return {
            "valid": False,
            "signature_valid": sig_ok,
            "expired": False,
            "quote_id": quote_id,
            "reason": "missing_expiry_timestamp",
        }

    if not sig_ok:
        reason = "signature_mismatch_tampered"
    elif expired:
        reason = "quote_expired"
    else:
        reason = "verified_valid_receipt"

    return {
        "valid": bool(sig_ok and not expired),
        "signature_valid": sig_ok,
        "expired": expired,
        "quote_id": quote_id,
        "reason": reason,
        "quote_expires_at": quote.get("quote_expires_at"),
    }


def validate_public_url(url: str) -> Optional[str]:
    """SSRF guard: only public http/https URLs may be fetched.

    Returns an error string when the URL must be blocked, else None.
    DNS is resolved and every resulting address must be a global
    (public) IP, so hostnames pointing at private, loopback or
    link-local addresses are rejected. Set
    AGENTBAZAAR_ALLOW_PRIVATE_DISCOVERY=1 only for local demos.
    """
    if os.environ.get("AGENTBAZAAR_ALLOW_PRIVATE_DISCOVERY") == "1":
        return None
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return f"Blocked non-http(s) URL scheme: {parsed.scheme or '(none)'}"
    host = parsed.hostname
    if not host:
        return "Blocked URL without a hostname"
    if parsed.username or parsed.password:
        return "Blocked URL with embedded credentials"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as e:
        return f"DNS resolution failed for {host}: {e}"
    if not infos:
        return f"DNS resolution returned no addresses for {host}"
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            return (f"Blocked non-public address {ip} for host {host} "
                    "(private/loopback/link-local targets are not allowed)")
    return None


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate every redirect hop against the SSRF guard."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        err = validate_public_url(newurl)
        if err:
            raise ValueError(err)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _safe_urlopen(req, timeout: float):
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    return opener.open(req, timeout=timeout)


def compute_manifest_signature(
    network: str, version: str, agent_entries: List[Dict[str, Any]]
) -> str:
    """Compute a deterministic SHA-256 canonical integrity signature for a manifest."""
    canonical_agents = [
        {
            "id": a.get("id", ""),
            "capabilities": sorted(a.get("capabilities", [])),
            "endpoint": a.get("endpoint", ""),
        }
        for a in sorted(agent_entries, key=lambda x: str(x.get("id", "")))
    ]
    payload = json.dumps(
        {"network": network, "version": version, "agents": canonical_agents},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def generate_agent_network_manifest(
    agents: List[Agent],
    base_url: str = "",
    network_name: str = "agentbazaar",
    site_name: str = "AgentBazaar Open Registry",
    site_description: str = "Open Agentic Web directory and trust registry for merchant and autonomous agents",
) -> Dict[str, Any]:
    """Generate Open Agentic Web compliant manifest at /.well-known/agent-network.json."""
    agent_manifests = []
    for a in agents:
        ep = a.endpoint
        if base_url and ep.startswith("/"):
            ep = f"{base_url.rstrip('/')}{ep}"
        agent_manifests.append(
            {
                "id": a.id,
                "name": a.name,
                "description": a.description,
                "capabilities": a.capabilities,
                "endpoint": ep,
                "trust_score": a.trust_score,
                "price_range": a.price_range,
                "hours": a.hours,
                "catalog": [c.model_dump() for c in (a.catalog or [])],
                "verification": {
                    "verifiable_score": a.trust_breakdown.verifiable,
                    "success_rate_score": a.trust_breakdown.success_rate,
                    "latency_score": a.trust_breakdown.latency,
                    "circuit_open": a.circuit_open,
                    "circuit_state": a.circuit_state,
                    "probe_failures": a.probe_failures,
                    "effective_cooldown_sec": a.effective_cooldown_sec,
                    "next_probe_at": a.next_probe_at,
                    "verify_reason": a.verify_reason,
                    "verified_at": a.verified_at,
                    "catalog_digest": compute_catalog_digest(a),
                },
            }
        )

    signature = compute_manifest_signature(network_name, "0.1", agent_manifests)

    return {
        "network": network_name,
        "version": "0.1",
        "name": site_name,
        "description": site_description,
        "protocol": "open-agentic-web",
        "protocol_version": "0.1.0",
        "source_domain": urllib.parse.urlparse(base_url).netloc if base_url else "localhost",
        "signature_alg": "sha256-canonical-v1",
        "signature": signature,
        "agents": agent_manifests,
    }


def _resolve_manifest_url(url: str) -> Tuple[str, str]:
    """Resolve an input site URL to its agent-network.json manifest URL and origin."""
    raw_url = url.strip()
    if not raw_url.startswith(("http://", "https://")):
        raw_url = f"http://{raw_url}"

    parsed = urllib.parse.urlparse(raw_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"

    if parsed.path.endswith(".json"):
        target_url = raw_url
    else:
        base_path = parsed.path.rstrip("/")
        target_url = f"{origin}{base_path}/.well-known/agent-network.json"
    return target_url, origin


def evaluate_source_verifiability(endpoint: str, base_url: str = "") -> Tuple[int, str]:
    """Evaluate verifiable trust component (0-30) from manifest signature & domain consistency.

    Returns (score, verification_reason).
    """
    ep = (endpoint or "").strip()
    if not ep:
        return 0, "missing_endpoint"

    # Relative local endpoints published directly on this node's /.well-known/agent-network.json
    if ep.startswith("/"):
        return 30, "verified_local_manifest"

    parsed = urllib.parse.urlparse(ep)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return 0, "invalid_endpoint_url"

    base_netloc = urllib.parse.urlparse(base_url).netloc if base_url else ""
    if base_netloc and parsed.netloc == base_netloc:
        return 30, "verified_same_origin"

    # External endpoint: check whether its domain publishes a matching /.well-known/agent-network.json
    origin = f"{parsed.scheme}://{parsed.netloc}"
    manifest_res = fetch_and_discover(origin, timeout=2.5)
    if not manifest_res.get("ok"):
        return 8, "unverified_external_domain"

    matched = any(
        a.get("endpoint") == ep or a.get("endpoint", "").rstrip("/") == ep.rstrip("/")
        for a in manifest_res.get("agents", [])
    )
    if matched and manifest_res.get("signature_valid", True):
        return (30 if parsed.scheme == "https" else 26), "verified_external_manifest"
    if matched:
        return 18, "external_signature_unverified"
    return 14, "domain_manifest_mismatch"


def fetch_and_discover(url: str, timeout: float = 10.0) -> Dict[str, Any]:
    """Fetch and parse external site's agent-network.json manifest."""
    target_url, origin = _resolve_manifest_url(url)
    parsed_target = urllib.parse.urlparse(target_url)
    # Derive site base path (strip /.well-known/agent-network.json if present)
    site_base = target_url
    if site_base.endswith("/.well-known/agent-network.json"):
        site_base = site_base[: -len("/.well-known/agent-network.json")]
    source_site = urllib.parse.urlparse(site_base).netloc + (
        urllib.parse.urlparse(site_base).path.rstrip("/")
    )

    block = validate_public_url(target_url)
    if block:
        return {"ok": False, "url": target_url, "error": block}

    req = urllib.request.Request(
        target_url,
        headers={
            "User-Agent": "AgentBazaar-Crawler/0.1.0 (+https://github.com/agentbazaar)",
            "Accept": "application/json",
        },
    )

    try:
        with _safe_urlopen(req, timeout=timeout) as response:
            if response.status != 200:
                return {
                    "ok": False,
                    "url": target_url,
                    "error": f"HTTP status {response.status}: {response.reason}",
                }
            charset = response.headers.get_content_charset() or "utf-8"
            body = response.read().decode(charset)
            data = json.loads(body)

            raw_agents = data.get("agents", [])
            network = data.get("network", "unknown")
            version = data.get("version", "0.1")

            # Verify manifest signature if provided
            sig = data.get("signature")
            signature_valid: Optional[bool] = None
            if isinstance(sig, str) and sig.startswith("sha256:"):
                expected = compute_manifest_signature(network, version, raw_agents)
                signature_valid = sig == expected

            normalized_agents = []
            for ag in raw_agents:
                ag_copy = dict(ag)
                ep = str(ag_copy.get("endpoint", ""))
                if ep.startswith("/"):
                    ag_copy["endpoint"] = f"{origin}{ep}"
                elif ep and not ep.startswith(("http://", "https://")):
                    ag_copy["endpoint"] = f"{site_base.rstrip('/')}/{ep.lstrip('/')}"
                ag_copy["source_site"] = source_site or parsed_target.netloc
                normalized_agents.append(ag_copy)

            return {
                "ok": True,
                "url": target_url,
                "source_site": source_site or parsed_target.netloc,
                "network": network,
                "version": version,
                "name": data.get("name", "External Agentic Site"),
                "description": data.get("description", ""),
                "signature": sig,
                "signature_valid": signature_valid,
                "agents_count": len(normalized_agents),
                "agents": normalized_agents,
            }
    except Exception as e:
        return {
            "ok": False,
            "url": target_url,
            "error": f"Failed to discover manifest: {str(e)}",
        }


def invoke_remote_endpoint(
    endpoint: str,
    capability: str,
    params: Dict[str, Any],
    agent_id: str = "external-agent",
    source_site: Optional[str] = None,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """Invoke a remote Open Agentic Web agent capability endpoint via HTTP POST."""
    raw_ep = (endpoint or "").strip()
    parsed = urllib.parse.urlparse(raw_ep)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {
            "agent_id": agent_id,
            "capability": capability,
            "source_site": source_site or "invalid",
            "endpoint": raw_ep,
            "ok": False,
            "latency_ms": 0,
            "result": None,
            "error": f"Invalid remote endpoint URL: '{raw_ep}'",
        }

    block = validate_public_url(raw_ep)
    if block:
        return {
            "agent_id": agent_id,
            "capability": capability,
            "source_site": source_site or parsed.netloc,
            "endpoint": raw_ep,
            "ok": False,
            "latency_ms": 0,
            "result": None,
            "error": block,
        }

    resolved_source = source_site or parsed.netloc
    payload_bytes = json.dumps(
        {"capability": capability, "params": params}, ensure_ascii=False
    ).encode("utf-8")

    req = urllib.request.Request(
        raw_ep,
        data=payload_bytes,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "AgentBazaar-Client/0.1.0",
        },
    )

    t0 = time.perf_counter()
    try:
        with _safe_urlopen(req, timeout=timeout) as resp:
            elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
            charset = resp.headers.get_content_charset() or "utf-8"
            data = json.loads(resp.read().decode(charset))
            result = data.get("result", data)
            if isinstance(result, dict) and "source_site" not in result:
                result["source_site"] = resolved_source
            return {
                "agent_id": data.get("agent_id", agent_id),
                "capability": data.get("capability", capability),
                "source_site": resolved_source,
                "endpoint": raw_ep,
                "ok": bool(data.get("ok", True)),
                "latency_ms": data.get("latency_ms", elapsed_ms),
                "result": result,
                "error": data.get("error"),
            }
    except Exception as e:
        elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
        return {
            "agent_id": agent_id,
            "capability": capability,
            "source_site": resolved_source,
            "endpoint": raw_ep,
            "ok": False,
            "latency_ms": elapsed_ms,
            "result": None,
            "error": f"Cross-site invocation failed: {str(e)}",
        }
