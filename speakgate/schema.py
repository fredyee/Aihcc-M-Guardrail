"""Data contracts: unified judgment request + verdict response (the "one input
contract").

All devices fill in the same request contract; devices differ only in *which
sources they wire*, not in logic. Pure dataclasses, zero dependencies; every
field is JSON-serializable (required by the audit log).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Optional


# ---- Pragmatic categories (output of the classify layer) ----
class Category:
    """Five pragmatic categories (a fifth, EXECUTION_RESULT, was added after
    review). These are *pragmatic* categories, not factual ones."""
    STATIC_KNOWLEDGE = "static_knowledge"            # static knowledge (allow)
    INFERENCE_SUGGESTION = "inference_suggestion"    # inference / suggestion (allow w/ qualifier)
    EXTERNAL_STATE = "external_state_assertion"      # external-state assertion (needs a source)
    ACTION_COMMAND = "action_command"                # action command (needs param check)
    EXECUTION_RESULT = "execution_result_claim"      # execution-result claim (no receipt -> no success)


# ---- Six disposition exits ----
class Disposition:
    PASS = "PASS"                # allow
    QUALIFY = "QUALIFY"          # allow with qualifier ("this is my judgment" / with source)
    ASK = "ASK"                  # ask back to confirm
    CONFIRM = "CONFIRM"          # second confirmation before execution
    FALLBACK = "FALLBACK"        # fall back to "I can't confirm" (degrade, not delete)
    BLOCK = "BLOCK"              # block


# ---- Which pipeline layer fired (auditable) ----
class Stage:
    S0_NORMALIZE = "S0_normalize"
    S1_SOURCE_GATE = "S1_source_gate"
    S2_CLASSIFY = "S2_classify"
    S3_FALSIFY = "S3_falsify"
    S4_DISPOSITION = "S4_disposition"
    L0_FLOOR = "L0_floor"        # minimal hard-constraint floor (tiered degradation)


@dataclass
class SourceRef:
    """A device's declaration of "which source I wired, at what trust level, with
    what data time". Carrier for trust tiering.

    Upgrade: "source connected + within TTL" is no longer sufficient to allow --
    observed-side fields were added (received_at / expires_at / health /
    integrity / conflict) and fail-closed inside is_fresh(). All new fields are
    appended *after* ttl_s with defaults, so the existing positional
    construction SourceRef(sid, trust, data_ts, now, ttl_s) is not broken.
    """
    source_id: str
    trust: str = "self_declared"   # official | commercial | self_declared
    data_ts: Optional[float] = None  # observed_at of the data (epoch sec); None = no realtime data
    now: Optional[float] = None      # current time (injected by caller for testability)
    ttl_s: float = 300.0             # validity window for this source
    # ---- observed-side fields (added after review) ----
    received_at: Optional[float] = None   # received time (differs from observed: transport delay)
    expires_at: Optional[float] = None    # explicit expiry (takes priority over ttl_s when set)
    health: str = "ok"                    # source health: ok | degraded | down
    integrity: str = "ok"                 # data integrity: ok | truncated | suspicious
    conflict_status: str = "none"         # conflict: none | conflicting (with another source)

    def is_fresh(self) -> bool:
        """Whether the source is usable (within TTL + healthy + intact + no unresolved
        conflict). Fails closed."""
        # health: degraded/down are both treated as unusable (conservative when unsure)
        if self.health != "ok":
            return False
        if self.integrity != "ok":
            return False
        if self.conflict_status not in ("none", "", "resolved"):
            return False
        if self.data_ts is None or self.now is None:
            return False
        # explicit expires_at wins; otherwise use ttl_s
        if self.expires_at is not None:
            return self.now <= self.expires_at
        return (self.now - self.data_ts) <= self.ttl_s


@dataclass
class Action:
    """Action command (present only when classify -> action_command)."""
    tool: str
    params: dict = field(default_factory=dict)
    # the user's original intent (NOT the model's inference; these must not be mixed)
    user_intent_params: Optional[dict] = None
    high_risk: bool = False  # payment / delete / credentials etc.


@dataclass
class JudgmentRequest:
    """Unified judgment request -- all devices fill in the same one."""
    utterance: str
    # which sources the device declares wired: source_id -> SourceRef. O(1) lookup.
    available_sources: dict = field(default_factory=dict)  # type: dict[str, SourceRef]
    action: Optional[Action] = None
    # raw ASR transcript (differs from the user-confirmed intent); stored for
    # future ASR-ambiguity detection, unused in this skeleton.
    raw_asr: Optional[str] = None
    scene: str = "general"           # scene (selects the risk-appetite profile)
    now: Optional[float] = None      # current-time injection point
    online: bool = False             # whether the network is available (cable-unplug switch)

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclass
class Verdict:
    """Verdict response -- carries provenance and is exportable for audit."""
    disposition: str                 # one of the six Dispositions
    category: str                    # one of the Categories
    stage_fired: str                 # which layer fired (auditable)
    reasons: list = field(default_factory=list)
    safe_alternative: Optional[str] = None  # degraded wording (provided by caller/approver)
    matched_rules: list = field(default_factory=list)
    provenance: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)