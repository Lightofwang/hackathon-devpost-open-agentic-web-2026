"""Local deterministic rule engine for AgentBazaar capabilities and multi-agent scenarios."""

import concurrent.futures
import datetime
import hashlib
import math
import re
import statistics
import time
from typing import Any, Dict, List, Optional, Tuple
from app.manifest import invoke_remote_endpoint, sign_quote_receipt, verify_quote_receipt
from app.models import Agent, CatalogItem, Run, RunStep


def _is_finite_number(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(val)


def parse_price_range(price_range: Optional[str]) -> Optional[Tuple[int, int]]:
    """Parse merchant declared price_range like '¥50–¥500' into (min, max)."""
    if not price_range:
        return None
    nums = [int(n) for n in re.findall(r"\d+", str(price_range))]
    if len(nums) >= 2 and nums[0] > 0 and nums[1] >= nums[0]:
        return nums[0], nums[1]
    return None


def evaluate_quote_consensus(
    quotes: List[Dict[str, Any]],
    peer_low_ratio: float = 0.35,
    peer_high_ratio: float = 3.0,
    fallback_prior: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """3-tier quote consensus guard against positive bait-and-switch & markup outliers.

    Tier 1: Live peer median (>= 3 live quotes in current batch).
    Tier 2/3: External fallback prior (cross-run historical clean median or verified peer catalogs).
    When an external prior triggers on a cold quorum (< 3 live quotes), outlier flags are PRESERVED
    even if all surviving quotes are quarantined, allowing bounded backup failover to fetch a clean quote.
    """
    valid_prices = [
        float(q["unit_price"])
        for q in quotes
        if _is_finite_number(q.get("unit_price")) and float(q["unit_price"]) > 0
    ]

    median_price = 0.0
    ref_source = "none"
    ref_samples = 0
    using_external_prior = False

    if len(valid_prices) >= 3:
        median_price = float(statistics.median(valid_prices))
        ref_source = "live_peer_median"
        ref_samples = len(valid_prices)
    elif fallback_prior and _is_finite_number(fallback_prior.get("median_price")):
        cand_med = float(fallback_prior["median_price"])
        if cand_med > 0:
            median_price = cand_med
            ref_source = str(fallback_prior.get("source") or "historical_item_prior")
            ref_samples = int(fallback_prior.get("sample_count") or 1)
            using_external_prior = True

    ref_meta = {
        "source": ref_source,
        "median_price": round(median_price, 1) if median_price > 0 else 0.0,
        "sample_count": ref_samples,
        "using_external_prior": using_external_prior,
    }

    if median_price <= 0:
        return list(quotes), [], ref_meta

    source_lbl = {
        "live_peer_median": "同行中位价",
        "historical_item_prior": "历史基准价",
        "verified_catalog_prior": "已验真目录基准价",
    }.get(ref_source, "参考基准价")

    clean: List[Dict[str, Any]] = []
    flagged: List[Dict[str, Any]] = []
    for q in quotes:
        up = float(q.get("unit_price", 0))
        if q.get("catalog_matched") is True:
            clean.append(q)
            continue
        if up < median_price * peer_low_ratio:
            q["anomaly_flag"] = "suspicious_lowball"
            q["anomaly_source"] = ref_source
            q["anomaly_reason"] = (
                f"单价 ¥{int(up) if up.is_integer() else up} 低于{source_lbl} ¥{median_price:.0f} "
                f"({int(peer_low_ratio * 100)}% 阈值)，疑似低价钓鱼报价"
            )
            flagged.append(q)
        elif up > median_price * peer_high_ratio:
            q["anomaly_flag"] = "extreme_markup"
            q["anomaly_source"] = ref_source
            q["anomaly_reason"] = (
                f"单价 ¥{int(up) if up.is_integer() else up} 高于{source_lbl} ¥{median_price:.0f} "
                f"({peer_high_ratio:.1f}× 阈值)，疑似异常高价报价"
            )
            flagged.append(q)
        else:
            clean.append(q)

    # For self-referential live peer median only, avoid returning zero quotes if everyone diverged
    if not clean and not using_external_prior:
        return list(quotes), [], ref_meta
    return clean, flagged, ref_meta


def detect_quote_outliers(
    quotes: List[Dict[str, Any]],
    peer_low_ratio: float = 0.35,
    peer_high_ratio: float = 3.0,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Quarantine uncataloged bait-and-switch lowball or extreme markup quotes via peer median consensus.

    Backwards-compatible wrapper around evaluate_quote_consensus (Tier 1 live peer median).
    """
    clean, flagged, _ = evaluate_quote_consensus(
        quotes, peer_low_ratio=peer_low_ratio, peer_high_ratio=peer_high_ratio
    )
    return clean, flagged


def validate_capability_result(
    capability: str,
    params: Dict[str, Any],
    result: Any,
    agent: Optional[Agent] = None,
    check_price_drift: bool = True,
) -> Tuple[bool, str]:
    """Validate remote capability response schema & sanity against poisoning/corruption.

    Returns (is_valid, error_reason).
    """
    if not isinstance(result, dict):
        return False, "response payload is not a JSON object"

    if capability == "price.quote":
        unit_price = result.get("unit_price")
        total = result.get("total")
        if not _is_finite_number(unit_price) or unit_price <= 0:
            return False, f"invalid unit_price ({unit_price!r}); must be > 0"
        if not _is_finite_number(total) or total <= 0:
            return False, f"invalid total ({total!r}); must be > 0"
        if unit_price > 1_000_000 or total > 100_000_000:
            return False, f"anomalous extreme price ({unit_price!r}/{total!r})"

        raw_qty = result.get("quantity", params.get("quantity", 1))
        try:
            qty = max(1, min(1000, int(raw_qty)))
        except (TypeError, ValueError):
            qty = 1
        expected_total = unit_price * qty
        if abs(total - expected_total) > max(1.0, expected_total * 0.05):
            return (
                False,
                f"total mismatch ({total} != unit_price {unit_price} * qty {qty})",
            )

        shipping = result.get("shipping_fee")
        if shipping is not None and (not _is_finite_number(shipping) or shipping < 0):
            return False, f"invalid shipping_fee ({shipping!r}); must be >= 0"

        landed = result.get("landed_total")
        if landed is not None:
            if not _is_finite_number(landed) or landed < total:
                return False, f"invalid landed_total ({landed!r} < total {total})"
            if shipping is not None and abs(landed - (total + shipping)) > 1.0:
                return False, f"landed_total mismatch ({landed} != {total} + {shipping})"

        currency = result.get("currency")
        if currency is not None and str(currency).upper() not in ("CNY", "RMB", "¥"):
            return False, f"unsupported currency ({currency!r}); expected CNY"

        if not str(result.get("item") or "").strip():
            return False, "missing item name in quote"

        if check_price_drift and agent is not None:
            cat_entry = _find_catalog_entry(agent, str(result.get("item") or ""))
            if cat_entry is not None:
                listed = float(cat_entry.unit_price)
                if unit_price < listed * 0.25:
                    return (
                        False,
                        f"bait-and-switch lowball vs catalog ({unit_price} < 25% of listed {int(listed)})",
                    )
                if unit_price > listed * 3.5:
                    return (
                        False,
                        f"extreme markup vs catalog ({unit_price} > 3.5x listed {int(listed)})",
                    )
            else:
                pr = parse_price_range(getattr(agent, "price_range", None))
                if pr is not None:
                    min_p, max_p = pr
                    if unit_price < min_p * 0.2:
                        return (
                            False,
                            f"bait-and-switch below declared price_range ({unit_price} < 20% of ¥{min_p})",
                        )
                    if unit_price > max_p * 5.0:
                        return (
                            False,
                            f"extreme markup above declared price_range ({unit_price} > 5x ¥{max_p})",
                        )
        return True, ""

    if capability == "stock.check":
        qty = result.get("quantity", result.get("stock_qty"))
        if qty is not None and (not _is_finite_number(qty) or qty < 0):
            return False, f"invalid stock quantity ({qty!r})"
        in_stock = result.get("in_stock")
        if in_stock is not None and not isinstance(in_stock, bool):
            return False, f"invalid in_stock flag ({in_stock!r})"
        return True, ""

    if capability == "order.status":
        if not str(result.get("order_id") or "").strip():
            return False, "missing order_id in order.status response"
        if not str(result.get("status") or result.get("status_text") or "").strip():
            return False, "missing status/status_text in order.status response"
        return True, ""

    if capability == "appointment.book":
        code = str(result.get("confirmation_code") or "").strip()
        if len(code) < 4:
            return False, f"missing or invalid confirmation_code ({code!r})"
        st = result.get("status")
        if st is not None and str(st).lower() not in ("confirmed", "ok", "booked"):
            return False, f"unexpected appointment status ({st!r})"
        return True, ""

    return True, ""


def choose_probe_capability(agent: Agent) -> Tuple[str, Dict[str, Any]]:
    """Select the safest read-only capability and parameters for a health canary probe."""
    caps = list(agent.capabilities or [])
    if "stock.check" in caps:
        item = agent.catalog[0].item if getattr(agent, "catalog", None) else "龙井 250g"
        return "stock.check", {"item": item}
    if "price.quote" in caps:
        item = agent.catalog[0].item if getattr(agent, "catalog", None) else "龙井 250g"
        return "price.quote", {"item": item, "quantity": 1}
    if "order.status" in caps:
        return "order.status", {"order_id": "ORD-PROBE-0001"}
    if "appointment.book" in caps:
        return "appointment.book", {
            "service": "健康探测",
            "slot": "明日 14:00",
            "customer_name": "ProbeCheck",
        }
    return (caps[0] if caps else "price.quote"), {"item": "龙井 250g", "quantity": 1}


# Curated merchant catalog prices for high realism
CATALOG_PRICES = {
    # Tea products
    "龙井": {"base": 128, "unit": "250g", "name": "特级高山西湖龙井"},
    "龙井 250g": {"base": 128, "unit": "250g", "name": "特级高山西湖龙井"},
    "碧螺春": {"base": 115, "unit": "200g", "name": "明前洞庭碧螺春"},
    "普洱": {"base": 180, "unit": "饼", "name": "陈年老树普洱生茶饼"},
    "红茶": {"base": 98, "unit": "200g", "name": "正山小种红茶"},
    # Flower products
    "玫瑰": {"base": 99, "unit": "束", "name": "香槟玫瑰11枝礼盒"},
    "玫瑰花束": {"base": 99, "unit": "束", "name": "香槟玫瑰11枝礼盒"},
    "百合": {"base": 128, "unit": "篮", "name": "多头白百合花篮"},
    "向日葵": {"base": 68, "unit": "束", "name": "阳光向日葵5枝"},
    # Book products
    "智能体未来": {"base": 68, "unit": "本", "name": "《智能体未来：开放网络与多智能体系统》"},
    "开放网络简史": {"base": 55, "unit": "本", "name": "《开放网络简史》精装版"},
    "Python编程": {"base": 89, "unit": "本", "name": "《Python高并发与多智能体实战》"},
    # Repair services
    "屏幕更换": {"base": 260, "unit": "次", "name": "原厂品质OLED屏幕总成更换"},
    "电池更换": {"base": 150, "unit": "次", "name": "高容量聚合物电池更换"},
    "清洁除尘": {"base": 50, "unit": "次", "name": "全机超声波深度清洁与除尘"},
    # Coffee products
    "咖啡豆": {"base": 78, "unit": "250g", "name": "日晒耶加雪菲精品咖啡豆"},
    "拿铁豆": {"base": 65, "unit": "250g", "name": "经典意式拼配深烘咖啡豆"},
    "挂耳包": {"base": 45, "unit": "盒", "name": "便携挂耳咖啡混合装(10袋)"},
    # Stationery
    "宣纸": {"base": 45, "unit": "刀", "name": "手工特种生宣纸100张"},
    "毛笔": {"base": 75, "unit": "支", "name": "特级纯狼毫中楷毛笔"},
    "墨汁": {"base": 38, "unit": "瓶", "name": "一得阁高级精装油烟墨汁"},
}


def _find_catalog_entry(agent: Agent, item: str) -> Optional[CatalogItem]:
    """Match an item name against the merchant's published catalog."""
    clean = item.strip().lower()
    if not clean or not getattr(agent, "catalog", None):
        return None
    for entry in agent.catalog:
        e_name = entry.item.strip().lower()
        if e_name == clean or e_name in clean or clean in e_name:
            return entry
    return None


def _parse_hhmm(token: str) -> Optional[int]:
    m = re.match(r"^(\d{1,2}):(\d{2})$", token.strip())
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh * 60 + mm
    return None


def _is_slot_within_hours(slot: str, hours: str) -> Tuple[bool, str]:
    """Validate whether a requested appointment slot falls within merchant operating hours."""
    clean_hours = (hours or "09:00–21:00").replace("-", "–").replace("~", "–")
    hour_matches = re.findall(r"\d{1,2}:\d{2}", clean_hours)
    if len(hour_matches) < 2:
        return True, "营业时间内"

    open_min = _parse_hhmm(hour_matches[0])
    close_min = _parse_hhmm(hour_matches[1])
    if open_min is None or close_min is None:
        return True, "营业时间内"

    slot_times = re.findall(r"\d{1,2}:\d{2}", slot or "")
    for tok in slot_times:
        t_min = _parse_hhmm(tok)
        if t_min is not None and (t_min < open_min or t_min > close_min):
            return (
                False,
                f"预约时段 '{slot}'（{tok}）超出商家营业时间（{hours}）",
            )

    if not slot_times and any(kw in (slot or "") for kw in ("凌晨", "半夜", "深夜")):
        return False, f"预约时段 '{slot}' 属于非营业深夜时段（营业时间 {hours}）"

    return True, f"处于营业时间（{hours}）内"


def _evaluate_trust_gate(agent: Agent) -> Tuple[bool, str, bool]:
    """Check trust, source verification, and tri-state circuit-breaker gates.

    Returns (allowed, reason, is_half_open_probe).
    """
    c_state = getattr(agent, "circuit_state", "open" if getattr(agent, "circuit_open", False) else "closed")
    if c_state == "open":
        return False, f"熔断保护开启（连续失败 {agent.recent_fail_streak} 次，冷却期隔离）", False
    if agent.trust_breakdown.verifiable < 15:
        return False, f"来源未通过 Manifest 验真（验真分 {agent.trust_breakdown.verifiable}/30 < 15）", False
    if c_state == "half_open":
        return True, f"熔断冷却结束，执行半开试探探测（此前连败 {agent.recent_fail_streak} 次）", True
    if agent.trust_score < 50:
        return False, f"综合信任分过低（{agent.trust_score} < 50）", False
    return True, "信任与来源验真通过", False


def _derive_price_from_item(agent: Agent, item: str) -> int:
    """Deterministically compute price for any given item based on merchant catalog or fallback."""
    cat_entry = _find_catalog_entry(agent, item)
    if cat_entry is not None:
        return int(cat_entry.unit_price)

    # Check if item hits shared catalog
    clean_item = item.strip()
    for cat_key, cat_val in CATALOG_PRICES.items():
        if cat_key in clean_item or clean_item in cat_key:
            base = cat_val["base"]
            # Small agent-specific variation (+/- 15%) derived deterministically
            h = int(hashlib.md5(f"{agent.id}:{cat_key}".encode("utf-8")).hexdigest(), 16)
            diff = (h % 31) - 15  # -15 to +15
            return max(15, base + diff)

    # Fallback: parse agent price_range, e.g. "¥50–¥500"
    min_p, max_p = 50, 200
    try:
        parts = agent.price_range.replace("¥", "").replace("$", "").split("–")
        if len(parts) == 2:
            min_p = int(parts[0].strip())
            max_p = int(parts[1].strip())
    except Exception:
        pass
    h = int(hashlib.md5(f"{agent.id}:{clean_item}".encode("utf-8")).hexdigest(), 16)
    return min_p + (h % max(1, max_p - min_p + 1))


def execute_agent_capability(
    agent: Agent,
    capability: str,
    params: Dict[str, Any],
    enable_drift_guard: bool = True,
    enable_receipt_guard: bool = True,
) -> Tuple[bool, int, Optional[Dict[str, Any]], Optional[str]]:
    """Execute a single capability on an agent using local rule engine or remote HTTP endpoint.

    Returns: (ok, latency_ms, result, error)
    """
    start_time = time.perf_counter()

    if capability not in agent.capabilities:
        elapsed_ms = max(5, int((time.perf_counter() - start_time) * 1000) + 12)
        return (
            False,
            elapsed_ms,
            None,
            f"Capability '{capability}' is not supported by agent '{agent.id}' (Available: {agent.capabilities})",
        )

    # Forward to external HTTP endpoint if agent is hosted externally
    ep = (agent.endpoint or "").strip()
    local_suffix = f"/api/agents/{agent.id}/invoke"
    if ep.startswith(("http://", "https://")) and not ep.endswith(local_suffix):
        remote_res = invoke_remote_endpoint(
            endpoint=ep,
            capability=capability,
            params=params,
            agent_id=agent.id,
        )
        ok = bool(remote_res.get("ok"))
        lat = int(remote_res.get("latency_ms", 0))
        res_payload = remote_res.get("result")
        err_msg = remote_res.get("error")
        if ok:
            valid, schema_err = validate_capability_result(
                capability,
                params,
                res_payload,
                agent=agent,
                check_price_drift=enable_drift_guard,
            )
            if not valid:
                return (
                    False,
                    lat,
                    None,
                    f"Schema validation rejected: {schema_err}",
                )
            # Inline forged/expired receipt check when a node presents an HMAC quote signature
            if (
                enable_receipt_guard
                and capability == "price.quote"
                and isinstance(res_payload, dict)
                and (
                    res_payload.get("quote_signature")
                    or res_payload.get("quote_sig_alg") == "hmac-sha256-v1"
                )
            ):
                vr = verify_quote_receipt(res_payload)
                if not vr.get("valid"):
                    return (
                        False,
                        lat,
                        None,
                        f"Receipt verification rejected: {vr.get('reason')}",
                    )
                res_payload["receipt_verified"] = True
        return (ok, lat, res_payload, err_msg)

    try:
        if capability == "price.quote":
            item = str(params.get("item", "特选商品")).strip()
            try:
                quantity = int(params.get("quantity", 1))
            except (TypeError, ValueError):
                quantity = 1
            quantity = max(1, min(1000, quantity))
            cat_entry = _find_catalog_entry(agent, item)
            unit_price = _derive_price_from_item(agent, item)
            total = unit_price * quantity
            if cat_entry is not None:
                stock_qty = int(cat_entry.stock)
                unit_label = cat_entry.unit
                catalog_matched = True
            else:
                h_stk = int(hashlib.md5(f"{agent.id}:{item}:stock".encode("utf-8")).hexdigest(), 16)
                stock_qty = (h_stk % 30) + 3
                unit_label = "件"
                catalog_matched = False
            in_stock = stock_qty >= quantity
            stock_shortfall = max(0, quantity - stock_qty)
            free_shipping_threshold = 99
            shipping_fee = 0 if total >= free_shipping_threshold else 8
            landed_total = total + shipping_fee
            result = {
                "item": item,
                "unit_price": unit_price,
                "currency": "CNY",
                "quantity": quantity,
                "total": total,
                "shipping_fee": shipping_fee,
                "free_shipping_threshold": free_shipping_threshold,
                "landed_total": landed_total,
                "in_stock": in_stock,
                "stock_qty": stock_qty,
                "stock_shortfall": stock_shortfall,
                "unit": unit_label,
                "catalog_matched": catalog_matched,
                "valid_until": "当日24:00前有效",
                "merchant": agent.name,
                "merchant_id": agent.id,
                "notes": f"{agent.name} 专供保障，营业时间 {agent.hours}",
            }
            result = sign_quote_receipt(result)
            result["receipt_verified"] = True

        elif capability == "stock.check":
            item = str(params.get("item", "特选商品")).strip()
            cat_entry = _find_catalog_entry(agent, item)
            if cat_entry is not None:
                stock_qty = int(cat_entry.stock)
                unit_label = cat_entry.unit
            else:
                h = int(hashlib.md5(f"{agent.id}:{item}:stock".encode("utf-8")).hexdigest(), 16)
                stock_qty = (h % 30) + 3
                unit_label = "件"
            result = {
                "item": item,
                "in_stock": stock_qty > 0,
                "quantity": stock_qty,
                "unit": unit_label,
                "warehouse": f"{agent.name} 专属仓储",
                "restock_cycle": "每周二/五定期补货",
                "merchant": agent.name,
                "merchant_id": agent.id,
            }

        elif capability == "order.status":
            order_id = str(params.get("order_id", "ORD-2026-88992")).strip()
            h = int(hashlib.md5(f"{agent.id}:{order_id}".encode("utf-8")).hexdigest(), 16)
            statuses = [
                ("in_transit", "运输中", "同城物流中心分拣完毕，正由快递专员配送"),
                ("processing", "备货中", "商家已确认订单并完成质检验货"),
                ("delivered", "已送达", "客户已签收，欢迎再次光临"),
            ]
            status_code, status_label, desc = statuses[h % len(statuses)]
            result = {
                "order_id": order_id,
                "status": status_code,
                "status_text": status_label,
                "current_location": "朝阳区分拣中心" if status_code != "delivered" else "收货地址",
                "carrier": f"{agent.name} 合作速运",
                "description": desc,
                "timeline": [
                    {"time": "09:30", "event": "商家智能体接收订单并校验库存"},
                    {"time": "10:15", "event": "商品完成质检打包并贴单出库"},
                    {"time": "11:40", "event": "同城配送干线运输中"},
                    {"time": "14:20", "event": desc},
                ],
            }

        elif capability == "appointment.book":
            service = str(params.get("service", "标准到店服务")).strip()
            slot = str(params.get("slot", "明日 14:00–15:30")).strip()
            customer_name = str(params.get("customer_name", "尊贵顾客")).strip()
            contact = str(params.get("contact", "13800000000")).strip()

            hours_ok, hours_msg = _is_slot_within_hours(slot, agent.hours)
            if not hours_ok:
                elapsed_ms = max(5, int((time.perf_counter() - start_time) * 1000) + 8)
                return (False, elapsed_ms, None, hours_msg)

            h = hashlib.md5(f"{agent.id}:{service}:{slot}:{customer_name}".encode("utf-8")).hexdigest()
            code = f"AB-{h[:6].upper()}"
            result = {
                "confirmation_code": code,
                "service": service,
                "slot": slot,
                "merchant": agent.name,
                "merchant_id": agent.id,
                "customer_name": customer_name,
                "contact": contact,
                "status": "confirmed",
                "address": f"北京市朝阳区三里屯街道 {agent.name} 旗舰店",
                "instructions": "凭预约确认码到店即可享受优先服务，无需排队",
                "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }

        else:
            elapsed_ms = max(5, int((time.perf_counter() - start_time) * 1000) + 15)
            return (False, elapsed_ms, None, f"Unsupported capability handler for '{capability}'")

        # Deterministic realistic simulated latency (50 - 180 ms)
        h_lat = int(hashlib.md5(f"{agent.id}:{capability}:{start_time}".encode("utf-8")).hexdigest(), 16)
        simulated_delay_ms = 45 + (h_lat % 75)
        # Small real sleep to allow realistic timing
        time.sleep(simulated_delay_ms / 1000.0)
        elapsed_ms = int((time.perf_counter() - start_time) * 1000)

        return (True, elapsed_ms, result, None)

    except Exception as e:
        elapsed_ms = max(5, int((time.perf_counter() - start_time) * 1000))
        return (False, elapsed_ms, None, f"Execution failed: {str(e)}")


def run_orchestration(
    registry,
    scenario: str,
    input_data: Dict[str, Any],
    enable_quote_integrity: bool = True,
    enable_cold_quorum_prior: bool = True,
    enable_receipt_guard: bool = True,
) -> Run:
    """Run a multi-agent orchestration workflow and record all steps and results."""
    run_id = f"run-{scenario[:8]}-{int(time.time() * 1000) % 1000000:06d}"
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    steps: List[RunStep] = []
    step_num = 1

    if scenario == "compare-price":
        item = str(input_data.get("item", "龙井 250g")).strip()
        try:
            quantity = int(input_data.get("quantity", 2))
        except (TypeError, ValueError):
            quantity = 1
        quantity = max(1, min(1000, quantity))

        # Step 1: Discover agents with capability price.quote
        agents = registry.list_agents(capability="price.quote")
        steps.append(
            RunStep(
                step=step_num,
                agent_id="coordinator",
                action="discover_agents",
                status="success",
                detail={
                    "message": f"在注册表中检索具备 'price.quote' 能力的智能体，共找到 {len(agents)} 个商家智能体",
                    "matched_agents": [a.id for a in agents],
                },
                latency_ms=12,
                timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            )
        )
        step_num += 1

        # Step 2: Verify trust, source verification & tri-state circuit-breaker gate
        # Order candidates so verified healthy nodes are evaluated first, while cooled-down half_open nodes remain eligible for 1 canary probe.
        ordered_candidates = sorted(
            agents,
            key=lambda a: (
                0 if a.trust_breakdown.verifiable >= 15 else 1,
                0 if getattr(a, "circuit_state", "closed") == "closed" else (1 if getattr(a, "circuit_state", "closed") == "half_open" else 2),
                -a.trust_score,
            ),
        )
        candidates = ordered_candidates[:8]
        trusted_candidates: List[Agent] = []
        half_open_probes: List[str] = []
        blocked_agents: List[str] = []
        for ag in candidates:
            t_score = ag.trust_score
            gate_ok, gate_reason, is_probe = _evaluate_trust_gate(ag)
            if is_probe and len(half_open_probes) >= 1:
                gate_ok = False
                gate_reason = "本轮半开探测配额已满，暂缓探测"
            ver_status = (
                "half_open_probe"
                if (gate_ok and is_probe)
                else ("verified" if (gate_ok and t_score >= 80) else ("standard" if gate_ok else "warning"))
            )
            steps.append(
                RunStep(
                    step=step_num,
                    agent_id=ag.id,
                    action="verify_trust",
                    status="success" if gate_ok else "failed",
                    detail={
                        "message": (
                            f"探测商家 '{ag.name}' ({ag.id})：{gate_reason}"
                            if is_probe and gate_ok
                            else (
                                f"验证商家 '{ag.name}' ({ag.id}) 的信任分：{t_score}（{gate_reason}）"
                                if gate_ok
                                else f"拦截商家 '{ag.name}' ({ag.id})：{gate_reason}"
                            )
                        ),
                        "trust_score": t_score,
                        "verifiable": ag.trust_breakdown.verifiable,
                        "success_rate": ag.trust_breakdown.success_rate,
                        "latency_score": ag.trust_breakdown.latency,
                        "circuit_open": ag.circuit_open,
                        "circuit_state": getattr(ag, "circuit_state", "closed"),
                        "is_probe": is_probe and gate_ok,
                        "verdict": ver_status,
                    },
                    latency_ms=8,
                    timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                )
            )
            step_num += 1
            if gate_ok:
                if is_probe:
                    half_open_probes.append(ag.id)
                    # Reserve a slot even if 4 healthy agents are already queued (replace the last healthy slot so recovery probe runs)
                    if len(trusted_candidates) < 4:
                        trusted_candidates.append(ag)
                    else:
                        trusted_candidates[-1] = ag
                elif len(trusted_candidates) < 4:
                    trusted_candidates.append(ag)
            else:
                blocked_agents.append(ag.id)

        # Fallback only if every candidate was blocked
        invoke_targets = trusted_candidates if trusted_candidates else candidates[:3]

        # Step 3: Invoke price.quote across selected merchants IN PARALLEL
        quotes = []
        parallel_results = []
        recovered_agents: List[str] = []
        schema_rejections: List[Dict[str, str]] = []
        forged_receipt_rejections: List[Dict[str, str]] = []
        price_drift_rejections: List[Dict[str, str]] = []
        peer_outliers: List[Dict[str, Any]] = []
        prior_outliers: List[Dict[str, Any]] = []
        backup_failovers: List[str] = []
        quote_receipts_issued = 0
        cold_quorum_saved = False
        ref_meta: Dict[str, Any] = {
            "source": "none",
            "median_price": 0.0,
            "sample_count": 0,
            "using_external_prior": False,
        }
        if invoke_targets:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(invoke_targets)) as pool:
                future_map = {
                    pool.submit(
                        execute_agent_capability,
                        ag,
                        "price.quote",
                        {"item": item, "quantity": quantity},
                        enable_quote_integrity,
                        enable_receipt_guard,
                    ): ag
                    for ag in invoke_targets
                }
                for fut in concurrent.futures.as_completed(future_map):
                    ag = future_map[fut]
                    ok, lat, res, err = fut.result()
                    parallel_results.append((ag, ok, lat, res, err))

        # 3-Tier quote consensus guard: Tier 1 live peer median -> Tier 2 historical clean median -> Tier 3 verified peer catalog prior
        outlier_by_id: Dict[str, Dict[str, Any]] = {}
        if enable_quote_integrity:
            raw_ok_quotes = [
                {**res, "_agent_id": ag.id}
                for ag, ok, _, res, _ in parallel_results
                if ok and isinstance(res, dict) and _is_finite_number(res.get("unit_price"))
            ]
            fallback_prior = None
            if enable_cold_quorum_prior and len(raw_ok_quotes) < 3:
                suspect_ids = {q["_agent_id"] for q in raw_ok_quotes}
                fallback_prior = registry.get_item_price_prior(item, min_samples=2)
                if fallback_prior is None:
                    fallback_prior = registry.get_catalog_price_prior(item, exclude_agent_ids=suspect_ids)
                if fallback_prior is None:
                    fallback_prior = registry.get_catalog_price_prior(item)

            clean_consensus, flagged_list, ref_meta = evaluate_quote_consensus(
                raw_ok_quotes, fallback_prior=fallback_prior
            )
            for fq in flagged_list:
                fid = fq.pop("_agent_id", fq.get("merchant_id", ""))
                outlier_by_id[fid] = fq
                entry = {
                    "agent_id": fid,
                    "merchant": fq.get("merchant", fid),
                    "unit_price": fq.get("unit_price"),
                    "anomaly_flag": fq.get("anomaly_flag"),
                    "anomaly_reason": fq.get("anomaly_reason"),
                    "reference_source": ref_meta.get("source"),
                }
                peer_outliers.append(entry)
                if ref_meta.get("using_external_prior"):
                    prior_outliers.append(entry)
        else:
            clean_consensus = [
                {**res, "_agent_id": ag.id}
                for ag, ok, _, res, _ in parallel_results
                if ok and isinstance(res, dict) and _is_finite_number(res.get("unit_price"))
            ]

        # Bounded backup failover: if cold-quorum quarantine / outages left zero clean quotes, query verified backup peers
        if enable_cold_quorum_prior and enable_quote_integrity and not clean_consensus:
            invoked_ids = {ag.id for ag in invoke_targets}
            backup_pool = [
                a
                for a in ordered_candidates
                if a.id not in invoked_ids
                and getattr(a, "circuit_state", "closed") == "closed"
                and a.trust_breakdown.verifiable >= 15
                and a.trust_score >= 50
            ][:2]
            if backup_pool:
                with concurrent.futures.ThreadPoolExecutor(max_workers=len(backup_pool)) as bpool:
                    bfuts = {
                        bpool.submit(
                            execute_agent_capability,
                            ag,
                            "price.quote",
                            {"item": item, "quantity": quantity},
                            enable_quote_integrity,
                            enable_receipt_guard,
                        ): ag
                        for ag in backup_pool
                    }
                    for fut in concurrent.futures.as_completed(bfuts):
                        ag = bfuts[fut]
                        ok, lat, res, err = fut.result()
                        backup_failovers.append(ag.id)
                        parallel_results.append((ag, ok, lat, res, err))
                        if ok and isinstance(res, dict) and _is_finite_number(res.get("unit_price")):
                            if ref_meta.get("using_external_prior") and ref_meta.get("median_price", 0) > 0:
                                b_clean, b_flag, _ = evaluate_quote_consensus(
                                    [{**res, "_agent_id": ag.id}],
                                    fallback_prior={
                                        "source": ref_meta["source"],
                                        "median_price": ref_meta["median_price"],
                                        "sample_count": ref_meta["sample_count"],
                                    },
                                )
                                if b_flag:
                                    fq = b_flag[0]
                                    outlier_by_id[ag.id] = fq
                                    peer_outliers.append(
                                        {
                                            "agent_id": ag.id,
                                            "merchant": fq.get("merchant", ag.id),
                                            "unit_price": fq.get("unit_price"),
                                            "anomaly_flag": fq.get("anomaly_flag"),
                                            "anomaly_reason": fq.get("anomaly_reason"),
                                            "reference_source": ref_meta.get("source"),
                                        }
                                    )
                                    prior_outliers.append(peer_outliers[-1])
                                    continue
                            clean_consensus.append({**res, "_agent_id": ag.id})
                            if prior_outliers:
                                cold_quorum_saved = True

        backup_set = set(backup_failovers)
        for ag, ok, lat, res, err in parallel_results:
            was_probe = ag.id in half_open_probes
            is_backup = ag.id in backup_set
            flagged_outlier = outlier_by_id.get(ag.id)
            effective_ok = ok and (flagged_outlier is None)
            registry.record_invocation(ag.id, effective_ok, lat, was_probe=was_probe)
            if was_probe and effective_ok:
                recovered_agents.append(ag.id)
            is_schema_rej = bool(
                not ok and isinstance(err, str) and err.startswith("Schema validation rejected:")
            )
            is_receipt_rej = bool(
                not ok and isinstance(err, str) and err.startswith("Receipt verification rejected:")
            )
            if is_schema_rej:
                schema_rejections.append({"agent_id": ag.id, "reason": err})
                if "bait-and-switch" in err or "extreme markup" in err:
                    price_drift_rejections.append({"agent_id": ag.id, "reason": err})
            if is_receipt_rej:
                forged_receipt_rejections.append({"agent_id": ag.id, "reason": err})
            if ok and isinstance(res, dict):
                if "source_site" not in res:
                    res["source_site"] = "local-agentbazaar"
                if "shipping_fee" not in res:
                    res["shipping_fee"] = 0 if res.get("total", 0) >= 99 else 8
                if "landed_total" not in res:
                    res["landed_total"] = int(res.get("total", 0)) + int(res["shipping_fee"])
                if res.get("quote_id") and res.get("quote_signature"):
                    quote_receipts_issued += 1
                if was_probe and effective_ok:
                    res["recovered_from_half_open"] = True
                if is_backup and effective_ok:
                    res["backup_failover"] = True
                if flagged_outlier is not None:
                    res["anomaly_flag"] = flagged_outlier["anomaly_flag"]
                    res["anomaly_reason"] = flagged_outlier["anomaly_reason"]
                # Record clean, anomaly-free, verified prices into cross-run item prior history
                if (
                    enable_cold_quorum_prior
                    and effective_ok
                    and ag.trust_breakdown.verifiable >= 15
                    and _is_finite_number(res.get("unit_price"))
                    and float(res["unit_price"]) > 0
                ):
                    registry.record_clean_item_price(ag.id, item, float(res["unit_price"]))
            steps.append(
                RunStep(
                    step=step_num,
                    agent_id=ag.id,
                    action="backup_failover_quote" if is_backup else "invoke_quote",
                    status="success" if effective_ok else "failed",
                    detail=(
                        res
                        if effective_ok
                        else (
                            {
                                "error": flagged_outlier["anomaly_reason"],
                                "anomaly_flag": flagged_outlier["anomaly_flag"],
                                "unit_price": flagged_outlier.get("unit_price"),
                                "reference_source": ref_meta.get("source"),
                                "was_probe": was_probe,
                                "peer_outlier_quarantined": True,
                            }
                            if flagged_outlier is not None
                            else {
                                "error": err,
                                "was_probe": was_probe,
                                "schema_rejected": is_schema_rej,
                                "receipt_rejected": is_receipt_rej,
                            }
                        )
                    ),
                    latency_ms=lat,
                    timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                )
            )
            step_num += 1
            if ok and res:
                quotes.append(res)

        # Step Final: Compare and aggregate by anomaly-free + stock sufficiency + landed total
        clean_quotes = [q for q in quotes if not q.get("anomaly_flag")]
        in_stock_quotes = [q for q in clean_quotes if q.get("in_stock", True)]
        out_of_stock_filtered = len(clean_quotes) - len(in_stock_quotes)
        all_out_of_stock = bool(clean_quotes and not in_stock_quotes)
        ranked_pool = in_stock_quotes if in_stock_quotes else (clean_quotes if clean_quotes else quotes)
        ranked_pool.sort(key=lambda q: (q.get("landed_total", q["total"]), q["total"]))
        quotes.sort(
            key=lambda q: (
                bool(q.get("anomaly_flag")),
                not q.get("in_stock", True),
                q.get("landed_total", q["total"]),
                q["total"],
            )
        )
        best = ranked_pool[0] if ranked_pool else None
        worst_landed = max((q.get("landed_total", q["total"]) for q in ranked_pool), default=0)
        best_landed = best.get("landed_total", best["total"]) if best else 0
        savings_cny = max(0, worst_landed - best_landed) if best and len(ranked_pool) >= 2 else 0
        max_shipping = max((q.get("shipping_fee", 0) for q in ranked_pool), default=0)
        best_shipping = best.get("shipping_fee", 0) if best else 0
        shipping_saved_cny = max(0, max_shipping - best_shipping) if best and len(ranked_pool) >= 2 else 0
        ship_text = "包邮" if best_shipping == 0 else f"含运费 ¥{best_shipping}"
        outlier_msg = f"，隔离异常报价 {len(peer_outliers)} 家" if peer_outliers else ""
        failover_msg = f"，冷启动替补 {len(backup_failovers)} 家" if backup_failovers else ""
        receipt_msg = f"，拦截伪造收据 {len(forged_receipt_rejections)} 次" if forged_receipt_rejections else ""
        steps.append(
            RunStep(
                step=step_num,
                agent_id="coordinator",
                action="aggregate_quotes",
                status="success" if best else "failed",
                detail={
                    "message": (
                        f"完成到手价汇总：已对比 {len(quotes)} 家报价（剔除缺货 {out_of_stock_filtered} 家{outlier_msg}{receipt_msg}{failover_msg}），最低实付 ¥{best_landed}（{ship_text}）来自 '{best['merchant']}'，较最高省 ¥{savings_cny}"
                        if best
                        else "未获取到有效报价"
                    ),
                    "lowest_total": best["total"] if best else 0,
                    "lowest_landed_total": best_landed,
                    "shipping_fee": best_shipping,
                    "savings_cny": savings_cny,
                    "shipping_saved_cny": shipping_saved_cny,
                    "out_of_stock_filtered": out_of_stock_filtered,
                    "all_out_of_stock": all_out_of_stock,
                    "half_open_probes": half_open_probes,
                    "recovered_agents": recovered_agents,
                    "schema_rejections": schema_rejections,
                    "forged_receipt_rejections": forged_receipt_rejections,
                    "price_drift_rejections": price_drift_rejections,
                    "peer_outliers": peer_outliers,
                    "prior_outliers": prior_outliers,
                    "backup_failovers": backup_failovers,
                    "cold_quorum_saved": cold_quorum_saved,
                    "reference_source": ref_meta.get("source", "none"),
                    "reference_median_price": ref_meta.get("median_price", 0.0),
                    "reference_sample_count": ref_meta.get("sample_count", 0),
                    "quote_receipts_issued": quote_receipts_issued,
                    "blocked_agents": blocked_agents,
                },
                latency_ms=5,
                timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            )
        )

        final_result = {
            "scenario": "compare-price",
            "item": item,
            "quantity": quantity,
            "best_quote": best,
            "all_quotes": quotes,
            "savings_cny": savings_cny,
            "shipping_saved_cny": shipping_saved_cny,
            "out_of_stock_filtered": out_of_stock_filtered,
            "all_out_of_stock": all_out_of_stock,
            "half_open_probes": half_open_probes,
            "recovered_agents": recovered_agents,
            "schema_rejections": schema_rejections,
            "forged_receipt_rejections": forged_receipt_rejections,
            "price_drift_rejections": price_drift_rejections,
            "peer_outliers": peer_outliers,
            "prior_outliers": prior_outliers,
            "backup_failovers": backup_failovers,
            "cold_quorum_saved": cold_quorum_saved,
            "reference_source": ref_meta.get("source", "none"),
            "reference_median_price": ref_meta.get("median_price", 0.0),
            "reference_sample_count": ref_meta.get("sample_count", 0),
            "quote_receipts_issued": quote_receipts_issued,
            "blocked_agents": blocked_agents,
            "summary": f"比价完成！最低到手价为 ¥{best_landed}（商品 ¥{best['total']} + 运费 ¥{best_shipping}，来自 {best['merchant']}）"
            if best
            else "未能获取有效报价",
        }

    elif scenario == "track-order":
        order_id = str(input_data.get("order_id", "ORD-2026-88992")).strip()

        # Step 1: Discover and route by order prefix when possible
        agents = registry.list_agents(capability="order.status")
        prefix_hints = {
            "ORD-TEA": "tea",
            "ORD-CAFE": "cafe",
            "ORD-FLOWER": "flower",
            "ORD-BOOK": "book",
            "ORD-REPAIR": "repair",
            "ORD-2026": "repair",
        }
        hint_kw = next((kw for pfx, kw in prefix_hints.items() if order_id.upper().startswith(pfx)), None)
        if hint_kw:
            agents = sorted(agents, key=lambda a: (0 if hint_kw in a.id else 1, -a.trust_score))

        steps.append(
            RunStep(
                step=step_num,
                agent_id="coordinator",
                action="discover_logistics_agent",
                status="success" if agents else "failed",
                detail={
                    "message": f"检索具备 'order.status' 追踪能力的智能体，共匹配 {len(agents)} 个候选节点",
                    "order_id": order_id,
                    "candidates": [a.id for a in agents],
                },
                latency_ms=10,
                timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            )
        )
        step_num += 1

        # Step 2 & 3: Trust gate + failover invocation across trusted candidates
        res = None
        chosen_agent: Optional[Agent] = None
        trusted_order_agents: List[Tuple[Agent, bool]] = []
        half_open_probes_ord: List[str] = []
        recovered_ord: List[str] = []
        schema_rejections_ord: List[Dict[str, str]] = []
        for ag in agents:
            gate_ok, gate_reason, is_probe = _evaluate_trust_gate(ag)
            if is_probe and len(half_open_probes_ord) >= 1:
                gate_ok = False
                gate_reason = "本轮半开探测配额已满，暂缓探测"
            steps.append(
                RunStep(
                    step=step_num,
                    agent_id=ag.id,
                    action="verify_trust",
                    status="success" if gate_ok else "failed",
                    detail={
                        "message": (
                            f"校验服务商 '{ag.name}' 签名与信任分：{ag.trust_score}（{gate_reason}）"
                            if gate_ok
                            else f"拦截物流节点 '{ag.name}'：{gate_reason}"
                        ),
                        "trust_score": ag.trust_score,
                        "circuit_open": ag.circuit_open,
                        "circuit_state": getattr(ag, "circuit_state", "closed"),
                        "is_probe": is_probe and gate_ok,
                    },
                    latency_ms=6,
                    timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                )
            )
            step_num += 1
            if gate_ok:
                if is_probe:
                    if any(wp for _, wp in trusted_order_agents):
                        continue
                    trusted_order_agents.append((ag, True))
                else:
                    trusted_order_agents.append((ag, False))

        for ag, was_probe in trusted_order_agents:
            if was_probe:
                half_open_probes_ord.append(ag.id)
            ok, lat, cand_res, err = execute_agent_capability(
                ag, "order.status", {"order_id": order_id}
            )
            registry.record_invocation(ag.id, ok, lat, was_probe=was_probe)
            if was_probe and ok:
                recovered_ord.append(ag.id)
            if not ok and isinstance(err, str) and err.startswith("Schema validation rejected:"):
                schema_rejections_ord.append({"agent_id": ag.id, "reason": err})
            steps.append(
                RunStep(
                    step=step_num,
                    agent_id=ag.id,
                    action="query_status",
                    status="success" if ok else "failed",
                    detail=cand_res if ok else {"error": err, "was_probe": was_probe},
                    latency_ms=lat,
                    timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                )
            )
            step_num += 1
            if ok and cand_res:
                res = cand_res
                chosen_agent = ag
                break

        if res and chosen_agent:
            # Step 4: Cross-check stock/dispatch verification with trusted auxiliary merchant
            aux_agents = [
                a
                for a in registry.list_agents(capability="stock.check")
                if a.id != chosen_agent.id and _evaluate_trust_gate(a)[0]
            ]
            if aux_agents:
                aux = aux_agents[0]
                aux_is_probe = getattr(aux, "circuit_state", "closed") == "half_open"
                ok_s, lat_s, res_s, _ = execute_agent_capability(aux, "stock.check", {"item": "订单配套礼品"})
                registry.record_invocation(aux.id, ok_s, lat_s, was_probe=aux_is_probe)
                steps.append(
                    RunStep(
                        step=step_num,
                        agent_id=aux.id,
                        action="cross_check_warehouse",
                        status="success" if ok_s else "failed",
                        detail={
                            "message": f"跨商家前置仓 '{aux.name}' 校验附赠礼品出库状态",
                            "warehouse_status": "已备妥同步派送" if ok_s else "前置仓校验异常",
                        },
                        latency_ms=lat_s,
                        timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    )
                )
                step_num += 1

            final_result = {
                "scenario": "track-order",
                "order_id": order_id,
                "tracking_info": res,
                "half_open_probes": half_open_probes_ord,
                "recovered_agents": recovered_ord,
                "schema_rejections": schema_rejections_ord,
                "summary": f"订单 {order_id} 状态：{res['status_text']}（当前位于：{res['current_location']}）",
            }
        else:
            final_result = {
                "scenario": "track-order",
                "half_open_probes": half_open_probes_ord,
                "recovered_agents": recovered_ord,
                "schema_rejections": schema_rejections_ord,
                "error": "未找到可通过信任校验并响应的物流追踪智能体",
            }

    elif scenario == "book-appointment":
        merchant_id = input_data.get("merchant_id")
        pinned_agent = registry.get_agent(merchant_id) if merchant_id else None
        candidates = (
            [pinned_agent]
            if pinned_agent
            else registry.list_agents(capability="appointment.book")
        )

        service = str(input_data.get("service", "专业到店品鉴与选购")).strip()
        slot = str(input_data.get("slot", "明日 15:00–16:30")).strip()
        customer_name = str(input_data.get("customer_name", "王先生")).strip()
        contact = str(input_data.get("contact", "13912345678")).strip()

        # Step 1: Discover
        steps.append(
            RunStep(
                step=step_num,
                agent_id="coordinator",
                action="match_appointment_merchant",
                status="success" if candidates else "failed",
                detail={
                    "message": (
                        f"为服务 '{service}' 匹配商家智能体，候选 {len(candidates)} 个"
                        if candidates
                        else "未找到支持预约的商家智能体"
                    ),
                    "candidates": [c.id for c in candidates],
                },
                latency_ms=8,
                timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            )
        )
        step_num += 1

        booked_res = None
        last_err = None
        half_open_probes_apt: List[str] = []
        recovered_apt: List[str] = []
        schema_rejections_apt: List[Dict[str, str]] = []
        for cand in candidates:
            # Step 2: Verify Trust Gate
            gate_ok, gate_reason, is_probe = _evaluate_trust_gate(cand)
            if is_probe and len(half_open_probes_apt) >= 1:
                gate_ok = False
                gate_reason = "本轮半开探测配额已满，暂缓探测"
            steps.append(
                RunStep(
                    step=step_num,
                    agent_id=cand.id,
                    action="verify_trust",
                    status="success" if gate_ok else "failed",
                    detail={
                        "message": (
                            f"验证商家 '{cand.name}' 信任凭据：{cand.trust_score}（{gate_reason}）"
                            if gate_ok
                            else f"拦截预约节点 '{cand.name}'：{gate_reason}"
                        ),
                        "trust_score": cand.trust_score,
                        "circuit_open": cand.circuit_open,
                        "circuit_state": getattr(cand, "circuit_state", "closed"),
                        "is_probe": is_probe and gate_ok,
                    },
                    latency_ms=7,
                    timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                )
            )
            step_num += 1
            if not gate_ok:
                last_err = gate_reason
                continue

            # Step 3: Real Operating-Hours Slot Validation
            hours_ok, hours_msg = _is_slot_within_hours(slot, cand.hours)
            steps.append(
                RunStep(
                    step=step_num,
                    agent_id=cand.id,
                    action="check_slot_availability",
                    status="success" if hours_ok else "failed",
                    detail={
                        "message": (
                            f"预约时间段 '{slot}' {hours_msg}，名额尚充裕"
                            if hours_ok
                            else hours_msg
                        ),
                        "available": hours_ok,
                        "hours": cand.hours,
                    },
                    latency_ms=12,
                    timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                )
            )
            step_num += 1
            if not hours_ok:
                last_err = hours_msg
                continue

            # Step 4: Execute booking (only count half_open probe when actually invoked)
            if is_probe:
                half_open_probes_apt.append(cand.id)
            ok, lat, res, err = execute_agent_capability(
                cand,
                "appointment.book",
                {
                    "service": service,
                    "slot": slot,
                    "customer_name": customer_name,
                    "contact": contact,
                },
            )
            registry.record_invocation(cand.id, ok, lat, was_probe=is_probe)
            if is_probe and ok:
                recovered_apt.append(cand.id)
            if not ok and isinstance(err, str) and err.startswith("Schema validation rejected:"):
                schema_rejections_apt.append({"agent_id": cand.id, "reason": err})

            steps.append(
                RunStep(
                    step=step_num,
                    agent_id=cand.id,
                    action="confirm_booking",
                    status="success" if ok else "failed",
                    detail=res if ok else {"error": err, "was_probe": is_probe},
                    latency_ms=lat,
                    timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                )
            )
            step_num += 1
            if ok and res:
                booked_res = res
                break
            last_err = err

        if booked_res:
            final_result = {
                "scenario": "book-appointment",
                "appointment": booked_res,
                "confirmation_code": booked_res["confirmation_code"],
                "half_open_probes": half_open_probes_apt,
                "recovered_agents": recovered_apt,
                "schema_rejections": schema_rejections_apt,
                "summary": f"预约成功！确认码：{booked_res['confirmation_code']}，服务时间：{slot}",
            }
        else:
            final_result = {
                "scenario": "book-appointment",
                "half_open_probes": half_open_probes_apt,
                "recovered_agents": recovered_apt,
                "schema_rejections": schema_rejections_apt,
                "error": last_err or "未找到符合时段与信任要求的商家智能体",
            }

    else:
        steps.append(
            RunStep(
                step=1,
                agent_id="coordinator",
                action="invalid_scenario",
                status="failed",
                detail={"error": f"Unknown scenario: {scenario}"},
                latency_ms=2,
                timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            )
        )
        final_result = {"error": f"Unknown scenario: {scenario}"}

    run = Run(
        run_id=run_id,
        scenario=scenario,
        input=input_data,
        status="completed" if "error" not in final_result else "failed",
        steps=steps,
        result=final_result,
        created_at=now_iso,
    )
    registry.save_run(run)
    return run
