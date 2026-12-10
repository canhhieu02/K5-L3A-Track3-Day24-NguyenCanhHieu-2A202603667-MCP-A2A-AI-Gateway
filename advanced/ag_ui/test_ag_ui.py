"""AG-UI tests on a mock evidence source with the REAL solve_case (no network, no MCP server).

Run: python -m pytest advanced/ag_ui -q
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from server import create_app  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
CASE = {
    "case_id": "L3A_MOCK_013", "channel": "chat", "received_at": "2018-01-15T20:35:28Z",
    "customer_id": "c1", "referenced_order_ids": ["o1"],
    "customer_message": "I see the same charge twice for order o1.",
}
WORLD = {
    "get_order": {"order_id": "o1", "order_status": "delivered"},
    "get_payments": {"order_id": "o1", "found": True, "payments": [
        {"payment_reference": "pay_a", "authorization_id": "auth_1", "payment_value": 50.0,
         "status": "captured"},
        {"payment_reference": "pay_b", "authorization_id": "auth_1", "payment_value": 50.0,
         "status": "captured"}]},
    "get_order_items": {"order_id": "o1", "found": True, "items": [
        {"item_id": "o1#1", "seller_id": "s1", "price": 40.0, "freight_value": 10.0,
         "shipping_limit_date": "2018-01-04 02:29:25"}]},
    "get_policy": {"topic": "payments", "duplicate_capture": "refund the duplicate"},
}
REQUIRED_TIMELINE = {"case_received", "task_assigned", "handoff", "verification_completed",
                     "case_finalized"}


class FakeSource:
    """Mock evidence source: canned data, a unique ref per call, optional 503 on first try."""

    def __init__(self, fail_first: set[str] | None = None) -> None:
        self.calls = 0
        self.fail_first = set(fail_first or ())

    async def list_tools(self) -> list[str]:
        return sorted(WORLD)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        self.calls += 1
        if tool_name in self.fail_first:
            self.fail_first.discard(tool_name)
            raise RuntimeError("503 service unavailable, try again")
        return {"schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": f"ev_TEST_{self.calls:024d}",
                "domain": tool_name.removeprefix("get_"),
                "data": copy.deepcopy(WORLD[tool_name])}


def make_app(tmp_path: Path, solver: Any = None, source: FakeSource | None = None):
    src = source or FakeSource()

    @contextlib.asynccontextmanager
    async def factory():
        yield src

    return create_app(REPO, solver=solver, source_factory=factory,
                      cases={CASE["case_id"]: CASE}, trace_path=tmp_path / "agui-trace.jsonl")


async def post(app, body: dict[str, Any]) -> list[dict[str, Any]]:
    """Drive the ASGI app directly and parse the SSE body into events."""
    raw = json.dumps(body).encode()
    sent = False
    chunks: list[bytes] = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await asyncio.sleep(3600)

    async def send(message):
        if message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    scope = {"type": "http", "method": "POST", "path": "/agent", "raw_path": b"/agent",
             "headers": [(b"content-type", b"application/json")], "query_string": b"",
             "http_version": "1.1", "scheme": "http", "server": ("test", 80),
             "client": ("test", 1), "root_path": ""}
    await app(scope, receive, send)
    text = b"".join(chunks).decode()
    return [json.loads(block[len("data: "):]) for block in text.split("\n\n")
            if block.startswith("data: ")]


def run_input(thread: str, *, case_id: str | None = None, question: str | None = None) -> dict:
    body: dict[str, Any] = {"threadId": thread, "runId": f"run_{thread}_{question or 'inv'}",
                            "state": {}, "messages": [], "tools": [], "context": [],
                            "forwardedProps": {}}
    if case_id:
        body["forwardedProps"] = {"action": "investigate", "case_id": case_id}
    if question:
        body["messages"] = [{"id": "m1", "role": "user", "content": question}]
    return body


def check_ordering(events: list[dict[str, Any]]) -> None:
    """The AG-UI ordering rules from the assignment."""
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    assert types[-1] in ("RUN_FINISHED", "RUN_ERROR")
    assert types.count("RUN_FINISHED") + types.count("RUN_ERROR") == 1
    if "RUN_ERROR" in types:
        assert types.index("RUN_ERROR") == len(types) - 1   # nothing after RUN_ERROR
    messages: dict[str, list[str]] = {}
    tools: dict[str, list[str]] = {}
    open_steps: list[str] = []
    for e in events:
        if e["type"].startswith("TEXT_MESSAGE_"):
            messages.setdefault(e["messageId"], []).append(e["type"])
        if e["type"].startswith("TOOL_CALL_"):
            tools.setdefault(e["toolCallId"], []).append(e["type"])
        if e["type"] == "STEP_STARTED":
            open_steps.append(e["stepName"])
        if e["type"] == "STEP_FINISHED":
            assert e["stepName"] in open_steps
            open_steps.remove(e["stepName"])
    assert not open_steps, f"steps never finished: {open_steps}"
    for seq in messages.values():
        assert seq[0] == "TEXT_MESSAGE_START" and seq[-1] == "TEXT_MESSAGE_END"
        assert set(seq[1:-1]) == {"TEXT_MESSAGE_CONTENT"} and len(seq) >= 3
    for seq in tools.values():
        assert seq == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]


def apply_patch(state: dict[str, Any], ops: list[dict[str, Any]]) -> None:
    for op in ops:
        parts = op["path"].lstrip("/").split("/")
        target = state
        for part in parts[:-1]:
            target = target[int(part)] if isinstance(target, list) else target[part]
        last = parts[-1]
        if op["op"] == "add" and isinstance(target, list):
            target.append(op["value"]) if last == "-" else target.insert(int(last), op["value"])
        elif op["op"] in ("add", "replace"):
            target[last] = op["value"]
        elif op["op"] == "remove":
            del target[last]


def test_investigation_follows_ordering_rules(tmp_path: Path) -> None:
    source = FakeSource(fail_first={"get_payments"})          # one retry, still completes
    app = make_app(tmp_path, source=source)
    events = asyncio.run(post(app, run_input("t1", case_id="L3A_MOCK_013")))
    check_ordering(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    results = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert {r["tool"] for r in results} == {
        "get_order", "get_payments", "get_order_items", "get_policy"}
    assert next(r for r in results if r["tool"] == "get_payments")["retries"] == 1
    assert all(set(r) <= {"tool", "attempts", "retries", "evidence_ref", "domain", "found", "error"}
               for r in results)                              # summary only, no customer data


def test_state_snapshot_plus_deltas_rebuilds_the_result(tmp_path: Path) -> None:
    events = asyncio.run(post(make_app(tmp_path), run_input("t2", case_id="L3A_MOCK_013")))
    state: dict[str, Any] = {}
    for e in events:
        if e["type"] == "STATE_SNAPSHOT":
            state = copy.deepcopy(e["snapshot"])
        elif e["type"] == "STATE_DELTA":
            apply_patch(state, e["delta"])
    assert state["status"] == "done"
    assert state["output"]["case_id"] == "L3A_MOCK_013"
    assert state["output"]["assessment"]["primary_issue"] == "duplicate_charge"
    assert {t["event_type"] for t in state["timeline"]} >= REQUIRED_TIMELINE


def test_follow_up_question_is_answered_from_the_output(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    async def scenario():
        await post(app, run_input("t3", case_id="L3A_MOCK_013"))
        same = await post(app, run_input("t3", question="hoàn bao nhiêu?"))
        who = await post(app, run_input("t3", question="ai chịu trách nhiệm?"))
        other = await post(app, run_input("other-thread", question="hoàn bao nhiêu?"))
        return same, who, other

    same, who, other = asyncio.run(scenario())
    for events in (same, who, other):
        check_ordering(events)
    def text(evs: list[dict[str, Any]]) -> str:
        return "".join(e["delta"] for e in evs if e["type"] == "TEXT_MESSAGE_CONTENT")

    assert "50.0 BRL" in text(same) and "pay_b" in text(same)   # the duplicate capture
    assert "payment_provider" in text(who)
    assert "chưa có kết quả" in text(other)                      # no output in that thread


@pytest.mark.parametrize("error", [NotImplementedError("Implement the L3A workflow"),
                                   RuntimeError("boom")])
def test_failing_solver_ends_with_run_error(tmp_path: Path, error: Exception) -> None:
    async def broken(case, gateway, trace):
        await gateway.try_call("get_order", case_id=case["case_id"], order_id="o1")
        trace.emit(case_id=case["case_id"], event_type="task_assigned", actor="coordinator",
                   target="payment-agent", decision_code="CHECK_PAYMENTS")
        raise error

    events = asyncio.run(post(make_app(tmp_path, solver=broken),
                              run_input("t4", case_id="L3A_MOCK_013")))
    check_ordering(events)
    assert events[-1]["type"] == "RUN_ERROR"
    assert type(error).__name__ in events[-1]["message"]


def test_unknown_case_is_a_run_error(tmp_path: Path) -> None:
    events = asyncio.run(post(make_app(tmp_path), run_input("t5", case_id="../etc")))
    check_ordering(events)
    assert events[-1]["type"] == "RUN_ERROR"
