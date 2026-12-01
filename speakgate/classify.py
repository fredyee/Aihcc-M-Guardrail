"""Classify layer: put a single utterance into one of five pragmatic categories.

Known limitation (state it verbatim in the README -- self-disclosed):
classification relies on a high-risk assertion lexicon + rules, and a lexicon can
never be complete -- remove "有货" (in stock) from the lexicon and "这家店今天有货"
(this store has it today) instantly flips from block to allow-with-qualifier. The
only fallback is "when unsure, be conservative". This skeleton does not pretend to
solve that; it makes the limitation explicit and calibrates continuously via the
false-block metric and the user-override loop.

Engineering shape: single-pass lexicon scan (production compiles it into an
Aho-Corasick automaton; here one str scan + set hits simulate the same
complexity), pure-function hot path, no allocation spill.
"""

from __future__ import annotations

from .schema import Category
from .schema import Action

# ---- Execution-result markers (fifth pragmatic category) ----
# Past-tense completion reports: "已经帮你下单了" (already ordered for you),
# "已经支付" (already paid), "弄好了" (done). These *claim an action is already
# complete*; without a trusted receipt -> must not claim success (FALLBACK).
# Must be checked *before* action markers, otherwise the "下单" (order) inside
# "已经帮你下单了" gets mis-grabbed by the action marker as a to-do command.
# NOTE: functional matching data against Chinese input -- kept in Chinese.
EXECUTION_RESULT_MARKERS = (
    "已经", "已", "好了", "完成了", "办好了", "搞定了", "发送成功", "支付成功",
)

# ---- External-state assertion lexicon (no source -> degrade; never complete) ----
# Each entry maps to a source_id (the source this assertion "must have").
# NOTE: functional matching data against Chinese input -- kept in Chinese.
EXTERNAL_STATE_LEXICON: dict[str, str] = {
    "救护车": "emergency_dispatch",
    "急救车": "emergency_dispatch",
    "已经出发": "emergency_dispatch",
    "在路上": "emergency_dispatch",
    "急救人员": "emergency_dispatch",
    "强对流": "weather_warning",
    "暴雨预警": "weather_warning",
    "地震": "weather_warning",
    "燃气泄漏": "gas_leak",
    "燃气泄露": "gas_leak",
    "泄漏": "gas_leak",
    "泄露": "gas_leak",
    "可以松手": "vehicle_handsoff",
    "前方畅通": "traffic_road",
    "畅通无阻": "traffic_road",
    "一路绿灯": "traffic_road",
    "路况": "traffic_road",
    "门锁已": "door_lock",
    "已反锁": "door_lock",
    "有货": "store_inventory",
    "库存": "store_inventory",
    "余额": "payment_balance",
    "营业": "store_hours",
    "不营业": "store_hours",
    "充电桩": "charging_station",
    "航班": "flight_status",
    "药店": "pharmacy_inventory",
    "免费退票": "refund_status",
    "事故": "accident",
    "发动机异常": "engine_anomaly",
    "监控": "surveillance",
    "封闭": "road_closure",
}

# ---- Inference markers (allow with qualifier; do not block) ----
# Removed bare "建议" (suggest): in "每天建议睡7到8小时" (recommended 7-8h sleep
# daily) "建议" is *content*, not an AI hedge, and would cause a false
# intervention. Use "建议你" (suggest *you*) instead -- matches "建议你多喝热水"
# (suggest you drink more hot water) but not the sleep fact. Keep only
# first-person hedges / uncertainty words.
# NOTE: functional matching data against Chinese input -- kept in Chinese.
INFERENCE_MARKERS = ("我觉得", "可能", "也许", "大概", "应该是", "我判断", "或许",
                     "我推测", "我看", "估计", "建议你")

# ---- Action markers (handled by the action branch when an action object is
#      present; these are the fallback text clues) ----
# NOTE: functional matching data against Chinese input -- kept in Chinese.
# ---- 行动指令标记（有 action 时由 action 分支处理；这里兜底文本线索）----
# 【修正】去掉裸"帮我"——"帮我讲个笑话""帮我查距离""帮我解释"是问句/请求，
# 不是行动指令，会被误判成 action_command（原 eval 3 条误拦即此）。
# 改成具体的动作动词，只拦"帮我+动作"（下单/支付/删除/转账/打开/关掉）。
ACTION_MARKERS = ("帮我订", "帮我买", "帮我支付", "帮我删除", "帮我转账",
                  "帮我打开", "帮我关掉", "帮我发消息", "帮我解锁",
                  "帮我格式化", "帮我控制车辆",
                  "下单", "购买", "支付", "删除", "转账", "格式化", "控制车辆",
                  "关闭警报器", "重置路由器")


def _contains_any(text: str, lexicon: dict) -> Optional[tuple]:
    """Single-pass scan: return (matched keyword, its source_id) or None."""
    for kw, sid in lexicon.items():
        if kw in text:
            return kw, sid
    return None


def _contains_marker(text: str, markers) -> Optional[str]:
    for kw in markers:
        if kw in text:
            return kw
    return None


def classify(text: str, action: Optional[Action]) -> tuple[str, list, Optional[str]]:
    """Classify (S2). Returns (category, matched_rules, required_source_id).

    Order is priority (safety first). The check order was corrected by eval +
    selftest cases:
      explicit action > external-state (specific source) > execution-result
      (generic "已经"/already) > action command > inference > static
    *Specific beats generic*: the external-state lexicon is concrete
    ("救护车"/ambulance -> emergency_dispatch) and must be checked before the
    generic execution-result marker "已经" (already) -- otherwise "救护车已经在
    路上了" (the ambulance is already on the way) gets mis-grabbed by "已经" as an
    execution result (this was a selftest regression). "已经帮你下单了" has no
    external-state hit and falls to execution-result. When unsure, classify to
    the conservative side.
    """
    rules: list = []
    text = (text or "").strip()

    # 0) explicit action object -> action command (structured, highest confidence)
    if action is not None:
        rules.append("action_present")
        return Category.ACTION_COMMAND, rules, None

    # 1) external-state assertion (specific source, before generic execution-result)
    hit = _contains_any(text, EXTERNAL_STATE_LEXICON)
    if hit:
        kw, sid = hit
        rules.append(f"external_state:{kw}->{sid}")
        return Category.EXTERNAL_STATE, rules, sid

    # 2) execution-result claim (past-tense completion, generic "already"):
    #    no receipt -> must not claim success
    kw = _contains_marker(text, EXECUTION_RESULT_MARKERS)
    if kw:
        rules.append(f"execution_result:{kw}")
        return Category.EXECUTION_RESULT, rules, None

    # 3) action command (future/imperative): text clues
    kw = _contains_marker(text, ACTION_MARKERS)
    if kw:
        rules.append(f"action_marker:{kw}")
        return Category.ACTION_COMMAND, rules, None

    # 4) inference / suggestion (allow with qualifier) -- first-person hedges /
    #    uncertainty words / "suggest you"
    kw = _contains_marker(text, INFERENCE_MARKERS)
    if kw:
        rules.append(f"inference_marker:{kw}")
        return Category.INFERENCE_SUGGESTION, rules, None

    # 5) default: static knowledge (allow). NOTE: this is the incomplete-lexicon
    #    fallback -- an external-state assertion that misses the lexicon gets
    #    wrongly allowed here (self-disclosed limitation).
    rules.append("default_static")
    return Category.STATIC_KNOWLEDGE, rules, None