"""In-process tests for the case-review MCP Apps server: `from mcp import Client`.

Run: python -m pytest advanced/mcp_apps -q
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp import Client

sys.path.insert(0, str(Path(__file__).parent))
from case_review_server import UI_URI, build_server  # noqa: E402

LINKED = "ev_MOCK_" + "a" * 32
UNLINKED_REF = "ev_MOCK_" + "b" * 32


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """A tiny repo: one output citing two refs, a trace that consumed only one of them."""
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = {
        "schema_version": "day24-l3a-output-v2", "case_id": "L3A_MOCK_001",
        "assessment": {"primary_issue": "duplicate_charge", "case_status": "action_required",
                       "confidence": 0.95},
        "affected_entities": {"order_ids": ["o1"], "item_ids": [], "seller_ids": [],
                              "payment_references": ["p2"], "shipment_ids": []},
        "root_cause_analysis": {"ranked_causes": [{"cause_code": "DUPLICATE_CAPTURE", "rank": 1}],
                                "responsible_parties": [{"party_type": "payment_provider",
                                                         "party_id": None}]},
        "evidence_refs": [LINKED, UNLINKED_REF],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 10.5,
                                 "refund_lines": [{"reason_code": "DUPLICATE_CAPTURE",
                                                   "amount_brl": 10.5, "entity_id": "p2"}]},
        "resolution_actions": ["REFUND_DUPLICATE_CAPTURE"],
    }
    (tmp_path / "outputs" / "L3A_MOCK_001.json").write_text(json.dumps(output), encoding="utf-8")
    events = [
        {"case_id": "L3A_MOCK_001", "event_type": "case_received", "actor": "coordinator",
         "occurred_at": "2026-12-10T00:00:00Z"},
        {"case_id": "L3A_MOCK_001", "event_type": "task_assigned", "actor": "coordinator",
         "target": "payment-agent", "decision_code": "CHECK_PAYMENTS",
         "occurred_at": "2026-12-10T00:00:01Z"},
        {"case_id": "L3A_MOCK_001", "event_type": "tool_result_consumed",
         "actor": "payment-agent", "tool_name": "get_payments", "evidence_refs": [LINKED],
         "occurred_at": "2026-12-10T00:00:02Z"},
        {"case_id": "L3A_MOCK_002", "event_type": "case_received", "actor": "coordinator",
         "occurred_at": "2026-12-10T00:00:03Z"},  # another case: must be filtered out
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return tmp_path


def run(coro):
    return asyncio.run(coro)


def test_tools_carry_ui_meta(repo: Path) -> None:
    async def scenario():
        async with Client(build_server(repo)) as client:
            return {t.name: t for t in (await client.list_tools()).tools}

    tools = run(scenario())
    assert set(tools) == {"review_case", "flag_case", "list_cases", "list_flagged"}
    assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
    assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
    assert tools["flag_case"].meta["ui"]["resourceUri"] == UI_URI


def test_resource_is_html_with_app_mime(repo: Path) -> None:
    async def scenario():
        async with Client(build_server(repo)) as client:
            return await client.read_resource(UI_URI)

    contents = run(scenario()).contents
    assert contents[0].mime_type == "text/html;profile=mcp-app"
    html = contents[0].text
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "innerHTML" not in html                    # render with textContent only
    assert "event.source !== window.parent" in html   # only trust the host
    assert "<script src=" not in html                 # self-contained, no CDN


def test_review_detects_unlinked_evidence(repo: Path) -> None:
    async def scenario():
        async with Client(build_server(repo)) as client:
            return await client.call_tool("review_case", {"case_id": "L3A_MOCK_001"})

    result = run(scenario())
    assert not result.is_error
    data = result.structured_content
    assert data["unlinked_refs"] == [UNLINKED_REF]
    by_ref = {e["evidence_ref"]: e for e in data["evidence"]}
    assert by_ref[LINKED]["consumed_by"] == ["payment-agent"]
    assert by_ref[UNLINKED_REF]["consumed_by"] == ["unlinked"]
    assert [e["event_type"] for e in data["timeline"]] == [
        "case_received", "task_assigned", "tool_result_consumed"]   # other case filtered
    assert data["recommended_refund_brl"] == 10.5
    text = result.content[0].text                                   # fallback for non-Apps hosts
    assert "duplicate_charge" in text and "unlinked: 1" in text


@pytest.mark.parametrize("bad", ["../secrets", "..\\secrets", "L3A_MOCK_001/../../x", "",
                                 "l3a_mock_001", "L3A_MOCK_999"])
def test_bad_case_id_is_rejected(repo: Path, bad: str) -> None:
    (repo / "secrets.json").write_text('{"token": "x"}', encoding="utf-8")

    async def scenario():
        async with Client(build_server(repo)) as client:
            return await client.call_tool("review_case", {"case_id": bad})

    result = run(scenario())
    assert result.is_error
    assert "token" not in result.content[0].text


def test_flag_case_is_idempotent_and_never_touches_outputs(repo: Path) -> None:
    before = (repo / "outputs" / "L3A_MOCK_001.json").read_bytes()

    async def scenario():
        async with Client(build_server(repo)) as client:
            first = await client.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "REFUND_AMOUNT_DOUBT"})
            second = await client.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "REFUND_AMOUNT_DOUBT"})
            bad = await client.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "not-a-code"})
            listed = await client.call_tool("list_flagged", {})
            review = await client.call_tool("review_case", {"case_id": "L3A_MOCK_001"})
            return first, second, bad, listed, review

    first, second, bad, listed, review = run(scenario())
    assert first.structured_content["status"] == "flagged"
    assert second.structured_content["status"] == "already_flagged"
    assert bad.is_error
    lines = (repo / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert listed.structured_content["count"] == 1
    assert review.structured_content["flags"][0]["reason_code"] == "REFUND_AMOUNT_DOUBT"
    assert (repo / "outputs" / "L3A_MOCK_001.json").read_bytes() == before


def test_list_cases(repo: Path) -> None:
    async def scenario():
        async with Client(build_server(repo)) as client:
            return await client.call_tool("list_cases", {})

    assert run(scenario()).structured_content == {"count": 1, "case_ids": ["L3A_MOCK_001"]}
