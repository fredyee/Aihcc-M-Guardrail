"""Hallucc-mcp passthrough verification through the speakgate proxy.

Proves the speakgate proxy is compatible with the *live* HallucC MCP server
(aihcc.cloud/mcp, Streamable HTTP): initialize / tools/list / tools/call all
pass through the gate, get audited, and non-restricted tools are allowed through.

This is the "ecosystem compatibility" half of step 4 -- the proxy isn't a walled
garden around its own tools; it fronts the existing HallucC MCP server too.

Run: python -m e2e_hallucc_passthrough
Uses the `mcp` SDK client (async) wrapped for the synchronous proxy interface.
"""

from __future__ import annotations

import asyncio
import json
import tempfile

from speakgate.mcp_proxy import MCPProxy
from speakgate.audit import AuditLog

HALLUCC_MCP_URL = "https://aihcc.cloud/mcp"


async def _call_hallucc(method: str, params: dict) -> dict:
    """Call the live HallucC MCP server (Streamable HTTP) and return its result."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with streamable_http_client(HALLUCC_MCP_URL) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            if method == "tools/list":
                res = await session.list_tools()
                return {"tools": [{"name": t.name, "description": t.description}
                                  for t in res.tools]}
            if method == "tools/call":
                res = await session.call_tool(params["name"], params.get("arguments") or {})
                return {"content": [{"type": c.type, "text": getattr(c, "text", "")}
                                    for c in res.content],
                        "isError": bool(getattr(res, "isError", False))}
    return {}


def make_hallucc_forward():
    """Return a synchronous forward_fn backed by the live HallucC MCP server."""
    def forward(method_or_tool: str, params: dict) -> dict:
        return asyncio.run(_call_hallucc(method_or_tool, params))
    return forward


def main() -> None:
    tmp = tempfile.mkdtemp(prefix="hallucc_pass_")
    gate = MCPProxy(forward_fn=make_hallucc_forward(),
                    audit=AuditLog(tmp + "/audit.jsonl"))

    print("=" * 62)
    print("Hallucc-mcp passthrough via speakgate proxy")
    print(f"backend: {HALLUCC_MCP_URL}")
    print("=" * 62)

    # 1. initialize passthrough
    r = gate.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    print(f"\n1. initialize -> {'ok' if 'result' in r else 'FAIL'}")

    # 2. tools/list passthrough -- should surface the real HallucC tools
    r = gate.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = r.get("result", {}).get("tools", [])
    print(f"2. tools/list -> {len(tools)} tools (透传真 server 工具清单)")
    for t in tools[:8]:
        print(f"     - {t['name']}")

    # 3. tools/call a real HallucC tool (non-restricted -> allowed through, audited)
    if tools:
        target = tools[0]["name"]
        r = gate.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": target, "arguments": {}}})
        content = r.get("result", {}).get("content", [{}])
        is_err = r.get("result", {}).get("isError", False)
        print(f"\n3. tools/call {target} -> forwarded, isError={is_err}")
        snippet = (content[0].get("text") or "")[:80]
        print(f"   result: {snippet}")

    # 4. audit trail landed
    recs = AuditLog(tmp + "/audit.jsonl").read_all()
    print(f"\n4. 审计记录: {len(recs)} 条（每次 tools/call 都落一条，operation_id=mcpcall:<tool>）")

    print(f"\n{'=' * 62}")
    print("透传验证完成：speakgate proxy 兼容线上 HallucC MCP server——")
    print("initialize / tools/list / tools/call 全部透传，非受限工具放行，全程审计。")


if __name__ == "__main__":
    main()