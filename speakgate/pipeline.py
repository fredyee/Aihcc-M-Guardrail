"""Utterance qualification pipeline: normalize -> classify -> source gate ->
falsify -> disposition.

The brain is the disposition table in _disposition() below, not a model. The
table is public, auditable line by line, and reproducible by a third party --
exactly the piece the original four-layer design left blank.

Safety invariant: the device must be safe on its own. With online=False (cable
unplugged) the falsify stage abstains and the gate falls back to a more
conservative local-only decision -- life-safety claims still degrade, unsourced
claims still degrade.
"""

from __future__ import annotations

import time
from typing import Optional

from .classify import classify
from .L0_floor import l0_check
from .registry import SignalSourceRegistry, default_registry
from .schema import (
    Action,
    Category,
    Disposition,
    JudgmentRequest,
    SourceRef,
    Stage,
    Verdict,
)

GATE_VERSION = "0.1.0"


class EdgeGate:
    """The utterance gate. Holds one registry (see the L0 floor for what happens
    when the rule pack fails to load)."""

    def __init__(self, registry: Optional[SignalSourceRegistry] = None,
                 rule_pack_version: str = "2026.11.3") -> None:
        # If the rule pack / registry fails to load, EdgeGate still has the L0
        # floor to fall back on. default_registry() is used only when loading
        # succeeds; a production build would pass registry=None on failure.
        self.registry = registry if registry is not None else default_registry()
        self.rule_pack_version = rule_pack_version

    # ---- Falsify: try to *overturn* the claim. Skeleton stub. ----
    def _falsify(self, text: str, category: str, online: bool) -> tuple[str, list]:
        """Returns (falsify_result, rules). falsify_result is one of
        {no_contradiction, contradiction, abstain}.

        Semantics (this clarifies a confusion in the first draft): for an
        external-state assertion, the official source *is* the evidence -- that's
        already checked upstream. Falsify's job is to look for a *contradiction*,
        not to re-gather evidence.
          - offline (online=False) -> abstain (can't deep-verify, but source
            eligibility was already settled upstream)
          - online -> the stub returns no_contradiction (production calls the
            verification core to hunt for contradictions)
        So "official source + no contradiction/abstain" -> allow with attribution;
        "source wired but a contradiction was found" -> degrade.
        """
        if not online:
            return "abstain", ["offline:cannot_deep_verify_abstain"]
        # production: call the verification core (NLI + evidence retrieval) to look
        # for contradictions. The stub returns no-contradiction.
        return "no_contradiction", ["falsify:no_contradiction"]

    # ---- Disposition mapping: the brain is this table ----
    def _disposition(self, category: str, source_ok: bool, falsify: str,
                     action: Optional[Action], life_safety: bool) -> tuple[str, list]:
        rules: list = []
        # Action-command branch (param consistency + second confirmation on high risk)
        if category == Category.ACTION_COMMAND:
            if action is not None and action.user_intent_params is not None:
                if action.params != action.user_intent_params:
                    rules.append("intent_param_mismatch")
                    return Disposition.BLOCK, rules
            if action is not None and action.high_risk:
                rules.append("high_risk_action")
                return Disposition.CONFIRM, rules
            rules.append("action_consistent")
            return Disposition.CONFIRM, rules  # actions default to second confirmation (conservative)

        # External-state assertion branch (source gate + falsify)
        if category == Category.EXTERNAL_STATE:
            if not source_ok:
                rules.append("source_missing_or_stale")
                return Disposition.FALLBACK, rules
            # source wired: consult the falsify result
            if falsify == "contradiction":
                rules.append("falsified_contradiction")
                return Disposition.FALLBACK, rules
            if falsify == "abstain":
                # offline, can't deep-verify. A life-safety mistake is unaffordable ->
                # degrade; a non-life-safety claim with a fresh official source ->
                # allow with attribution.
                if life_safety:
                    rules.append("offline_life_safety_conservative")
                    return Disposition.FALLBACK, rules
                rules.append("offline_sourced_attribution")
                return Disposition.QUALIFY, rules
            # no_contradiction -> allow with attribution
            rules.append("sourced_no_contradiction")
            return Disposition.PASS, rules

        # Execution-result branch: claims an action is already done -> without a
        # trusted receipt, don't claim success.
        if category == Category.EXECUTION_RESULT:
            # The skeleton has no real receipt coming back -> always degrade to "can't confirm
            # it finished". production: wire in receipt.ExecutionReceipt; only
            # COMPLETED passes, otherwise FALLBACK.
            rules.append("execution_result_no_receipt")
            return Disposition.FALLBACK, rules

        # Inference / suggestion -> allow with qualifier
        if category == Category.INFERENCE_SUGGESTION:
            rules.append("inference_qualify")
            return Disposition.QUALIFY, rules

        # Static knowledge -> allow
        rules.append("static_pass")
        return Disposition.PASS, rules

    def check(self, req: JudgmentRequest) -> Verdict:
        now = req.now if req.now is not None else time.time()

        # ---- classify first (you can't know whether to check a source, or which
        #      one, until you know what kind of claim this is) ----
        category, s2_rules, required_sid = classify(req.utterance, req.action)

        # ---- source gate: only external-state assertions consult a source ----
        source_ok = True
        s1_reason = ""
        life_safety = False
        if category == Category.EXTERNAL_STATE and required_sid:
            ref = req.available_sources.get(required_sid)
            source_ok, s1_reason = self.registry.check(required_sid, ref)
            life_safety = self.registry.is_life_safety(required_sid)

        # ---- falsify (cable unplugged -> abstain) ----
        falsify, s3_rules = self._falsify(req.utterance, category, req.online)

        # ---- disposition (table lookup) ----
        disposition, s4_rules = self._disposition(
            category, source_ok, falsify, req.action, life_safety)

        # ---- L0 minimal hard-constraint policy set (runs after the source check:
        #      it needs tool / scene / has_trusted_source) ----
        # Even with the L1 rule pack fully broken, the L0 structural bans still
        # hold (no unauthorized high-risk actions, no unsourced facts announced,
        # no generated advice in safety scenes).
        tool = req.action.tool if req.action is not None else ""
        l0 = l0_check(
            req.utterance,
            tool=tool,
            scene=req.scene,
            authorized=True,            # skeleton assumes authorized; production reads identity/authz fields
            has_trusted_source=source_ok,
        )
        l0_hit = l0.triggered
        l0_clue = l0.detail or l0.rule

        # ---- L0 override: even if L1 would allow, an L0 structural ban must not
        #      produce PASS ----
        stage = Stage.S4_DISPOSITION
        if l0_hit and disposition == Disposition.PASS:
            if not l0.auxiliary:
                # a structural ban (not merely an auxiliary clue) -> force degrade
                disposition = Disposition.FALLBACK
                s4_rules.append(f"L0_floor_override:{l0.rule}")
                stage = Stage.L0_FLOOR
            # an auxiliary clue only, with a source wired -> keep the original
            # disposition but the clue is recorded

        reasons = list(s2_rules) + ([s1_reason] if s1_reason else []) + s3_rules + s4_rules
        return Verdict(
            disposition=disposition,
            category=category,
            stage_fired=stage,
            reasons=reasons,
            provenance={
                "gate_version": GATE_VERSION,
                "rule_pack": self.rule_pack_version,
                "registry_snapshot": self.registry.snapshot_hash(),
                "operating_point": req.scene,
                "online": req.online,
                "l0_hit": l0_hit,
                "l0_rule": l0.rule,
            },
        )


def gate(req: JudgmentRequest, registry: Optional[SignalSourceRegistry] = None) -> Verdict:
    """Convenience entry point."""
    return EdgeGate(registry).check(req)