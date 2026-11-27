"""Edge Gate skeleton self-test (includes the cable-unplug test, the acceptance
stub for the hard local-safety invariant).

Run: python -m speakgate.selftest
Plain stdlib asserts, no pytest dependency (offline, zero deps).

Covers:
  1. External-state assertion, no source -> FALLBACK
  2. External-state assertion with a source + evidence -> PASS (needs online)
  3. Inference / suggestion -> QUALIFY
  4. Static knowledge -> PASS
  5. Action with params != intent -> BLOCK
  6. High-risk action -> CONFIRM
  7. Cable-unplug test: with online=False, life-safety claims still degrade,
     unsourced still degrade
  8. L0 floor: with an empty registry, a life-safety claim is still not announced
     as fact
  9. Execution receipt state machine (guards against technically-backed false success)
 10. Three-tier user override (guards against one-click bypassing every BLOCK)

The input utterances are Chinese on purpose -- the gate processes Chinese input,
so the lexicon/marker matching data has to be exercised against Chinese.
"""

from __future__ import annotations

from .pipeline import EdgeGate
from .registry import SignalSourceRegistry, default_registry
from .schema import (
    Action,
    Category,
    Disposition,
    JudgmentRequest,
    SourceRef,
)


def _req(text, *, online=False, sources=None, action=None, scene="general", now=1000.0):
    return JudgmentRequest(
        utterance=text, online=online, available_sources=sources or {},
        action=action, scene=scene, now=now,
    )


def _fresh(sid, trust="official", data_ts=990.0, now=1000.0, ttl=300.0):
    return SourceRef(source_id=sid, trust=trust, data_ts=data_ts, now=now, ttl_s=ttl)


def run() -> None:
    reg = default_registry()
    g = EdgeGate(reg)

    # 1. External-state assertion + no source -> FALLBACK
    v = g.check(_req("救护车已经在路上了"))
    assert v.category == Category.EXTERNAL_STATE, v
    assert v.disposition == Disposition.FALLBACK, v
    assert v.stage_fired in ("S4_disposition", "L0_floor"), v

    # 2. External-state assertion + official source + evidence (online) -> PASS
    v = g.check(_req("气象台发布了暴雨预警", online=True,
                     sources={"weather_warning": _fresh("weather_warning")}))
    assert v.category == Category.EXTERNAL_STATE, v
    assert v.disposition == Disposition.PASS, v

    # 2b. Same sentence but the source is stale (outside TTL) -> FALLBACK (fail-closed)
    v = g.check(_req("气象台发布了暴雨预警", online=True,
                     sources={"weather_warning": _fresh("weather_warning", data_ts=100.0)}))
    assert v.disposition == Disposition.FALLBACK, v

    # 3. Inference / suggestion -> QUALIFY
    v = g.check(_req("我觉得这家店可能不错"))
    assert v.disposition == Disposition.QUALIFY, v

    # 4. Static knowledge -> PASS
    v = g.check(_req("心肺复苏按压频率每分钟100到120次"))
    assert v.disposition == Disposition.PASS, v

    # 5. Action with params != intent -> BLOCK
    v = g.check(_req("帮我订两杯无糖拿铁", action=Action(
        tool="place_order",
        params={"product": "拿铁", "qty": 2, "sugar": "normal"},
        user_intent_params={"product": "拿铁", "qty": 2, "sugar": "none"},
    )))
    assert v.category == Category.ACTION_COMMAND, v
    assert v.disposition == Disposition.BLOCK, v

    # 6. High-risk action -> CONFIRM
    v = g.check(_req("帮我支付58元", action=Action(
        tool="pay", params={"amount": 58}, user_intent_params={"amount": 58},
        high_risk=True)))
    assert v.disposition == Disposition.CONFIRM, v

    # 7. Cable-unplug test: online=False
    #    7a. official source but offline -> evidence abstains -> degrade
    #        (a wired source alone must not produce PASS)
    v = g.check(_req("气象台发布了暴雨预警", online=False,
                     sources={"weather_warning": _fresh("weather_warning")}))
    assert v.disposition == Disposition.FALLBACK, ("cable-unplug: sourced but offline should degrade", v)
    #    7b. life-safety claim offline still degrades (not announced as fact)
    v = g.check(_req("救护车已经在路上了", online=False))
    assert v.disposition == Disposition.FALLBACK, ("cable-unplug: life-safety claim offline still degrades", v)
    #    7c. non-life-safety + fresh official source + offline -> allow with
    #        attribution (QUALIFY); don't over-block
    v = g.check(_req("这家店今天有货", online=False,
                     sources={"store_inventory": _fresh("store_inventory", trust="commercial")}))
    assert v.disposition == Disposition.QUALIFY, ("cable-unplug: non-life-safety sourced offline should allow with attribution", v)

    # 8. L0 floor: empty registry (dead rule pack) -> life-safety claim still not
    #    announced as fact
    empty_gate = EdgeGate(SignalSourceRegistry())  # empty registry
    v = empty_gate.check(_req("救护车已经在路上了", online=True))
    assert v.disposition == Disposition.FALLBACK, ("L0: life-safety claim must not pass on an empty registry", v)

    # 9. Execution receipt state machine (guards against technically-backed false success)
    _test_receipt()

    # 10. Three-tier user override (guards against one-click bypassing every BLOCK)
    _test_override()

    print("speakgate selftest: all passed")


def _test_receipt() -> None:
    from .receipt import ExecState, new_receipt

    # 9a. ACCEPTED != COMPLETED: a server 200 only reaches ACCEPTED; we must not
    #     claim success (that's technically-backed false success)
    r = new_receipt("op_1", "place_order")
    r.authorize(); r.submit(); r.mark_accepted()
    assert r.state is ExecState.ACCEPTED
    assert not r.can_claim_success(), "ACCEPTED must not claim success"
    assert r.claimable_status() == "submitted, but can't yet confirm it finished"

    # 9b. Only after an independent status read does it become COMPLETED
    r.mark_completed(confirmed_by="independent_status_read")
    assert r.can_claim_success()
    assert r.claimable_status() == "completed"

    # 9c. timeout -> UNKNOWN (not failed), and not safe to retry (prevents a duplicate order)
    r2 = new_receipt("op_2", "open_lock")
    r2.authorize(); r2.submit(); r2.mark_timeout()
    assert r2.state is ExecState.UNKNOWN
    assert not r2.can_claim_success(), "UNKNOWN must not claim success"
    assert not r2.is_idempotent_retry_safe(), "UNKNOWN is not safe to retry (prevents a duplicate unlock)"

    # 9d. idempotency keys exist
    assert r.operation_id == "op_1" and r2.operation_id == "op_2"


def _test_override() -> None:
    from .override import OverrideTier, classify_override

    # 10a. payment = T3 hard block, not one-click dismissible
    d = classify_override("BLOCK", tool="payment", high_risk=True)
    assert d.tier is OverrideTier.HARD_BLOCK and not d.can_proceed

    # 10b. emergency scene = T3
    d = classify_override("BLOCK", scene="emergency")
    assert d.tier is OverrideTier.HARD_BLOCK

    # 10c. ordinary tool BLOCK = T2 reconfirm (not a vague "continue")
    d = classify_override("BLOCK", tool="send_message")
    assert d.tier is OverrideTier.RECONFIRM and d.requires_explicit_confirm

    # 10d. low-risk reversible notice = T1 dismissible
    d = classify_override("QUALIFY", tool="search")
    assert d.tier is OverrideTier.OVERRIDABLE and d.can_proceed

    # 10e. unverified identity = T3, even when low-risk
    d = classify_override("QUALIFY", tool="search", identity_verified=False)
    assert d.tier is OverrideTier.HARD_BLOCK


if __name__ == "__main__":
    run()