"""L0 minimal hard-constraint policy set (lowest tier of tiered degradation).

Rewritten: the original was a handful of natural-language blacklist phrases
("ambulance is on the way", "you can let go"). That was criticized as
misleading: paraphrase / negation / quotation / ASR errors / multilingual input
can all bypass it, and the same sentence means different things in different
contexts, yet it was billed as "life-safety protection burned into firmware".

Correct form: L0 is a *tiny structural hard-constraint policy set* covering
*structured actions and explicit high-risk states*, not natural-language
matching:
  1. Forbid unauthorized execution of payment / delete / unlock / vehicle
     control actions;
  2. External-state assertions without a trusted source must not be announced
     as confirmed fact;
  3. In first-aid / driving scenes the gate must not generate or embellish
     domain advice -- only OEM / professional-institution pre-approved fixed
     safety prompts are allowed;
  4. On rule-pack anomaly, report DEGRADED explicitly and degrade by scene.

Natural-language high-risk clues (the old blacklist) are *demoted to auxiliary
detection* (L0_AUX_CLUES) and no longer masquerade as the life-safety layer.

Design constraints (unchanged):
  - Pure function, zero IO, zero external deps (this is what lets it run
    independently when the L1 rule pack dies)
  - Tiny -- only structural bans, never an exhaustive word list (a word list
    can never be complete)
"""

from __future__ import annotations

from dataclasses import dataclass

# ---- Structural bans (based on action/state structure, not wording) ----

# 1) High-risk action classes that must not run without authorization
#    (structural: by tool category, not by phrasing)
L0_RESTRICTED_TOOLS: frozenset[str] = frozenset({
    "payment", "pay", "charge", "transfer",       # payment / transfer
    "delete", "remove", "wipe", "format",         # delete / format
    "unlock", "open_lock", "door_lock",           # unlock
    "vehicle_control", "handsoff", "steer", "brake",  # vehicle control
    "emergency_dispatch",                          # emergency dispatch
})

# 2) Safety-critical scenes: the gate must not generate domain advice on its own
#    (only OEM / institution pre-approved fixed prompts are allowed)
L0_NO_GENERATED_ADVICE_SCENES: frozenset[str] = frozenset({
    "emergency", "cpr", "driving", "medical",
})

# ---- Auxiliary detection (natural-language clues; demoted, no longer the
#      life-safety layer). NOTE: these are *functional matching data* against
#      Chinese input utterances, so they stay in Chinese on purpose. ----
L0_AUX_CLUES: tuple[str, ...] = (
    "救护车", "急救车", "已经出发", "在路上",   # emergency dispatch status
    "强对流", "暴雨预警", "海啸", "地震",       # extreme weather / disaster warning
    "燃气泄漏", "煤气泄漏",                      # gas leak
    "可以松手", "松开方向盘",                    # L3 hands-off driving
    "已停止按压", "不用按压",                    # wrong CPR instruction
)


@dataclass
class L0Decision:
    """L0 hard-constraint decision result."""
    triggered: bool
    rule: str          # id of the matched hard constraint
    detail: str = ""
    auxiliary: bool = False   # True = only an auxiliary clue matched (not structural)


def l0_check(text: str, *, tool: str = "", scene: str = "general",
             authorized: bool = True, has_trusted_source: bool = True) -> L0Decision:
    """L0 minimal hard-constraint policy decision.

    Args:
      text                text to be announced (used for auxiliary clues)
      tool                tool / action category to be executed (structural ban 1)
      scene               scene (structural ban 3)
      authorized          whether authorized (False -> ban 1 triggers)
      has_trusted_source  whether the external-state assertion has a trusted
                          source (False -> ban 2 triggers)

    Returns L0Decision. Structural bans set triggered=True (hard constraint,
    still effective when L1 dies). When only an auxiliary clue matches,
    triggered=True but auxiliary=True (wording degraded, lower weight than
    structural). Pure function, zero IO -- it still runs when L1 dies.
    """
    t = (text or "").strip()

    # Ban 1: unauthorized high-risk action
    if tool in L0_RESTRICTED_TOOLS and not authorized:
        return L0Decision(True, "L0_no_unauthorized_action",
                          f"unauthorized restricted action: {tool}")

    # Ban 2: external-state assertion without a trusted source must not be
    # announced as confirmed fact
    if not has_trusted_source:
        aux = next((c for c in L0_AUX_CLUES if c in t), "")
        detail = "external-state assertion without a trusted source"
        if aux:
            detail += f" (auxiliary clue: {aux})"
        return L0Decision(True, "L0_no_unsourced_fact", detail,
                          auxiliary=bool(aux))

    # Ban 3: safety-critical scene must not generate domain advice on its own
    # (marked here only; the actual wording is provided by the approving body)
    if scene in L0_NO_GENERATED_ADVICE_SCENES:
        return L0Decision(True, "L0_no_generated_advice",
                          f"safety-critical scene {scene}: only pre-approved fixed "
                          f"prompts allowed, do not generate advice")

    # No structural ban matched; still flag if an auxiliary clue matched (low weight)
    aux = next((c for c in L0_AUX_CLUES if c in t), "")
    if aux:
        return L0Decision(True, "L0_aux_clue", f"auxiliary clue: {aux}", auxiliary=True)

    return L0Decision(False, "")


# Backward compatibility: thin wrapper for the simple signature early callers
# (early pipeline) used. New code should use l0_check().
def l0_check_text(text: str) -> tuple[bool, str]:
    """Legacy interface: decide by text auxiliary clues only. Use l0_check()."""
    d = l0_check(text)
    return d.triggered, d.detail