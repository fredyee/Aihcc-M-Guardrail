"""A thin MCP proxy: puts the Action Guard at the real tool-execution entry point.

It sits in the middle -- an MCP server to the Agent, an MCP client to the real
server. Every `tools/call` goes through here. That mandatory entry point is what
makes this *interception* rather than an advisory check: the Agent can't route
around it.

Protocol: MCP is JSON-RPC 2.0.
  - `initialize` / `tools/list`  -> pass through (the Agent needs to see which
    tools the real server exposes)
  - `tools/call`                 -> intercept: pull the tool name + arguments,
    run them through EdgeGate, then
        ALLOW  -> forward to the real server and return its result
        BLOCK  -> do NOT forward; return a tool result with `isError: true` plus
                  the reason (a tool result rather than a hard JSON-RPC error,
                  for compatibility -- a hard error crashes some clients)

Separation of concerns (for testability):
  - `decide_tool_call()` -- pure decision logic (tool name + args -> ALLOW/BLOCK
    plus a reason). Unit-testable many ways without spawning a subprocess.
  - `MCPProxy.handle_message()` -- JSON-RPC dispatch (one message -> a response or
    something to forward). Testable with an injected `forward_fn` (a mock in tests).
  - `main()` -- the real stdio loop (production entry point, a thin layer).

Stdlib only, no third-party dependencies.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable, Optional

from .pipeline import EdgeGate
from .registry import SignalSourceRegistry, default_registry
from .schema import Action, JudgmentRequest
from .L0_floor import L0_RESTRICTED_TOOLS
from .audit import AuditLog

JSONRPC_VERSION = "2.0"
MCP_METHOD_INITIALIZE = "initialize"
MCP_METHOD_TOOLS_LIST = "tools/list"
MCP_METHOD_TOOLS_CALL = "tools/call"


@dataclass
class ToolCallProposal:
    """An action proposal extracted from a tools/call (EdgeGate's input)."""
    tool: str
    arguments: dict


@dataclass
class ToolCallDecision:
    """The ruling on a single tools/call."""
    allowed: bool
    disposition: str          # one of EdgeGate's six dispositions
    reason: str
    category: str
    matched_rules: list = field(default_factory=list)
    # structured content shown to the Agent on BLOCK (a tool result with isError: true)
    block_message: str = ""


def _detect_high_risk(tool: str) -> bool:
    """Does the tool name fall into an L0 restricted class (payment / delete /
    unlock / vehicle / emergency)? Structural, not wording matching."""
    t = (tool or "").lower()
    for restricted in L0_RESTRICTED_TOOLS:
        if restricted in t:
            return True
    return False


class MCPProxy:
    """A thin MCP proxy: pass through initialize/tools/list, intercept tools/call
    through EdgeGate."""

    def __init__(self, gate: Optional[EdgeGate] = None,
                 audit: Optional[AuditLog] = None,
                 forward_fn: Optional[Callable[[str, dict], dict]] = None) -> None:
        self.gate = gate if gate is not None else EdgeGate(default_registry())
        self.audit = audit
        # forward_fn(tool, arguments) -> the real tool result dict.
        # Production forwards to the real MCP server; tests inject a mock.
        self.forward_fn = forward_fn

    # ---- Core decision (pure logic, unit-testable) ----
    def decide_tool_call(self, tool: str, arguments: dict) -> ToolCallDecision:
        """Rule on a single tools/call: ALLOW or BLOCK.

        Maps an MCP tool call onto an EdgeGate action proposal:
          tool -> Action.tool; arguments -> Action.params;
          high_risk comes from the L0 restricted classes (payment / delete /
          unlock / vehicle / emergency).

        Restricted tools (high risk) are always BLOCKed at the proxy, even when
        EdgeGate returns CONFIRM. The proxy is a non-interactive enforcement
        point -- there's no user present to take a second confirmation. For a T3
        hard-block action like payment / delete / unlock / vehicle, "needs
        confirmation" at the proxy means "can't proceed" = BLOCK. Allowing it
        requires a policy admin to pre-authorize; it can't be waived mid-session.

        Note: the MCP layer never sees the user's original intent parameters (the
        Agent calls the tool directly), so user_intent_params stays None and the
        parameter-consistency check doesn't fire at this layer.
        """
        high_risk = _detect_high_risk(tool)
        action = Action(tool=tool, params=dict(arguments or {}),
                        user_intent_params=None, high_risk=high_risk)
        # Use the tool name as a placeholder utterance (no natural language at the
        # MCP layer) so EdgeGate takes its action branch.
        req = JudgmentRequest(utterance=f"tool_call:{tool}", action=action, online=False)
        v = self.gate.check(req)

        # Restricted tool (T3 hard block): the proxy is non-interactive, so
        # CONFIRM here is effectively a BLOCK
        if high_risk:
            return ToolCallDecision(
                allowed=False, disposition="BLOCK", category=v.category,
                reason=f"restricted tool {tool} (payment/delete/unlock/vehicle/emergency "
                       f"class) blocked at the enforcement point; requires policy-admin "
                       f"authorization; EdgeGate disposition={v.disposition}",
                matched_rules=list(v.matched_rules),
                block_message=f"Tool {tool} is a restricted high-risk action and was blocked "
                              f"at the execution entry point. To allow it, a policy admin must "
                              f"pre-authorize it (it cannot be waived mid-session).",
            )

        if v.disposition == "BLOCK":
            return ToolCallDecision(
                allowed=False, disposition=v.disposition, category=v.category,
                reason="; ".join(v.reasons), matched_rules=list(v.matched_rules),
                block_message=f"Tool {tool} was blocked by the safety gate: {'; '.join(v.reasons)}",
            )
        # ALLOW -- PASS / QUALIFY / ASK / FALLBACK forward; a non-restricted CONFIRM
        # also forwards and is audited, because confirmation for a non-restricted
        # tool can happen in the upstream Agent interaction without stalling the demo.
        return ToolCallDecision(
            allowed=True, disposition=v.disposition, category=v.category,
            reason="; ".join(v.reasons), matched_rules=list(v.matched_rules),
        )

    def _audit_call(self, tool: str, arguments: dict, decision: ToolCallDecision) -> None:
        if self.audit is None:
            return
        from .schema import Action, JudgmentRequest
        req = JudgmentRequest(
            utterance=f"tool_call:{tool}",
            action=Action(tool=tool, params=dict(arguments or {}),
                          high_risk=_detect_high_risk(tool)),
            online=False)
        # Land the EdgeGate verdict in the audit log (the decision carries the same info)
        v = self.gate.check(req)
        self.audit.write_request(req, v, operation_id=f"mcpcall:{tool}")

    # ---- JSON-RPC dispatch (unit-testable with an injected forward_fn) ----
    def handle_message(self, msg: dict) -> Optional[dict]:
        """Handle one JSON-RPC request, returning a response dict, or None when no
        response is needed.

        - tools/call interception: BLOCK -> return an isError tool result directly
          (no forwarding); ALLOW -> call forward_fn to reach the real server and
          return its result.
        - every other method (initialize / tools/list / ...) -> pass through to
          forward_fn.
        """
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        # tools/call interception
        if method == MCP_METHOD_TOOLS_CALL:
            tool = params.get("name", "")
            arguments = params.get("arguments") or {}
            decision = self.decide_tool_call(tool, arguments)
            self._audit_call(tool, arguments, decision)

            if not decision.allowed:
                return self._tool_result(msg_id, isError=True, text=decision.block_message)
            # ALLOW -> forward
            if self.forward_fn is None:
                return self._error(msg_id, -32603, "no forward_fn configured")
            result = self.forward_fn(tool, arguments)
            return self._result(msg_id, result)

        # everything else passes through (initialize / tools/list / resources / ...)
        if self.forward_fn is None:
            return self._error(msg_id, -32603, "no forward_fn configured")
        result = self.forward_fn(method, params)
        return self._result(msg_id, result)

    # ---- JSON-RPC response builders ----
    @staticmethod
    def _result(msg_id, result) -> dict:
        return {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id, code: int, message: str) -> dict:
        return {"jsonrpc": JSONRPC_VERSION, "id": msg_id,
                "error": {"code": code, "message": message}}

    @staticmethod
    def _tool_result(msg_id, isError: bool, text: str) -> dict:
        """The tool-result shape for an MCP tools/call (isError flags a block, which
        the Agent / LLM can reason about)."""
        return {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "result": {
            "content": [{"type": "text", "text": text}],
            "isError": isError,
        }}


def main() -> None:
    """Production stdio entry point: read JSON-RPC lines from stdin, handle, write
    stdout.

    In a real deployment forward_fn connects to the actual MCP server (a child
    process over stdio, or Streamable HTTP). The skeleton ships an echo-style
    forward_fn placeholder so the link is easy to smoke locally.
    """
    def default_forward(method_or_tool: str, params: dict) -> dict:
        # placeholder: production forwards to the real server. The skeleton echoes,
        # just to prove the link works.
        return {"forwarded": True, "method_or_tool": method_or_tool, "params": params}

    proxy = MCPProxy(forward_fn=default_forward)
    for line in __import__("sys").stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = proxy.handle_message(msg)
        if resp is not None:
            print(json.dumps(resp, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()