"""A minimal MCP Apps *host* for the demo (stand-in for ext-apps `examples/basic-host`).

The browser page (host.html) plays the host role of the MCP Apps protocol: it loads the
`ui://` resource into a sandboxed iframe, answers `ui/initialize`, pushes `tool-input` /
`tool-result`, and forwards the View's `tools/call` requests here. This Python side is the
MCP *client*: it talks to the case-review server in-process with `mcp.Client`.

    python advanced/mcp_apps/demo_host.py --root .      # then open http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).parent))
from case_review_server import UI_URI, build_server  # noqa: E402

HOST_PAGE = Path(__file__).with_name("host.html")


def create_app(root: Path) -> Starlette:
    server = build_server(root)

    async def page(_: Request) -> FileResponse:
        return FileResponse(HOST_PAGE)

    async def tools(_: Request) -> JSONResponse:
        async with Client(server) as client:
            listed = (await client.list_tools()).tools
        return JSONResponse([
            {"name": t.name, "visibility": ((t.meta or {}).get("ui") or {}).get(
                "visibility", ["model", "app"])}
            for t in listed
        ])

    async def resource(_: Request) -> JSONResponse:
        async with Client(server) as client:
            content = (await client.read_resource(UI_URI)).contents[0]
        return JSONResponse({"uri": UI_URI, "mimeType": content.mime_type, "text": content.text})

    async def call(request: Request) -> JSONResponse:
        body: dict[str, Any] = await request.json()
        async with Client(server) as client:
            result = await client.call_tool(body["name"], body.get("arguments") or {})
        return JSONResponse(result.model_dump(mode="json", by_alias=True, exclude_none=True))

    return Starlette(routes=[
        Route("/", page),
        Route("/api/tools", tools),
        Route("/api/resource", resource),
        Route("/api/call", call, methods=["POST"]),
    ])


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Demo MCP Apps host for case-review")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    uvicorn.run(create_app(Path(args.root)), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
