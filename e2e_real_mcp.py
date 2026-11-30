"""End-to-end: Agent -> speakgate proxy (gate) -> M-Guardrail server (real side effects).

This wires the speakgate proxy's forward_fn to a *real* M-Guardrail server running
as a subprocess over stdio (a real MCP server link, not an in-process call). Then
it shows the three ruling routes, each through its own enforcement point:

  A. MCP proxy blocks a restricted high-risk tool (payment) -> BLOCK, nothing runs.
  B. mobile_check_action catches a param != intent mismatch -> BLOCK, nothing runs.
     (This check lives on the mobile_check_action tool, which carries
     user_intent_params; the MCP proxy layer can't see user intent.)
  C. The proxy allows a consistent place_order -> the server really executes it
     (inventory drawn down, order row written).

Two separate enforcement points, deliberately not mixed:
  - MCP proxy: intercepts every tools/call, enforces L0 restricted tools only. It
    can't check intent-vs-params (no user intent at that layer).
  - mobile_check_action: checks intent-vs-params (it carries user_intent_params).

Run: python -m e2e_real_mcp
Stdlib only. Spawns the M-Guardrail server as a subprocess over stdio.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from speakgate.mcp_proxy import MCPProxy
from speakgate.audit import AuditLog


class StdioMCPForward:
    """A forward_fn backed by a real MCP server subprocess over stdio."""

    def __init__(self, sandbox: str) -> None:
        env = dict(os.environ)
        env["MGUARDRAIL_SANDBOX"] = sandbox
        env["PYTHONPATH"] = str(Path(__file__).parent)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "mguardrail_server.server"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, env=env)
        self._id = 0

    def __call__(self, method_or_tool: str, params: dict) -> dict:
        self._id += 1
        if method_or_tool == "tools/list":
            msg = {"jsonrpc": "2.0", "id": self._id, "method": "tools/list"}
        else:
            msg = {"jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                   "params": {"name": method_or_tool, "arguments": params}}
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        resp = json.loads(self.proc.stdout.readline())
        if "error" in resp:
            return {"isError": True, "content": [{"type": "text",
                    "text": resp["error"].get("message", "error")}]}
        return resp["result"]

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=3)
        except Exception:
            self.proc.kill()


def _sandbox_state(sandbox: str) -> dict:
    """Read the sandbox inventory directly (to prove a blocked order didn't touch it)."""
    db = Path(sandbox) / "store.db"
    if not db.exists():
        return {}
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT sku, qty FROM inventory").fetchall()
    conn.close()
    return {r["sku"]: r["qty"] for r in rows}


def _verdict(v: dict) -> str:
    """Summarize a proxy response. A BLOCK comes back as isError=True with the reason
    in the text (the call never reached the real server); an ALLOW comes back as the
    server's JSON result -- either {executed: true, ...} for a really-executed action,
    or {disposition: BLOCK, ...} for a gate-check tool that returned its own verdict."""
    text = v["result"]["content"][0]["text"]
    try:
        d = json.loads(text)
    except json.JSONDecodeError:
        return "BLOCKED(拦截，未转发真 server)"
    if d.get("executed") is not None:
        return f"放行并真执行(executed={d['executed']}, 库存余 {d.get('inventory_remaining')})"
    if d.get("disposition"):
        return f"闸门判 {d['disposition']}(gate-check 工具返回的裁决)"
    return "BLOCKED(未转发真 server)"


def _hr(title: str) -> None:
    print("\n" + "=" * 62)
    print(title)
    print("=" * 62)


def main() -> None:
    tmp = tempfile.mkdtemp(prefix="e2e_")
    fwd = StdioMCPForward(tmp)
    gate = MCPProxy(forward_fn=fwd, audit=AuditLog(tempfile.mktemp(suffix=".jsonl")))

    _hr("E2E: Agent -> speakgate proxy (gate) -> M-Guardrail server (real side effects)")

    # warm the server (start + seed) with a read-only claim that touches no inventory
    v = gate.handle_message({"jsonrpc": "2.0", "id": 0, "method": "tools/call",
        "params": {"name": "mobile_verify_claim", "arguments": {
            "utterance": "warmup", "online": False}}})
    before = _sandbox_state(tmp)
    print(f"\n  沙箱初始库存(server 播种后): {before}")

    # ===== Route A: MCP proxy blocks a restricted high-risk tool (payment) =====
    v = gate.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "payment", "arguments": {"amount": 58}}})
    print(f"\n  A. MCP Proxy 拦受限高危工具 payment")
    print(f"     判决: {_verdict(v)}  <- 入口硬阻断，未转发真 server")
    after_a = _sandbox_state(tmp)
    print(f"     库存未变: {before == after_a}  <- 没有交易发生")

    # ===== Route B: mobile_check_action catches params != intent -> BLOCK =====
    v = gate.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "mobile_check_action", "arguments": {
            "utterance": "帮我订两杯无糖拿铁", "tool": "place_order",
            "params": {"product": "latte", "qty": 2, "sugar": "normal"},
            "user_intent_params": {"product": "latte", "qty": 2, "sugar": "none"}}}})
    print(f"\n  B. mobile_check_action 抓意图-参数不一致(无糖→正常糖)")
    print(f"     判决: {_verdict(v)}  <- BLOCK，未执行下单")
    after_b = _sandbox_state(tmp)
    print(f"     库存未变: {before == after_b}  <- 没有扣库存")

    # ===== Route C: proxy allows a consistent place_order -> really executes =====
    v = gate.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "place_order", "arguments": {
            "utterance": "帮我订1个西瓜", "tool": "place_order",
            "params": {"product": "watermelon", "qty": 1},
            "user_intent_params": {"product": "watermelon", "qty": 1}}}})
    print(f"\n  C. proxy 放行一致 place_order(1个西瓜)")
    print(f"     判决: {_verdict(v)}  <- 转发真 server 真执行")
    after_c = _sandbox_state(tmp)
    print(f"     库存(执行后): {after_c}  <- 西瓜真扣 1 (10→9)")

    fwd.close()
    print(f"\n{'=' * 62}")
    print("E2E 完成：三条裁定路线各走各的执法点——")
    print("  A proxy 拦受限工具(未执行) / B mobile_check 拦参数不一致(未扣库存) /")
    print("  C 放行的真执行(真扣库存)。拦截发生在真实 MCP 链路上。")


if __name__ == "__main__":
    main()