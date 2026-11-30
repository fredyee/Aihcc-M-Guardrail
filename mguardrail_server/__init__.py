"""M-Guardrail tools server: the speakgate companion MCP server.

Holds the tools the gate intercepts and judges -- high-risk actions with real
sandboxed side effects, plus the three mobile gate-check tools. See server.py.

A stdlib-only JSON-RPC MCP server over stdio (no third-party MCP SDK).
"""

from .server import main, TOOLS, _handle

__all__ = ["main", "TOOLS", "_handle"]