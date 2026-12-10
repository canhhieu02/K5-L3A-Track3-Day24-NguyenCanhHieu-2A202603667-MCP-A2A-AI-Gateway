"""`case-review`: an MCP Apps server for a human to review agent results before submission.

It only READS ``outputs/`` and ``traces/`` (never the Evidence Gateway, never creates or edits an
``ev_...`` ref). The only thing it writes is ``review/flags.jsonl``.

Tools
- ``review_case(case_id)``      model-visible, bound to the UI ``ui://case-review/review.html``
- ``flag_case(case_id, reason)``  app-only (``_meta.ui.visibility = ["app"]``), idempotent
- ``list_cases()`` / ``list_flagged()``  plain tools for the model
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
UNLINKED = "unlinked"
HTML_PATH = Path(__file__).with_name("review.html")


class CaseStore:
    """Read-only view of one repository's ``outputs/`` + ``traces/``, plus the flag file."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.outputs = self.root / "outputs"
        self.trace_path = self.root / "traces" / "trace.jsonl"
        self.flags_path = self.root / "review" / "flags.jsonl"
        self._lock = threading.Lock()

    # -- validation -------------------------------------------------------------------------
    def checked_case_id(self, case_id: str) -> str:
        """Reject anything that is not a plain case id BEFORE touching the filesystem."""
        if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
            raise ToolError(f"invalid case_id {case_id!r}: must match {CASE_ID_PATTERN.pattern}")
        path = (self.outputs / f"{case_id}.json").resolve()
        if path.parent != self.outputs.resolve():  # belt and braces against traversal
            raise ToolError(f"invalid case_id {case_id!r}")
        if not path.is_file():
            raise ToolError(f"no output for case {case_id}: run `day24 run` first")
        return case_id

    # -- reads ------------------------------------------------------------------------------
    def case_ids(self) -> list[str]:
        if not self.outputs.is_dir():
            return []
        return sorted(p.stem for p in self.outputs.glob("*.json")
                      if CASE_ID_PATTERN.fullmatch(p.stem))

    def output(self, case_id: str) -> dict[str, Any]:
        return json.loads((self.outputs / f"{case_id}.json").read_text(encoding="utf-8"))

    def trace(self, case_id: str) -> list[dict[str, Any]]:
        if not self.trace_path.is_file():
            return []
        events = []
        with self.trace_path.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    event = json.loads(line)
                    if event.get("case_id") == case_id:
                        events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        lines = self.flags_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    # -- the review payload -----------------------------------------------------------------
    def review(self, case_id: str) -> dict[str, Any]:
        output = self.output(case_id)
        events = self.trace(case_id)
        consumers: dict[str, list[str]] = {}
        for event in events:
            if event.get("event_type") == "tool_result_consumed":
                for ref in event.get("evidence_refs") or []:
                    consumers.setdefault(ref, [])
                    if event["actor"] not in consumers[ref]:
                        consumers[ref].append(event["actor"])
        evidence = [
            {"evidence_ref": ref,
             "consumed_by": consumers.get(ref) or [UNLINKED],
             "linked": ref in consumers}
            for ref in output.get("evidence_refs", [])
        ]
        money = output.get("financial_resolution", {})
        rca = output.get("root_cause_analysis", {})
        return {
            "case_id": case_id,
            "assessment": output.get("assessment", {}),
            "recommended_refund_brl": money.get("recommended_refund_brl", 0),
            "refund_lines": money.get("refund_lines", []),
            "responsible_parties": rca.get("responsible_parties", []),
            "ranked_causes": rca.get("ranked_causes", []),
            "data_conflicts": output.get("data_conflicts", []),
            "resolution_actions": output.get("resolution_actions", []),
            "timeline": [
                {"occurred_at": e.get("occurred_at"), "actor": e.get("actor"),
                 "event_type": e.get("event_type"), "target": e.get("target"),
                 "decision_code": e.get("decision_code"), "tool_name": e.get("tool_name")}
                for e in events
            ],
            "evidence": evidence,
            "unlinked_refs": [item["evidence_ref"] for item in evidence if not item["linked"]],
            "flags": [f for f in self.flags() if f.get("case_id") == case_id],
        }

    # -- the only write ---------------------------------------------------------------------
    def flag(self, case_id: str, reason_code: str) -> dict[str, Any]:
        if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
            raise ToolError(f"invalid reason_code {reason_code!r}: must match "
                            f"{REASON_CODE_PATTERN.pattern}")
        with self._lock:  # check-then-append must be atomic for idempotency
            for existing in self.flags():
                same = (existing.get("case_id"), existing.get("reason_code"))
                if same == (case_id, reason_code):
                    return {"status": "already_flagged", "flag": existing}
            record = {"case_id": case_id, "reason_code": reason_code,
                      "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z")}
            self.flags_path.parent.mkdir(parents=True, exist_ok=True)
            with self.flags_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            return {"status": "flagged", "flag": record}


def _summary_text(review: dict[str, Any]) -> str:
    """Meaningful text for hosts that do not render MCP Apps."""
    a = review["assessment"]
    parties = ", ".join(f"{p.get('party_type')}:{p.get('party_id')}"
                        for p in review["responsible_parties"]) or "none"
    lines = [
        f"{review['case_id']}: {a.get('primary_issue')} / {a.get('case_status')} "
        f"(confidence {a.get('confidence')})",
        f"Refund: {review['recommended_refund_brl']} BRL in {len(review['refund_lines'])} line(s)",
        f"Responsible: {parties}",
        f"Data conflicts: {len(review['data_conflicts'])}",
        f"Trace events: {len(review['timeline'])}; evidence refs: {len(review['evidence'])}, "
        f"unlinked: {len(review['unlinked_refs'])}",
    ]
    if review["flags"]:
        lines.append("Flags: " + ", ".join(f["reason_code"] for f in review["flags"]))
    return "\n".join(lines)


def build_server(root: Path | str = ".") -> MCPServer:
    store = CaseStore(Path(root))
    apps = Apps()

    @apps.tool(resource_uri=UI_URI, name="review_case",
               description="Review one case: assessment, refund lines, responsible parties, "
                           "data conflicts, trace timeline and which agent consumed each "
                           "evidence ref. Read-only.")
    def review_case(case_id: str) -> CallToolResult:
        review = store.review(store.checked_case_id(case_id))
        return CallToolResult(content=[TextContent(type="text", text=_summary_text(review))],
                              structured_content=review)

    @apps.tool(resource_uri=UI_URI, visibility=["app"], name="flag_case",
               description="Mark a case for a second look (UI only). Idempotent per "
                           "(case_id, reason_code). Never changes outputs/.")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        result = store.flag(store.checked_case_id(case_id), reason_code)
        text = f"{result['status']}: {case_id} {reason_code}"
        return CallToolResult(content=[TextContent(type="text", text=text)],
                              structured_content=result)

    apps.add_html_resource(UI_URI, HTML_PATH.read_text(encoding="utf-8"),
                           name="case-review", title="Case review",
                           description="Operator review screen for one case",
                           prefers_border=True)

    server = MCPServer("case-review", extensions=[apps],
                       instructions="Read-only review of day24 outputs and traces.")

    @server.tool(description="List the case ids that have an output.")
    def list_cases() -> dict[str, Any]:
        ids = store.case_ids()
        return {"count": len(ids), "case_ids": ids}

    @server.tool(description="List the cases an operator flagged for a second look.")
    def list_flagged() -> dict[str, Any]:
        flags = store.flags()
        return {"count": len(flags), "flags": flags}

    return server


def main() -> None:  # stdio transport, for a desktop MCP host
    import argparse

    parser = argparse.ArgumentParser(description="case-review MCP Apps server")
    parser.add_argument("--root", default=".", help="repository root with outputs/ and traces/")
    build_server(parser.parse_args().root).run()


if __name__ == "__main__":
    main()
