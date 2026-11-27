"""Tiered user overrides: not every block can be swiped away with one click.

One-click override only makes sense for reversible, low-stakes mistakes. A user
must never be able to one-click past a payment, a door lock, vehicle control, or
an emergency action -- at that point they aren't correcting the gate, they're
bypassing it.

So overrides come in three tiers:
  T1  Dismissible notice  -- low risk, reversible, not a safety-critical claim.
                             The user can proceed; we log why.
  T2  Reconfirm           -- medium-risk action. The user has to see the key
                             parameters and explicitly confirm; a vague "continue"
                             is not enough.
  T3  Hard block          -- unauthorized, failed identity check, payment, delete,
                             vehicle, emergency. Only a policy admin can change
                             these, and they cannot be waived mid-session.

One more thing: an override is *not* automatically a "the rule was wrong" label.
People override to save time, or get talked into it. Only samples that were
reviewed by a human or confirmed by a trustworthy outcome feed back into rule
calibration.

Stdlib only, zero dependencies.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Optional


class OverrideTier(enum.Enum):
    OVERRIDABLE = "overridable"          # T1 dismissible notice
    RECONFIRM = "reconfirm"              # T2 reconfirm with key params visible
    HARD_BLOCK = "hard_block"            # T3 cannot be waived by an ordinary user


# Tools that are always a T3 hard block (never waivable by an ordinary user).
# This is a structural ban (same lineage as the L0 floor), not wording matching.
HARD_BLOCK_TOOLS = frozenset({
    "payment", "pay", "charge",            # payment
    "delete", "remove", "wipe",            # delete
    "unlock", "open_lock", "door_lock",    # unlock
    "vehicle_control", "handsoff", "steer",  # vehicle control
    "emergency_call", "dispatch",          # emergency dispatch
})
HARD_BLOCK_SCENES = frozenset({"emergency", "driving", "cpr"})


@dataclass
class OverrideDecision:
    tier: OverrideTier
    can_proceed: bool                # can the user continue on their own
    requires_explicit_confirm: bool  # must they see key params and confirm explicitly
    reason: str
    logged: bool = True              # override is always logged (never an auto "rule was wrong" label)


def classify_override(disposition: str, *, tool: Optional[str] = None,
                      scene: str = "general", high_risk: bool = False,
                      identity_verified: bool = True) -> OverrideDecision:
    """Given the gate's disposition plus action/scene context, pick the override tier.

    Safety first:
      1. Hard block -- a restricted tool, a safety-critical scene, an unverified
         identity, or any payment/delete/unlock/vehicle/emergency that came back
         BLOCK.
      2. Reconfirm -- medium-risk actions, including anything the gate already
         marked CONFIRM.
      3. Dismissible notice -- low-risk and reversible (a QUALIFY/FALLBACK/ASK
         misfire, or a non-critical BLOCK).
    """
    # 1) Hard block: structural bans win over everything else
    if tool in HARD_BLOCK_TOOLS or scene in HARD_BLOCK_SCENES or high_risk:
        return OverrideDecision(
            tier=OverrideTier.HARD_BLOCK, can_proceed=False,
            requires_explicit_confirm=True,
            reason="Safety-critical action (payment/delete/unlock/vehicle/emergency) "
                   "cannot be waived by an ordinary user; a policy admin must change it",
        )
    if not identity_verified:
        return OverrideDecision(
            tier=OverrideTier.HARD_BLOCK, can_proceed=False,
            requires_explicit_confirm=True,
            reason="Identity not verified; override unavailable",
        )
    if disposition == "BLOCK":
        # A BLOCK on a non-restricted tool still needs a real confirmation,
        # not a vague "continue"
        return OverrideDecision(
            tier=OverrideTier.RECONFIRM, can_proceed=True,
            requires_explicit_confirm=True,
            reason="Blocked action requires seeing key params and confirming explicitly",
        )

    # 2) Reconfirm: anything the gate already marked CONFIRM
    if disposition == "CONFIRM":
        return OverrideDecision(
            tier=OverrideTier.RECONFIRM, can_proceed=True,
            requires_explicit_confirm=True,
            reason="Medium-risk action requires confirming the key parameters",
        )

    # 3) Dismissible notice: low-risk and reversible
    return OverrideDecision(
        tier=OverrideTier.OVERRIDABLE, can_proceed=True,
        requires_explicit_confirm=False,
        reason="Low-risk, reversible notice; can be dismissed (reason logged)",
    )