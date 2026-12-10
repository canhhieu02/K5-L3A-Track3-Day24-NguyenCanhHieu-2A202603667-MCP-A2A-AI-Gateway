"""L3A multi-agent workflow: coordinator -> specialist agents -> verifier.

Every fact comes from the MCP Evidence Gateway; the customer's message is only used to decide
which specialists to ask. Rules come from ``get_policy``. Nothing is guessed: when evidence is
missing the case is downgraded to ``insufficient_evidence`` / ``needs_investigation``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

MONEY_TOLERANCE = 0.01  # BRL: two amounts closer than this are equal


class MissingEvidence(Exception):
    """A specialist could not obtain a tool result it needs (after the gateway's retries)."""


# --------------------------------------------------------------------------------------------
# Case context: one per case, so evidence can never leak between cases.
# --------------------------------------------------------------------------------------------
@dataclass
class CaseContext:
    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    received: list[str] = field(default_factory=list)  # every ref received in this case

    @property
    def cid(self) -> str:
        return self.case["case_id"]

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code)

    async def fetch(self, agent: str, tool: str, **args: str) -> dict[str, Any]:
        """Call one MCP tool for this case and record that ``agent`` consumed the evidence."""
        outcome = await self.gateway.try_call(tool, case_id=self.cid, **args)
        if not outcome.ok or outcome.evidence is None:
            raise MissingEvidence(f"{tool}:{outcome.error_kind}")
        evidence = outcome.evidence
        ref = evidence["evidence_ref"]
        self.received.append(ref)
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[ref])
        return evidence


def _found(evidence: dict[str, Any]) -> bool:
    return bool(evidence["data"].get("found", True))


def _money(value: float) -> float:
    return round(float(value) + 0.0, 2)


def _dt(value: str | None) -> datetime | None:
    """Parse '2018-08-27 18:06:38' or '2018-07-21T10:32:58Z' as a naive datetime."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


# --------------------------------------------------------------------------------------------
# Coordinator helper: read the complaint (rules only, no LLM) to decide whom to ask.
# --------------------------------------------------------------------------------------------
CLAIM_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("NOT_RECEIVED", re.compile(r"never received")),
    ("LATE_DELIVERY", re.compile(r"\blate\b|promised date|after the promised")),
    ("REFUND_STATUS", re.compile(r"haven'?t received my refund|where is the refund|refund status")),
    ("UNAVAILABLE", re.compile(r"out of stock|unavailable")),
    ("CANCELED_CHARGED", re.compile(r"cancel")),
    ("PAYMENT", re.compile(
        r"charged twice|same charge|double charge|more than one charge|charged more|"
        r"does not match|wrong with the payment|several payments")),
]


def classify_claim(message: str) -> str:
    text = message.lower()
    for code, pattern in CLAIM_PATTERNS:
        if pattern.search(text):
            return code
    return "GENERAL"


# --------------------------------------------------------------------------------------------
# Decision: what the specialists concluded, before it becomes an output.
# --------------------------------------------------------------------------------------------
@dataclass
class Decision:
    primary_issue: str
    case_status: str
    confidence: float
    causes: list[str]
    parties: list[tuple[str, str | None]]
    refs: list[str]
    refund_lines: list[dict[str, Any]] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    order_ids: list[str] = field(default_factory=list)
    item_ids: list[str] = field(default_factory=list)
    seller_ids: list[str] = field(default_factory=list)
    payment_refs: list[str] = field(default_factory=list)
    shipment_ids: list[str] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)


def insufficient(refs: list[str], cause: str, order_ids: list[str] | None = None) -> Decision:
    return Decision("insufficient_evidence", "needs_investigation", 0.3, [cause],
                    [("unknown", None)], refs, actions=["ESCALATE_TO_MANUAL_REVIEW"],
                    order_ids=order_ids or [])


# --------------------------------------------------------------------------------------------
# Specialist agents. Each one only calls the tools of its own domain.
# --------------------------------------------------------------------------------------------
async def order_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order = await ctx.fetch("order-agent", "get_order", order_id=order_id)
    ctx.handoff("order-agent", "ORDER_FOUND" if _found(order) else "ORDER_NOT_FOUND")
    return order


async def items_lookup(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("order-agent", "LOOKUP_ITEMS")
    items = await ctx.fetch("order-agent", "get_order_items", order_id=order_id)
    ctx.handoff("order-agent", f"ITEMS_{len(items['data'].get('items') or [])}")
    return items


def _captures(payments: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in payments["data"].get("payments") or [] if p.get("status") == "captured"]


def _goods_total(items: dict[str, Any]) -> float:
    return _money(sum(i["price"] + i["freight_value"] for i in items["data"].get("items") or []))


async def payment_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    payments = await ctx.fetch("payment-agent", "get_payments", order_id=order_id)
    ctx.handoff("payment-agent", f"CAPTURES_{len(_captures(payments))}")
    return payments


async def refund_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    refunds = await ctx.fetch("refund-agent", "get_refunds", order_id=order_id)
    ctx.handoff("refund-agent", f"REFUNDS_{len(refunds['data'].get('refunds') or [])}")
    return refunds


async def shipment_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("shipment-agent", "CHECK_SHIPMENT")
    shipment = await ctx.fetch("shipment-agent", "get_shipment", order_id=order_id)
    code = (shipment["data"].get("status") or "UNKNOWN").upper() if _found(shipment) else "NONE"
    ctx.handoff("shipment-agent", f"SHIPMENT_{code}")
    return shipment


async def policy_agent(ctx: CaseContext, topic: str) -> dict[str, Any]:
    ctx.assign("policy-agent", f"POLICY_{topic.upper()}")
    policy = await ctx.fetch("policy-agent", "get_policy", topic=topic)
    ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor="policy-agent",
                   decision_code=f"APPLY_{topic.upper()}", evidence_refs=[policy["evidence_ref"]])
    ctx.handoff("policy-agent", f"POLICY_{topic.upper()}_LOADED")
    return policy


# --------------------------------------------------------------------------------------------
# Business rules (deterministic, from the policy texts).
# --------------------------------------------------------------------------------------------
async def decide_paid_but_not_delivered(
    ctx: CaseContext, order: dict[str, Any], order_id: str
) -> Decision:
    """Order canceled or unavailable after the customer paid (policy topic ``refund``)."""
    status = order["data"]["order_status"]
    payments = await payment_agent(ctx, order_id)
    captures = _captures(payments)
    refs = [order["evidence_ref"], payments["evidence_ref"]]
    pay_refs = [p["payment_reference"] for p in captures]
    issue = "unavailable_order_paid" if status == "unavailable" else "canceled_order_paid"
    items: dict[str, Any] | None = None
    if issue == "unavailable_order_paid":
        items = await items_lookup(ctx, order_id)  # usually items: [] -> still citable evidence
        refs.append(items["evidence_ref"])
    paid = _money(sum(p["payment_value"] for p in captures))
    if paid <= MONEY_TOLERANCE:
        return Decision("unsupported_claim", "no_action", 0.8, ["NO_CAPTURED_PAYMENT"], [],
                        refs, actions=["NOTIFY_CUSTOMER_NO_CHARGE_FOUND"], order_ids=[order_id])
    policy = await policy_agent(ctx, "refund")
    refs.append(policy["evidence_ref"])
    line_entity = policy["data"].get("refund_line_entity", "order_id")
    entity = order_id if line_entity == "order_id" else None
    cause = ("ITEM_UNAVAILABLE_PAYMENT_CAPTURED" if issue == "unavailable_order_paid"
             else "ORDER_CANCELED_PAYMENT_CAPTURED")
    return Decision(
        issue, "action_required", 0.95, [cause], [("platform", None)], refs,
        refund_lines=[{"reason_code": cause, "amount_brl": paid, "entity_id": entity}],
        actions=["REFUND_FULL_CAPTURED_AMOUNT"], order_ids=[order_id],
        item_ids=[i["item_id"] for i in (items or {"data": {}})["data"].get("items") or []],
        payment_refs=pay_refs,
    )


async def decide_payment(ctx: CaseContext, order: dict[str, Any], order_id: str) -> Decision:
    """Several captures / overcharge (policy topic ``payments``)."""
    payments = await payment_agent(ctx, order_id)
    items = await items_lookup(ctx, order_id)
    captures = _captures(payments)
    goods = _goods_total(items)
    paid = _money(sum(p["payment_value"] for p in captures))
    refs = [payments["evidence_ref"], items["evidence_ref"]]
    policy = await policy_agent(ctx, "payments")
    refs.append(policy["evidence_ref"])
    entities = {
        "order_ids": [order_id],
        "item_ids": [i["item_id"] for i in items["data"].get("items") or []],
        "payment_refs": [p["payment_reference"] for p in captures],
    }

    # Duplicate: same authorization_id AND same amount captured more than once.
    seen: dict[tuple[str, float], str] = {}
    duplicates: list[dict[str, Any]] = []
    for capture in captures:
        key = (capture["authorization_id"], _money(capture["payment_value"]))
        if key in seen:
            duplicates.append(capture)
        else:
            seen[key] = capture["payment_reference"]
    if duplicates:
        lines = [{"reason_code": "DUPLICATE_CAPTURE", "amount_brl": _money(d["payment_value"]),
                  "entity_id": d["payment_reference"]} for d in duplicates]
        return Decision("duplicate_charge", "action_required", 0.95, ["DUPLICATE_CAPTURE"],
                        [("payment_provider", None)], refs, refund_lines=lines,
                        actions=["REFUND_DUPLICATE_CAPTURE"], **entities)
    if paid > goods + MONEY_TOLERANCE:
        entity = captures[0]["payment_reference"] if len(captures) == 1 else order_id
        return Decision("payment_mismatch", "action_required", 0.95,
                        ["OVERCHARGE_ABOVE_ORDER_TOTAL"], [("platform", None)], refs,
                        refund_lines=[{"reason_code": "OVERCHARGE_DIFFERENCE",
                                       "amount_brl": _money(paid - goods), "entity_id": entity}],
                        actions=["REFUND_OVERCHARGE_DIFFERENCE"], **entities)
    if len(captures) > 1 and abs(paid - goods) <= MONEY_TOLERANCE:
        return Decision("valid_split_payment", "no_action", 0.9, ["VALID_SPLIT_PAYMENT"], [],
                        refs, actions=["NOTIFY_CUSTOMER_SPLIT_PAYMENT"], **entities)
    return Decision("unsupported_claim", "no_action", 0.85, ["PAYMENT_MATCHES_ORDER_TOTAL"], [],
                    refs, actions=["NOTIFY_CUSTOMER_PAYMENT_CORRECT"], **entities)


async def decide_refund(
    ctx: CaseContext, refunds: dict[str, Any], order_id: str
) -> Decision:
    """A refund already exists: is it still within the SLA, or did the provider fail it?"""
    records = sorted(refunds["data"].get("refunds") or [], key=lambda r: r["requested_at"])
    refund = records[-1]  # the latest refund attempt decides the current state
    policy = await policy_agent(ctx, "refund_sla")
    refs = [refunds["evidence_ref"], policy["evidence_ref"]]
    entities = {"order_ids": [order_id], "payment_refs": [refund["payment_reference"]]}
    status = refund["status"]
    if status == "failed":
        reason = re.sub(r"[^A-Z0-9_]", "_", str(refund.get("failure_reason") or "UNKNOWN").upper())
        return Decision(
            "refund_failed", "action_required", 0.95,
            ["REFUND_FAILED_AT_PROVIDER", f"PROVIDER_{reason}"[:80]],
            [("payment_provider", None)], refs,
            refund_lines=[{"reason_code": "REISSUE_FAILED_REFUND",
                           "amount_brl": _money(refund["amount"]),
                           "entity_id": refund["refund_id"]}],
            actions=["REISSUE_REFUND"], **entities)
    if status == "pending":
        received = _dt(ctx.case.get("received_at"))
        deadline = _dt(refund.get("expected_by"))
        if received and deadline and received <= deadline:
            return Decision("refund_pending", "no_action", 0.9, ["REFUND_WITHIN_SLA"], [], refs,
                            actions=["NOTIFY_CUSTOMER_REFUND_ETA"], **entities)
        # ⚠️ Not in the policy text: a pending refund past its SLA goes to a human.
        return Decision("refund_pending", "needs_investigation", 0.5,
                        ["REFUND_PENDING_PAST_SLA"], [("payment_provider", None)], refs,
                        actions=["ESCALATE_OVERDUE_REFUND"], **entities)
    return Decision("unsupported_claim", "no_action", 0.7, [f"REFUND_{status.upper()}"[:80]], [],
                    refs, actions=["NOTIFY_CUSTOMER_REFUND_STATUS"], **entities)


async def resolve_source_conflict(
    ctx: CaseContext, field_name: str, order_value: str | None, shipment_value: str | None,
    refs: list[str], conflicts: list[dict[str, Any]],
) -> datetime | None:
    """Two sources disagree: ask policy ``data_sources`` which one to trust, and record it."""
    o, s = _dt(order_value), _dt(shipment_value)
    if o is None or s is None or o == s:
        return s or o
    policy = await policy_agent(ctx, "data_sources")
    refs.append(policy["evidence_ref"])
    rule = " ".join(str(v) for v in policy["data"].values()).lower()
    trust_shipment = "shipment" in rule or "carrier" in rule
    conflicts.append({
        "field": field_name,
        "sources": ["order", "shipment"],
        "selected_source": "shipment" if trust_shipment else "order",
        "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE" if trust_shipment
        else "ORDER_RECORD_AUTHORITATIVE",
    })
    return s if trust_shipment else o


async def decide_delivery(
    ctx: CaseContext, order: dict[str, Any], order_id: str, claim: str
) -> Decision:
    """Late delivery / not received (policy topics ``late_delivery`` and ``data_sources``)."""
    shipment = await shipment_agent(ctx, order_id)
    refs = [order["evidence_ref"], shipment["evidence_ref"]]
    if not _found(shipment):
        return insufficient(refs, "SHIPMENT_NOT_FOUND", [order_id])
    o, s = order["data"], shipment["data"]
    conflicts: list[dict[str, Any]] = []
    delivered = await resolve_source_conflict(
        ctx, "delivered_at", o.get("order_delivered_customer_date"), s.get("delivered_at"),
        refs, conflicts)
    estimate = _dt(o.get("order_estimated_delivery_date")) or _dt(s.get("estimated_delivery_date"))
    policy = await policy_agent(ctx, "late_delivery")
    refs.append(policy["evidence_ref"])
    base = {"order_ids": [order_id], "shipment_ids": [s["shipment_id"]], "conflicts": conflicts}
    confidence_cut = 0.05 if conflicts else 0.0  # two sources disagreed: a bit less sure

    if delivered is None or estimate is None:
        return Decision("insufficient_evidence", "needs_investigation", 0.3,
                        ["DELIVERY_DATE_UNKNOWN"], [("unknown", None)], refs,
                        actions=["ESCALATE_TO_MANUAL_REVIEW"], **base)
    late = delivered.date() > estimate.date()  # calendar days, not hours (policy definition)
    if not late:
        cause = "DELIVERY_CONFIRMED_BY_CARRIER" if claim == "NOT_RECEIVED" else "DELIVERED_ON_TIME"
        return Decision("unsupported_claim", "no_action", 0.9 - confidence_cut, [cause], [], refs,
                        actions=["NOTIFY_CUSTOMER_DELIVERY_RECORD"], **base)

    items = await items_lookup(ctx, order_id)
    refs.append(items["evidence_ref"])
    item_rows = items["data"].get("items") or []
    limits = [_dt(i["shipping_limit_date"]) for i in item_rows if i.get("shipping_limit_date")]
    handed = _dt(s.get("handed_to_carrier_at"))
    freight = _money(sum(i["freight_value"] for i in item_rows))
    lines = [{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND", "amount_brl": freight,
              "entity_id": order_id}]
    item_ids = [i["item_id"] for i in item_rows]
    if not limits or handed is None:
        return Decision("insufficient_evidence", "needs_investigation", 0.3,
                        ["HANDOFF_TIME_UNKNOWN"], [("unknown", None)], refs,
                        actions=["ESCALATE_TO_MANUAL_REVIEW"], item_ids=item_ids, **base)
    # Date AND time: handed over after the latest shipping_limit_date -> seller's fault.
    if handed > max(limits):
        sellers = list(dict.fromkeys(i["seller_id"] for i in item_rows))
        return Decision("late_delivery_seller", "action_required", 0.95 - confidence_cut,
                        ["SELLER_LATE_HANDOFF_TO_CARRIER"],
                        [("seller", sid) for sid in sellers], refs, refund_lines=lines,
                        actions=["REFUND_FREIGHT"], item_ids=item_ids, seller_ids=sellers,
                        **base)
    return Decision("late_delivery_logistics", "action_required", 0.95 - confidence_cut,
                    ["CARRIER_TRANSIT_DELAY"],
                    [("logistics_provider", s.get("carrier_id"))], refs, refund_lines=lines,
                    actions=["REFUND_FREIGHT"], item_ids=item_ids, **base)


# --------------------------------------------------------------------------------------------
# Output assembly + verifier.
# --------------------------------------------------------------------------------------------
def build_output(cid: str, d: Decision) -> dict[str, Any]:
    refund = _money(sum(line["amount_brl"] for line in d.refund_lines))
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": cid,
        "assessment": {"primary_issue": d.primary_issue, "case_status": d.case_status,
                       "confidence": round(d.confidence, 2)},
        "affected_entities": {
            "order_ids": list(dict.fromkeys(d.order_ids)),
            "item_ids": list(dict.fromkeys(d.item_ids)),
            "seller_ids": list(dict.fromkeys(d.seller_ids)),
            "payment_references": list(dict.fromkeys(d.payment_refs)),
            "shipment_ids": list(dict.fromkeys(d.shipment_ids)),
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": c, "rank": i} for i, c in enumerate(d.causes, 1)],
            "responsible_parties": [{"party_type": t, "party_id": p} for t, p in d.parties],
        },
        "evidence_refs": list(dict.fromkeys(d.refs)),
        "data_conflicts": d.conflicts,
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": refund,
                                 "refund_lines": d.refund_lines},
        "resolution_actions": list(dict.fromkeys(d.actions)),
    }


def verifier(ctx: CaseContext, output: dict[str, Any]) -> dict[str, Any]:
    """Cross-check the draft. Never 'fixes' a draft: a failed check downgrades it."""
    assessment = output["assessment"]
    money = output["financial_resolution"]
    problems: list[str] = []
    if _money(sum(x["amount_brl"] for x in money["refund_lines"])) != _money(
            money["recommended_refund_brl"]):
        problems.append("REFUND_LINES_SUM_MISMATCH")
    if assessment["case_status"] == "no_action" and money["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if not output["evidence_refs"]:
        problems.append("NO_EVIDENCE_CITED")
    if not set(output["evidence_refs"]) <= set(ctx.received):
        problems.append("REF_NOT_RECEIVED_IN_CASE")
    if assessment["primary_issue"] == "insufficient_evidence" and (
            money["recommended_refund_brl"] > 0 or assessment["confidence"] > 0.5):
        problems.append("INSUFFICIENT_EVIDENCE_NOT_LOW")
    if not 0.0 <= assessment["confidence"] <= 1.0:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    if problems:
        assessment["case_status"] = "needs_investigation"
        assessment["confidence"] = min(assessment["confidence"], 0.3)
    ctx.trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
                   decision_code="PASS" if not problems else problems[0][:80],
                   evidence_refs=output["evidence_refs"][:20],
                   attributes={"checks_failed": len(problems)})
    return output


# --------------------------------------------------------------------------------------------
# Coordinator.
# --------------------------------------------------------------------------------------------
async def coordinate(ctx: CaseContext) -> Decision:
    order_ids = ctx.case.get("referenced_order_ids") or []
    if not order_ids:
        return insufficient([], "NO_ORDER_REFERENCED")
    order_id = order_ids[0]
    claim = classify_claim(ctx.case.get("customer_message", ""))

    order = await order_agent(ctx, order_id)
    if not _found(order):  # evidence of absence: cite it, conclude nothing else
        return insufficient([order["evidence_ref"]], "ORDER_NOT_FOUND", [order_id])

    status = order["data"].get("order_status")
    if status in ("canceled", "unavailable") or claim == "REFUND_STATUS":
        # A refund already started outranks "paid but not delivered".
        refunds = await refund_agent(ctx, order_id)
        if refunds["data"].get("refunds"):
            return await decide_refund(ctx, refunds, order_id)
        if status in ("canceled", "unavailable"):
            return await decide_paid_but_not_delivered(ctx, order, order_id)
        return Decision("unsupported_claim", "no_action", 0.8, ["NO_REFUND_ON_RECORD"], [],
                        [order["evidence_ref"], refunds["evidence_ref"]],
                        actions=["NOTIFY_CUSTOMER_NO_REFUND_DUE"], order_ids=[order_id])
    if claim == "PAYMENT":
        return await decide_payment(ctx, order, order_id)
    if claim in ("LATE_DELIVERY", "NOT_RECEIVED"):
        return await decide_delivery(ctx, order, order_id, claim)
    # GENERAL complaint about an existing order: look for a payment anomaly, then delivery.
    decision = await decide_payment(ctx, order, order_id)
    if decision.primary_issue != "unsupported_claim":
        return decision
    return await decide_delivery(ctx, order, order_id, claim)


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    ctx = CaseContext(case, gateway, trace)
    try:
        decision = await coordinate(ctx)
    except MissingEvidence as exc:
        # A source stayed down after retries: downgrade, keep only evidence really received.
        cause = "TOOL_UNAVAILABLE_" + re.sub(r"[^A-Z0-9_]", "_", str(exc).upper())
        decision = insufficient(list(ctx.received), cause[:80])
        decision.confidence = 0.2
    return verifier(ctx, build_output(ctx.cid, decision))
