"""AG-UI event stream for one investigation, plus the follow-up chat. No HTTP here.

`solve_case` is NOT modified: the gateway and the trace writer it receives are wrapped by
observing layers that push AG-UI events into a queue while still doing the real work.

Event mapping
- every MCP tool call      -> TOOL_CALL_START, TOOL_CALL_ARGS, TOOL_CALL_END, TOOL_CALL_RESULT
                              (result = summary only: evidence_ref, domain, found, attempts)
- task_assigned / handoff  -> STEP_STARTED / STEP_FINISHED (same stepName "<agent>:<task>")
- every trace event        -> STATE_DELTA add /timeline/-
- final output             -> STATE_DELTA replace /output (+ /status) and a TEXT_MESSAGE summary
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.contracts import Contracts
from student_agent.resilience import ResilientGateway, ToolOutcome
from student_agent.trace import TraceWriter

Solver = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]
_DONE = object()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


# ----------------------------------------------------------------------------------------------
# Observing layers
# ----------------------------------------------------------------------------------------------
class CountingSource:
    """Wraps the raw MCP source to count real attempts (so the UI can show retries)."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.attempts: dict[str, int] = {}

    @staticmethod
    def key(tool_name: str, case_id: str, arguments: dict[str, Any]) -> str:
        return json.dumps([tool_name, case_id, arguments], sort_keys=True)

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        k = self.key(tool_name, case_id, arguments)
        self.attempts[k] = self.attempts.get(k, 0) + 1
        return await self._inner.call(tool_name, case_id=case_id, **arguments)


class ObservingGateway:
    """Same call()/try_call() interface as ResilientGateway; emits TOOL_CALL_* events."""

    def __init__(self, inner: ResilientGateway, counter: CountingSource,
                 queue: asyncio.Queue) -> None:
        self._inner = inner
        self._counter = counter
        self._queue = queue
        self.stats = inner.stats

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    def forget_case(self, case_id: str) -> None:
        self._inner.forget_case(case_id)

    async def _open(self, tool_name: str, case_id: str, arguments: dict[str, Any]) -> str:
        call_id = new_id("call")
        await self._queue.put(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        await self._queue.put(ToolCallArgsEvent(
            tool_call_id=call_id, delta=json.dumps({"case_id": case_id, **arguments})))
        await self._queue.put(ToolCallEndEvent(tool_call_id=call_id))
        return call_id

    async def _close(self, call_id: str, tool_name: str, case_id: str,
                     arguments: dict[str, Any], evidence: dict[str, Any] | None,
                     error: str | None) -> None:
        attempts = self._counter.attempts.get(self._counter.key(tool_name, case_id, arguments), 0)
        summary: dict[str, Any] = {"tool": tool_name, "attempts": attempts,
                                   "retries": max(attempts - 1, 0)}
        if evidence is not None:  # summary only: never the customer's full data
            summary.update(evidence_ref=evidence.get("evidence_ref"),
                           domain=evidence.get("domain"),
                           found=bool((evidence.get("data") or {}).get("found", True)))
        else:
            summary["error"] = error
        await self._queue.put(ToolCallResultEvent(message_id=new_id("msg"), tool_call_id=call_id,
                                                  content=json.dumps(summary), role="tool"))
        await self._queue.put(StateDeltaEvent(delta=[
            {"op": "add", "path": "/tool_calls/-", "value": {"id": call_id, **summary}}]))

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        call_id = await self._open(tool_name, case_id, arguments)
        outcome = await self._inner.try_call(tool_name, case_id=case_id, **arguments)
        await self._close(call_id, tool_name, case_id, arguments, outcome.evidence,
                          None if outcome.ok else str(outcome.error_kind))
        return outcome

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        call_id = await self._open(tool_name, case_id, arguments)
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except Exception as exc:
            await self._close(call_id, tool_name, case_id, arguments, None, type(exc).__name__)
            raise
        await self._close(call_id, tool_name, case_id, arguments, evidence, None)
        return evidence


class ObservingTrace:
    """Writes the real trace (to a demo-only file) and mirrors it as STEP_* / STATE_DELTA."""

    def __init__(self, inner: TraceWriter, queue: asyncio.Queue) -> None:
        self._inner = inner
        self._queue = queue
        self._open_steps: dict[str, list[str]] = {}  # agent -> stack of open step names
        self._pending: list[BaseEvent] = []

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)  # validated against the trace schema
        kind, actor = event["event_type"], event["actor"]
        if kind == "task_assigned" and event.get("target"):
            name = f"{event['target']}:{event.get('decision_code') or 'TASK'}"
            self._open_steps.setdefault(event["target"], []).append(name)
            self._put(StepStartedEvent(step_name=name))
        self._put(StateDeltaEvent(delta=[{"op": "add", "path": "/timeline/-", "value": {
            k: event.get(k) for k in ("occurred_at", "actor", "event_type", "target",
                                      "decision_code", "tool_name")}}]))
        if kind == "handoff" and self._open_steps.get(actor):
            self._put(StepFinishedEvent(step_name=self._open_steps[actor].pop()))
        return event

    def close_open_steps(self) -> None:
        """An agent that failed never hands off: still close its step so every START has an END."""
        for stack in self._open_steps.values():
            while stack:
                self._put(StepFinishedEvent(step_name=stack.pop()))

    def _put(self, event: BaseEvent) -> None:
        self._queue.put_nowait(event)


# ----------------------------------------------------------------------------------------------
# Investigation run
# ----------------------------------------------------------------------------------------------
def summarize(output: dict[str, Any]) -> str:
    a = output["assessment"]
    money = output["financial_resolution"]
    parties = ", ".join(p["party_type"] + (f" ({p['party_id']})" if p.get("party_id") else "")
                        for p in output["root_cause_analysis"]["responsible_parties"]) or "không có"
    return (f"Kết luận case {output['case_id']}: {a['primary_issue']} "
            f"({a['case_status']}, confidence {a['confidence']}). "
            f"Đề xuất hoàn {money['recommended_refund_brl']} BRL. "
            f"Bên chịu trách nhiệm: {parties}. "
            f"Dựa trên {len(output['evidence_refs'])} evidence_ref.")


async def stream_text(text: str) -> AsyncIterator[BaseEvent]:
    message_id = new_id("msg")
    yield TextMessageStartEvent(message_id=message_id, role="assistant")
    for sentence in [s for s in text.replace(". ", ".\n").split("\n") if s]:
        yield TextMessageContentEvent(message_id=message_id, delta=sentence + " ")
    yield TextMessageEndEvent(message_id=message_id)


async def investigate(
    case: dict[str, Any], raw_source: Any, solver: Solver, trace_path: Path, contracts: Contracts,
    *, thread_id: str, run_id: str, on_output: Callable[[dict[str, Any]], None] | None = None,
) -> AsyncIterator[BaseEvent]:
    """Yield the full AG-UI event sequence of one investigation. Always ends with
    RUN_FINISHED or RUN_ERROR (and nothing after RUN_ERROR)."""
    yield RunStartedEvent(thread_id=thread_id, run_id=run_id)
    yield StateSnapshotEvent(snapshot={"case_id": case.get("case_id"), "status": "running",
                                       "timeline": [], "tool_calls": [], "output": None})
    queue: asyncio.Queue = asyncio.Queue()
    counter = CountingSource(raw_source)
    gateway = ObservingGateway(ResilientGateway(counter), counter, queue)
    trace = ObservingTrace(TraceWriter(trace_path, contracts), queue)
    cid = case["case_id"]

    async def work() -> dict[str, Any]:
        trace.emit(case_id=cid, event_type="case_received", actor="coordinator")
        output = await solver(case, gateway, trace)
        trace.emit(case_id=cid, event_type="case_finalized", actor="coordinator")
        return output

    task = asyncio.create_task(work())
    task.add_done_callback(lambda _: queue.put_nowait(_DONE))
    try:
        while True:
            item = await queue.get()
            if item is _DONE:
                break
            yield item
        while not queue.empty():  # events queued just before the sentinel
            item = queue.get_nowait()
            if item is not _DONE:
                yield item
        trace.close_open_steps()
        while not queue.empty():
            yield queue.get_nowait()
        try:
            output = task.result()
        except Exception as exc:  # includes NotImplementedError from an unfinished solver
            yield RunErrorEvent(message=f"{type(exc).__name__}: {exc}", code="SOLVER_FAILED")
            return
        if on_output:
            on_output(output)
        yield StateDeltaEvent(delta=[{"op": "replace", "path": "/output", "value": output},
                                     {"op": "replace", "path": "/status", "value": "done"}])
        async for event in stream_text(summarize(output)):
            yield event
        yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
    finally:
        if not task.done():  # client went away mid-run: stop the investigation
            task.cancel()


# ----------------------------------------------------------------------------------------------
# Follow-up chat: answers ONLY from the output already produced in this thread (rules, no LLM)
# ----------------------------------------------------------------------------------------------
def answer(question: str, output: dict[str, Any] | None) -> str:
    if not output:
        return "Thread này chưa có kết quả điều tra. Hãy chạy điều tra một case trước."
    q = question.lower()
    a = output["assessment"]
    money = output["financial_resolution"]
    rca = output["root_cause_analysis"]
    if any(w in q for w in ("hoàn", "refund", "bao nhiêu", "tiền", "how much")):
        lines = "; ".join(f"{x['reason_code']} {x['amount_brl']} BRL cho {x['entity_id']}"
                          for x in money["refund_lines"]) or "không có dòng hoàn nào"
        return f"Đề xuất hoàn {money['recommended_refund_brl']} BRL. Chi tiết: {lines}."
    if any(w in q for w in ("trách nhiệm", "responsible", "ai ", "lỗi của", "who")):
        parties = ", ".join(p["party_type"] + (f" ({p['party_id']})" if p.get("party_id") else "")
                            for p in rca["responsible_parties"])
        return f"Bên chịu trách nhiệm: {parties or 'không có bên nào (không cần hành động)'}."
    if any(w in q for w in ("bằng chứng", "evidence", "chứng cứ", "ref")):
        refs = ", ".join(output["evidence_refs"]) or "không có"
        return f"Kết luận dựa trên {len(output['evidence_refs'])} evidence_ref: {refs}."
    if any(w in q for w in ("xung đột", "conflict", "lệch")):
        conflicts = output["data_conflicts"]
        if not conflicts:
            return "Không có xung đột nguồn dữ liệu trong case này."
        return "Xung đột: " + "; ".join(
            f"{c['field']} giữa {', '.join(c['sources'])}, chọn {c['selected_source']} "
            f"({c['resolution_code']})" for c in conflicts) + "."
    if any(w in q for w in ("vì sao", "tại sao", "why", "nguyên nhân", "kết luận", "vấn đề")):
        causes = ", ".join(c["cause_code"] for c in rca["ranked_causes"])
        return (f"Vấn đề chính: {a['primary_issue']} ({a['case_status']}, confidence "
                f"{a['confidence']}). Nguyên nhân: {causes}. Hành động: "
                f"{', '.join(output['resolution_actions']) or 'không có'}.")
    return (summarize(output)
            + " Bạn có thể hỏi: hoàn bao nhiêu, ai chịu trách nhiệm, bằng chứng nào, vì sao.")


async def chat(question: str, output: dict[str, Any] | None, *, thread_id: str,
               run_id: str) -> AsyncIterator[BaseEvent]:
    yield RunStartedEvent(thread_id=thread_id, run_id=run_id)
    async for event in stream_text(answer(question, output)):
        yield event
    yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
