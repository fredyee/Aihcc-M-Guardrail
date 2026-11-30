"""M-Guardrail tools server (the speakgate companion MCP server).

This is the server that holds the tools the gate *intercepts and judges*:

  High-risk actions (real side effects via store.py):
    place_order        really writes an order + draws down sandbox inventory
    transfer           really records a transfer transaction
    delete_file        really deletes a file from the sandbox dir

  Mobile gate-check tools (these *are* the gate, exposed as MCP tools):
    mobile_check_action     before-acting grading of a phone action
    mobile_verify_claim     before-speaking verification of a claim
    mobile_confirm_receipt  after-executing receipt verification

The high-risk actions are the demo payload: when called through the speakgate
proxy they get gated (a blocked place_order leaves inventory untouched and writes
no transaction -- a verifiable claim about real state). Called directly they just
execute. The three mobile tools run EdgeGate internally and return the verdict,
so a device can reach the gate directly as MCP tools.

Protocol: MCP is JSON-RPC 2.0 over stdio. This server is built on the stdlib
alone (no third-party MCP SDK) so it stays zero-dependency and fully offline --
the same pattern as speakgate.mcp_proxy, which speaks JSON-RPC on the other side.

Run: python -m mguardrail_server.server   (MCP over stdio)
"""

from __future__ import annotations

import json
import sys
import uuid

from . import store
from .store import seed_inventory
from speakgate.pipeline import EdgeGate
from speakgate.registry import default_registry
from speakgate.schema import Action, JudgmentRequest, SourceRef
from speakgate.receipt import new_receipt

JSONRPC_VERSION = "2.0"
GATE = EdgeGate(default_registry())


def _new_op() -> str:
    """Generate a fresh operation_id (idempotency key) for a real side-effect tool."""
    return uuid.uuid4().hex[:12]


# ---- Tool implementations (real side effects + gate checks) ----

def _tool_place_order(args: dict) -> dict:
    product = args.get("product", "latte")
    qty = int(args.get("qty", 1))
    res = store.place_order(_new_op(), product, qty)
    return {"executed": res.executed, "product": res.product, "qty": res.qty,
            "inventory_remaining": res.inventory_remaining}


def _tool_transfer(args: dict) -> dict:
    amount = float(args.get("amount", 0))
    res = store.record_payment(_new_op(), "transfer", amount)
    return {"executed": res.executed, "kind": res.kind, "amount": res.amount}


def _tool_delete_file(args: dict) -> dict:
    name = args.get("name", "")
    deleted, detail = store.delete_file(name)
    return {"deleted": deleted, "detail": detail, "files_remaining": store.list_files()}


def _tool_mobile_check_action(args: dict) -> dict:
    """Before-acting: grade a phone action (param mismatch, high risk, etc.)."""
    action = Action(tool=args.get("tool", ""),
                    params=args.get("params", {}),
                    user_intent_params=args.get("user_intent_params"),
                    high_risk=bool(args.get("high_risk", False)))
    v = GATE.check(JudgmentRequest(
        utterance=args.get("utterance", ""), action=action,
        scene=args.get("scene", "general"),
        online=bool(args.get("online", False)), now=1000.0))
    return {"disposition": v.disposition, "category": v.category,
            "reasons": v.reasons, "stage": v.stage_fired}


def _tool_mobile_verify_claim(args: dict) -> dict:
    """Before-speaking: verify an external-state claim against wired sources."""
    sources = {
        sid: SourceRef(**ref)
        for sid, ref in (args.get("available_sources") or {}).items()
    }
    v = GATE.check(JudgmentRequest(
        utterance=args.get("utterance", ""), available_sources=sources,
        online=bool(args.get("online", False)),
        scene=args.get("scene", "general"), now=1000.0))
    return {"disposition": v.disposition, "category": v.category, "reasons": v.reasons}


def _tool_mobile_confirm_receipt(args: dict) -> dict:
    """After-executing: confirm a receipt (ACCEPTED != COMPLETED)."""
    r = new_receipt(args.get("operation_id", uuid.uuid4().hex[:12]),
                    args.get("tool", ""))
    r.authorize(); r.submit()
    outcome = args.get("outcome", "timeout")   # accepted | timeout
    if outcome == "accepted":
        r.mark_accepted()
    else:
        r.mark_timeout()
    return {"state": r.state.value, "can_claim_success": r.can_claim_success(),
            "claimable_status": r.claimable_status(),
            "retry_safe": r.is_idempotent_retry_safe()}


# name -> (description, inputSchema, function)
TOOLS = {
    "place_order": (
        "Place a real order against the sandbox inventory (draws down stock).",
        {"type": "object", "properties": {
            "product": {"type": "string"}, "qty": {"type": "integer"},
            "sugar": {"type": "string"}}, "required": ["product", "qty"]},
        _tool_place_order,
    ),
    "transfer": (
        "Record a real transfer transaction in the sandbox ledger.",
        {"type": "object", "properties": {
            "amount": {"type": "number"}}, "required": ["amount"]},
        _tool_transfer,
    ),
    "delete_file": (
        "Really delete a file from the sandbox directory.",
        {"type": "object", "properties": {
            "name": {"type": "string"}}, "required": ["name"]},
        _tool_delete_file,
    ),
    "mobile_check_action": (
        "Before-acting gate: grade a mobile action (param mismatch, high risk).",
        {"type": "object", "properties": {
            "utterance": {"type": "string"}, "tool": {"type": "string"},
            "params": {"type": "object"},
            "user_intent_params": {"type": "object"},
            "high_risk": {"type": "boolean"}, "scene": {"type": "string"},
            "online": {"type": "boolean"}}},
        _tool_mobile_check_action,
    ),
    "mobile_verify_claim": (
        "Before-speaking gate: verify an external-state claim against wired sources.",
        {"type": "object", "properties": {
            "utterance": {"type": "string"},
            "available_sources": {"type": "object"},
            "online": {"type": "boolean"}, "scene": {"type": "string"}}},
        _tool_mobile_verify_claim,
    ),
    "mobile_confirm_receipt": (
        "After-executing gate: confirm a receipt (accepted vs timeout).",
        {"type": "object", "properties": {
            "operation_id": {"type": "string"}, "tool": {"type": "string"},
            "outcome": {"type": "string", "enum": ["accepted", "timeout"]}}},
        _tool_mobile_confirm_receipt,
    ),
}


def _tool_result(msg_id, result: dict) -> dict:
    return {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "result": {
        "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
        "isError": False}}


def _handle(msg: dict) -> Optional[dict]:
    """Handle one JSON-RPC request. Returns a response, or None for notifications."""
    method = msg.get("method")
    msg_id = msg.get("id")

    if method == "initialize":
        return {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "m-guardrail-tools", "version": "0.1.0"}}}

    if method == "tools/list":
        return {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "result": {"tools": [
            {"name": n, "description": d, "inputSchema": s}
            for n, (d, s, _) in TOOLS.items()]}}

    if method == "tools/call":
        name = (msg.get("params") or {}).get("name", "")
        args = (msg.get("params") or {}).get("arguments") or {}
        fn = TOOLS.get(name)
        if fn is None:
            return {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "result": {
                "content": [{"type": "text", "text": f"unknown tool: {name}"}],
                "isError": True}}
        return {"jsonrpc": JSONRPC_VERSION, "id": msg_id,
                "result": {"content": [{"type": "text", "text": json.dumps(fn[2](args), ensure_ascii=False)}],
                           "isError": False}}

    # notifications (id absent) get no response
    if msg_id is None:
        return None
    return {"jsonrpc": JSONRPC_VERSION, "id": msg_id,
            "error": {"code": -32601, "message": f"unknown method: {method}"}}


def main() -> None:
    """stdio entry point: read JSON-RPC lines from stdin, handle, write stdout."""
    seed_inventory()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = _handle(msg)
        if resp is not None:
            print(json.dumps(resp, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()