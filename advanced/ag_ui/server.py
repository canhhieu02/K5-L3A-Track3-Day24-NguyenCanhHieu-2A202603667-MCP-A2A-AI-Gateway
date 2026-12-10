"""AG-UI backend: POST /agent takes a RunAgentInput and answers with an SSE event stream.

- forwardedProps = {"action": "investigate", "case_id": "L3A_MOCK_021"}
      -> runs YOUR solve_case through the MCP Evidence Gateway and streams it
- anything else -> follow-up chat on the last user message, answered from the output that this
      threadId produced (kept server-side per thread)

    day24 mock-server --fault-rate 0.05          # terminal 1
    python advanced/ag_ui/server.py --root .      # terminal 2, then open http://127.0.0.1:8766
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from ag_ui.core import BaseEvent, RunAgentInput, RunErrorEvent, RunStartedEvent
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).parent))
from investigation import chat, investigate  # noqa: E402

from student_agent.cases import load_case_set  # noqa: E402
from student_agent.contracts import Contracts  # noqa: E402

APP_PAGE = Path(__file__).with_name("app.html")
DEMO_TRACE = Path("traces") / "agui-trace.jsonl"  # never the graded traces/trace.jsonl

SourceFactory = Callable[[], contextlib.AbstractAsyncContextManager[Any]]


def live_source_factory(root: Path) -> SourceFactory:
    """Connect to the running `day24 mock-server` with the key in .env."""
    from student_agent.config import Settings
    from student_agent.mcp_gateway import connect_gateway

    def factory() -> contextlib.AbstractAsyncContextManager[Any]:
        settings = Settings.load(root)
        return connect_gateway(settings.mcp_endpoint, settings.team_api_key,
                               Contracts(root / "contracts" / "schemas"))
    return factory


def create_app(root: Path, *, solver: Any = None, source_factory: SourceFactory | None = None,
               cases: dict[str, dict[str, Any]] | None = None,
               trace_path: Path | None = None) -> Starlette:
    root = root.resolve()
    trace_path = trace_path or root / DEMO_TRACE
    contracts = Contracts(root / "contracts" / "schemas")
    if solver is None:
        from student_agent.workflow import solve_case as solver
    source_factory = source_factory or live_source_factory(root)
    if cases is None:
        case_set = load_case_set(root)
        cases = {cid: case_set.cases[cid] for cid in case_set.case_ids}
    threads: dict[str, dict[str, Any]] = {}  # thread_id -> last output of that thread
    encoder = EventEncoder()

    async def events_for(run: RunAgentInput) -> AsyncIterator[BaseEvent]:
        props = run.forwarded_props or {}
        if isinstance(props, dict) and props.get("action") == "investigate":
            case_id = props.get("case_id")
            if case_id not in cases:
                yield RunStartedEvent(thread_id=run.thread_id, run_id=run.run_id)
                yield RunErrorEvent(message=f"unknown case_id {case_id!r}", code="BAD_CASE")
                return
            try:
                async with source_factory() as source:
                    async for event in investigate(
                        cases[case_id], source, solver, trace_path, contracts,
                        thread_id=run.thread_id, run_id=run.run_id,
                        on_output=lambda out: threads.__setitem__(run.thread_id, out),
                    ):
                        yield event
            except Exception as exc:  # e.g. mock-server down: still end the stream cleanly
                yield RunErrorEvent(message=f"{type(exc).__name__}: {exc}", code="GATEWAY")
            return
        question = next((m.content for m in reversed(run.messages)
                         if m.role == "user" and isinstance(m.content, str)), "")
        async for event in chat(question, threads.get(run.thread_id),
                                thread_id=run.thread_id, run_id=run.run_id):
            yield event

    async def sse(run: RunAgentInput) -> AsyncIterator[str]:
        sent_error = False
        try:
            async for event in events_for(run):
                yield encoder.encode(event)
                if event.type == "RUN_ERROR":
                    sent_error = True
                    return  # nothing may follow RUN_ERROR
        except Exception as exc:
            if not sent_error:
                yield encoder.encode(RunErrorEvent(message=f"{type(exc).__name__}: {exc}"))

    async def agent(request: Request) -> StreamingResponse | JSONResponse:
        try:
            run = RunAgentInput.model_validate(await request.json())
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        return StreamingResponse(sse(run), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    async def page(_: Request) -> FileResponse:
        return FileResponse(APP_PAGE)

    async def case_list(_: Request) -> JSONResponse:
        return JSONResponse(sorted(cases))

    return Starlette(routes=[Route("/", page), Route("/cases", case_list),
                             Route("/agent", agent, methods=["POST"])])


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="AG-UI demo backend")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    uvicorn.run(create_app(Path(args.root)), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
