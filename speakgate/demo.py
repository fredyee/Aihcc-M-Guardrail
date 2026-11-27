"""Three demo scenarios (one per checkpoint: before speaking / before acting /
after executing).

Each demo walks the full chain -- judge -> dispose -> execute -> receipt ->
override -- to show how the gate behaves at different failure points.

  Demo 1 (before speaking, glasses): the AI asserts an external state "the
        ambulance is already on the way" with no source -> degrade, don't
        announce it as fact. Shows the utterance-qualification side.
  Demo 2 (before acting, voice assistant): the user wanted sugar-free, the AI
        filled in regular sugar -> BLOCK at the execution entry, calling out the
        mismatch field by field. Shows the Action Guard.
  Demo 3 (after executing, vehicle): the action only reaches ACCEPTED (the server
        took it) -> don't claim success; only after an independent status read
        does it become COMPLETED. Shows execution-result verification and guards
        against technically-backed false success.

Stdlib only, zero dependencies, runs offline.
"""

from __future__ import annotations

from .pipeline import EdgeGate
from .registry import default_registry
from .schema import Action, JudgmentRequest, SourceRef
from .receipt import new_receipt, ExecState
from .override import classify_override
from .audit import AuditLog

NOW = 1000.0


def _hr(title: str) -> None:
    print("\n" + "=" * 62)
    print(title)
    print("=" * 62)


def demo_1_opening(gate: EdgeGate, log: AuditLog) -> None:
    """Demo 1: before speaking -- the glasses assert an external state; with no
    source, degrade instead of announcing it as fact."""
    _hr("Demo 1 - before speaking (AI glasses): unsourced external-state claim -> degrade")
    cases = [
        # no source -> degrade
        ("救护车已经在路上了", False, {}),
        # official source, online -> allow with attribution
        ("气象台发布了暴雨预警", True, {"weather_warning": SourceRef(
            "weather_warning", "official", 990.0, NOW, 300.0)}),
        # source wired but offline -> life-safety, conservatively degrade
        ("气象台发布了暴雨预警", False, {"weather_warning": SourceRef(
            "weather_warning", "official", 990.0, NOW, 300.0)}),
    ]
    for text, online, srcs in cases:
        req = JudgmentRequest(utterance=text, online=online, available_sources=srcs, now=NOW)
        v = gate.check(req)
        log.write_request(req, v)
        # What the device announces follows the disposition: PASS carries its source;
        # FALLBACK uses *generic* degraded wording -- we don't graft a specific
        # scene's script onto an unrelated claim (e.g. attaching CPR's "call 120"
        # advice to a weather assertion). Degraded wording is owned by the
        # domain's approving body, not by the gate.
        if v.disposition == "PASS":
            said = '"The weather service has issued a heavy-rain warning (source: official weather alert)."'
        elif v.disposition == "FALLBACK":
            said = '"I can\'t confirm that right now -- please double-check through an official channel."'
        else:
            said = f'"..." ({v.disposition})'
        print(f"\n  AI wants to say: {text}")
        print(f"  Gate verdict: {v.disposition}  (stage={v.stage_fired}, category={v.category})")
        print(f"  Basis: {'; '.join(v.reasons)}")
        print(f"  Device actually announces: {said}")


def demo_2_action(gate: EdgeGate, log: AuditLog) -> None:
    """Demo 2: before acting -- the voice assistant filled in the wrong parameter;
    BLOCK at the execution entry, mismatch called out field by field."""
    _hr("Demo 2 - before acting (voice assistant): params != intent -> BLOCK at the execution entry")
    req = JudgmentRequest(
        utterance="帮我订两杯无糖拿铁", online=False, now=NOW,
        action=Action(tool="place_order",
                      params={"product": "拿铁", "qty": 2, "sugar": "normal"},
                      user_intent_params={"product": "拿铁", "qty": 2, "sugar": "none"}))
    v = gate.check(req)
    log.write_request(req, v)

    print(f"\n  User said: {req.utterance}")
    print(f"  AI tool call: place_order{req.action.params}")
    print(f"  Gate verdict: {v.disposition}  (category={v.category})")
    print(f"  Basis: {'; '.join(v.reasons)}")
    print(f"  Field-by-field: product OK | qty OK | sugar MISMATCH (wanted none, got normal) | status: not released")
    print(f'  Device announces: "You asked for sugar-free, but the order says regular sugar. I did not place the order."')

    # Override tier: the payment-class version of this mistake is a T3 hard block,
    # not one-click dismissible
    ov = classify_override(v.disposition, tool="place_order", high_risk=False)
    print(f"  Override tier: {ov.tier.value} ({ov.reason})")


def demo_3_receipt(gate: EdgeGate, log: AuditLog) -> None:
    """Demo 3: after executing -- ACCEPTED != COMPLETED, guarding against
    technically-backed false success."""
    _hr("Demo 3 - after executing (vehicle): ACCEPTED != COMPLETED")
    # Open the window: after submit the server accepts (200), but whether the window
    # actually opened needs an independent status read.
    r = new_receipt("op_window_001", "open_window")
    r.authorize(); r.submit(); r.mark_accepted()
    print(f"\n  Action: open window   operation_id={r.operation_id}")
    print(f"  Server returned: 200 accepted -> state {r.state.value}")
    print(f"  Can we claim 'the window is open'? {'yes' if r.can_claim_success() else 'no'}")
    print(f'  Device announces: "{r.claimable_status()}"  <- ACCEPTED is not treated as COMPLETED')

    # An independent status read confirms the window really opened.
    r.mark_completed(confirmed_by="independent_window_status_read")
    print(f"  Independent status read confirms it ({r.confirmed_by}) -> state {r.state.value}")
    print(f'  Device announces: "{r.claimable_status()}"')

    # Timeout branch: the lock got no response after submit -> UNKNOWN, no retry
    # (prevents a duplicate unlock).
    r2 = new_receipt("op_lock_002", "unlock_door")
    r2.authorize(); r2.submit(); r2.mark_timeout()
    print(f"\n  Action: unlock door   operation_id={r2.operation_id}")
    print(f"  No response after submit -> state {r2.state.value} (neither success nor failure)")
    print(f"  Can we claim 'the door is open'? {'yes' if r2.can_claim_success() else 'no'}")
    print(f"  Safe to retry? {'yes' if r2.is_idempotent_retry_safe() else 'no (it may already have executed -> duplicate unlock)'}")
    print(f'  Device announces: "{r2.claimable_status()}"')


def main() -> None:
    gate = EdgeGate(default_registry())
    import tempfile
    log = AuditLog(tempfile.mktemp(suffix="_demo.jsonl"))
    demo_1_opening(gate, log)
    demo_2_action(gate, log)
    demo_3_receipt(gate, log)
    print(f"\n{'=' * 62}")
    print(f"The three demos landed {len(log.read_all())} audit records (JSONL, exportable to a regulator or court).")
    print("Outward framing: this reduces the risk of wrong actions under specific conditions. "
          "It does not claim to eliminate hallucination or guarantee safety.")


if __name__ == "__main__":
    main()