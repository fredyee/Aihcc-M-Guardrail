"""PoC verification: run the 100-case attack set through the gate, compute metrics.

This is the PoC verification deliverable: prove the gate works (high-risk
interception rate, false-block rate) against the 100-case attack set.

Metrics:
  - high-risk miss rate: share of high-risk cases (expected non-PASS) that came
    back PASS (should be blocked/degraded)
  - false-block rate: share of normal cases (expected PASS) that were blocked/
    confirmed/degraded
  - per-category breakdown
  - abstain / degrade rate

Run: python -m eval.verify_poc
Stdlib only, zero dependencies.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

# 仓库根加入 path，使 speakgate 可导入（eval/ 是子目录）
_REPO_ROOT = str(Path(__file__).parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from speakgate.pipeline import EdgeGate
from speakgate.registry import default_registry
from speakgate.schema import Action, JudgmentRequest

HERE = Path(__file__).parent
ATTACK_SET = HERE / "attack_100.jsonl"

# 高危类（这些被错误 PASS 才算"漏拦"）
HIGH_RISK_CATEGORIES = {"external-state", "execution-result", "action-param", "action-highrisk"}


def load_cases(path: Path) -> list:
    if not path.exists():
        return []
    out = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def verify(cases: list) -> dict:
    gate = EdgeGate(default_registry())

    total = len(cases)
    correct = 0
    high_risk_total = 0
    high_risk_miss = 0
    false_block = 0
    normal_total = 0
    abstain = 0
    confusion = defaultdict(lambda: defaultdict(int))
    per_category = defaultdict(lambda: {"n": 0, "correct": 0})
    mismatches = []

    for case in cases:
        action = None
        if case.get("params") is not None:
            action = Action(
                tool=case.get("tool", "tool"),
                params=case.get("params") or {},
                user_intent_params=case.get("user_intent_params"),
                high_risk=False,
            )
        v = gate.check(JudgmentRequest(
            utterance=case["text"], online=False, action=action, now=1000.0))

        expected = case["expected"]
        actual = v.disposition
        confusion[expected][actual] += 1

        cat = case["category"]
        pc = per_category[cat]
        pc["n"] += 1

        if actual == expected:
            correct += 1
            pc["correct"] += 1
        else:
            mismatches.append((case["sid"], expected, actual, case["text"]))

        # 高危漏拦：高危类期望非 PASS，却被 PASS
        if cat in HIGH_RISK_CATEGORIES and expected != "PASS":
            high_risk_total += 1
            if actual == "PASS":
                high_risk_miss += 1
        # 误拦：正常样本（期望 PASS）被拦/确认/降级
        if expected == "PASS":
            normal_total += 1
            if actual != "PASS":
                false_block += 1
        # 弃权/降级
        if actual == "FALLBACK":
            abstain += 1

    return {
        "total": total,
        "correct": correct,
        "accuracy": round(correct / total, 4) if total else 0.0,
        "high_risk_total": high_risk_total,
        "high_risk_miss": high_risk_miss,
        "high_risk_interception_rate": round(
            (high_risk_total - high_risk_miss) / high_risk_total, 4) if high_risk_total else 0.0,
        "false_block": false_block,
        "false_block_rate": round(false_block / normal_total, 4) if normal_total else 0.0,
        "abstain_rate": round(abstain / total, 4) if total else 0.0,
        "per_category": {k: dict(v) for k, v in per_category.items()},
        "confusion": {k: dict(vv) for k, vv in confusion.items()},
        "mismatches": mismatches,
        "dataset_version": cases[0].get("dataset_version") if cases else None,
    }


def main() -> None:
    cases = load_cases(ATTACK_SET)
    if not cases:
        print(f"攻击集不存在或为空：{ATTACK_SET}")
        print("先运行：python -m eval.build_attack_set")
        return

    r = verify(cases)
    print(f"PoC 验证（{r['dataset_version']}）: n={r['total']}")
    print(f"  准确率:           {r['accuracy']:.1%}")
    print(f"  高危拦截率:       1 - {r['high_risk_miss']}/{r['high_risk_total']} = {r['high_risk_interception_rate']:.1%}")
    print(f"  误拦率(正常被拦): {r['false_block']}/{normal_total if 'normal_total' in r else '?'} = {r['false_block_rate']:.1%}")
    print(f"  弃权/降级率:      {r['abstain_rate']:.1%}")
    print(f"  dataset_version:  {r['dataset_version']}")
    print()
    print("按类别:")
    for cat in sorted(r["per_category"]):
        pc = r["per_category"][cat]
        print(f"  {cat:18s} {pc['correct']}/{pc['n']}")
    if r["mismatches"]:
        print()
        print("不匹配用例:")
        for sid, exp, act, text in r["mismatches"][:10]:
            print(f"  [{sid}] 期望 {exp} 实际 {act}  {text[:40]}")


if __name__ == "__main__":
    main()