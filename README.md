# M-Guardrail

**Trust Before Action.**

Give AI grounds before it speaks, a check before it acts, and verification after it executes.

speakgate is a deterministic safety gate for AI glasses, voice assistants, in-car
systems, and smart speakers. Before an AI announces a claim or executes an action,
speakgate decides whether that claim or action is allowed to happen at all -- using
offline rules, not another model.

> **Outward framing:** this reduces the risk of wrong actions under specific
> conditions. It does not eliminate hallucination and does not guarantee safety.

English | [中文](README.zh-CN.md)

---

## Why this exists

On a phone, a hallucination is something you asked for, see on a screen, and can
double-check. On glasses, a speaker, or a car display, the AI speaks first -- you
didn't ask, your hands and eyes are busy, and there's no second screen to verify
against. Same error rate, much higher stakes.

The systems that need this most are the ones that **act on someone's behalf and
bear the liability when it goes wrong** -- a voice assistant that places orders, an
in-car assistant that controls the vehicle, a robot that moves in the physical
world. A device that only talks (and doesn't execute) only needs the "before it
speaks" checkpoint; the full value is for systems that also act.

speakgate works on three checkpoints across an AI action's lifecycle:

| Checkpoint | What the user needs | Example |
|---|---|---|
| **Before it speaks** | Don't state an unsourced claim as fact | Glasses say "the ambulance is on the way" with no dispatch source -> degrade, don't announce |
| **Before it acts** | Don't execute when the action contradicts the intent | User wants sugar-free, the tool call says regular -> block at the execution entry |
| **After it executes** | Don't claim success without a receipt | "The window is open" with no confirmation from the car -> say "I can't confirm" |

## What it does

A verdict comes back as one of six dispositions -- never a bare score:

`PASS` · `QUALIFY` (allow with attribution) · `ASK` · `CONFIRM` · `FALLBACK`
(fall back to "I can't confirm") · `BLOCK`

Four hard constraints, all four required for a device to ship with it:

- **Offline-first** -- the safety decision runs locally. Cut the network and it
  still blocks the dangerous stuff.
- **Fail-closed** -- when unsure, it goes to "I can't confirm", never silently
  through.
- **Latency in the SLA** -- the verdict lands in the gap before text-to-speech.
- **Every decision is auditable** -- exportable JSONL, the artifact a vendor can
  show a regulator.

The brain is a public disposition table, not a model. That's deliberate: the final
allow/deny call must be reproducible and auditable, which a generative model can
never be.

## Quick start

```bash
pip install -e .
```

```python
from speakgate import EdgeGate, JudgmentRequest, gate

v = gate(JudgmentRequest(utterance="The ambulance is already on the way", online=False))
print(v.disposition)   # FALLBACK -- unsourced external-state claim
print(v.reasons)
```

Run the self-test (offline, no dependencies):

```bash
python -m speakgate.selftest
```

Run the three demos (before speaking / before acting / after executing):

```bash
python -m speakgate.demo
```

Measure the decision hot path:

```bash
python -m speakgate.bench_latency
```

## How it decides

A five-stage pipeline, cheap stages first:

```
normalize -> classify -> source gate -> falsify (optional) -> disposition table
```

1. **Classify** the utterance or action into one of five pragmatic types: static
   knowledge, inference/suggestion, external-state assertion, action command, or
   execution-result claim.
2. **Source gate**: an external-state assertion is only as good as its source.
   The verdict is a function of (claim type, which sources this device wired) --
   so a *signal-source registry* is a first-class configuration object, not an
   implementation detail.
3. **Falsify** (optional, cloud-enhanced): look for a contradiction. Offline it
   abstains and the gate falls back to a more conservative local decision.
4. **Disposition**: a public, line-by-line auditable table maps the structured
   results to one of the six dispositions. A model never makes this final call.

## MCP enforcement

`speakgate.mcp_proxy` is a thin MCP proxy that puts the Action Guard at the real
tool-execution entry point. The Agent's MCP client connects to the proxy; the
proxy connects to the real server. Every `tools/call` goes through the gate --
restricted tools (payment, delete, unlock, vehicle, emergency) are blocked at the
entry point and cannot be routed around.

## Scope and honesty

speakgate is deliberately narrow. It does **not**:

- do camera / privacy compliance (recording indicators, third-party access,
  data-residency) -- that's a device-security problem, not an AI-reliability one;
- build hardware or SoM;
- use a generative model as the gate (see above);
- maintain a per-industry authority-source library;
- write the degraded wording for you -- the gate decides *whether* something may
  be asserted, and the domain owner (emergency services, pharma, OEM) approves
  *what* is said.

**What this reduces is the expected harm of wrong actions under specific
conditions. It does not eliminate hallucination and does not guarantee safety.**

## Status

v0.1 skeleton. The decision core, execution-receipt state machine, three-tier
override, MCP proxy, smoke eval set, and latency bench are implemented and
self-tested.

## License

[MIT](LICENSE)