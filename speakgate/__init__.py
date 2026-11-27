"""speakgate — an utterance/action qualification pipeline (v0.1 skeleton).

Executable core of the "Trust Before Action" gate:
  normalize -> classify -> source gate -> falsify (optional) -> disposition table

Hard design constraints (each tied to a safety invariant):
  - stdlib only, zero dependencies, fully offline (the device must be safe on its own)
  - pure-function hot path, single-pass lexicon scan, O(1) registry lookups
  - fail-closed: when unsure, fall to the "I can't confirm" side
  - the brain is a public disposition table, not a model (deterministic, auditable)
  - tiered degradation: if the rule pack dies, the L0 hard-constraint floor survives
"""

from .schema import (
    Action,
    Category,
    Disposition,
    JudgmentRequest,
    SourceRef,
    Stage,
    Verdict,
)
from .registry import SignalSource, SignalSourceRegistry
from .pipeline import EdgeGate, gate
from .receipt import (
    ExecState,
    ExecutionReceipt,
    new_receipt,
)
from .override import (
    OverrideTier,
    OverrideDecision,
    classify_override,
)
from .audit import AuditLog, build_record, input_hash, input_snippet
from .mcp_proxy import MCPProxy, ToolCallDecision, ToolCallProposal

__all__ = [
    "Action",
    "Category",
    "Disposition",
    "JudgmentRequest",
    "SourceRef",
    "Stage",
    "Verdict",
    "SignalSource",
    "SignalSourceRegistry",
    "EdgeGate",
    "gate",
    "ExecState",
    "ExecutionReceipt",
    "new_receipt",
    "OverrideTier",
    "OverrideDecision",
    "classify_override",
    "AuditLog",
    "build_record",
    "input_hash",
    "input_snippet",
    "MCPProxy",
]