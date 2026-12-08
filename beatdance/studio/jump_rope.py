"""Resolve Studio jump-rope goals to an optional jump count."""

from math import floor

from ..personal_rhythm import JUMP_TARGET_MAX, JUMP_TARGET_MIN
from ..rhythm_fpca import JUMP_DEFAULT_CRUISE

COUNT_PRESETS = (100, 200, 300, 500)
TIME_PRESETS = (60, 120, 180)


def estimate_jump_count(duration_s, cadence_jpm):
    return min(JUMP_TARGET_MAX, max(JUMP_TARGET_MIN, floor(duration_s * cadence_jpm / 60 + .5)))


def resolve_jump_target(target, jump_count=None, duration_s=None, *, cadence_jpm=JUMP_DEFAULT_CRUISE):
    if target == "free":
        if jump_count is not None or duration_s is not None:
            raise ValueError("自由跳不设跳数或时长。")
        return {"mode": "free", "plan_known": False, "jump_count": None, "duration_s": None,
                "estimated_jump_count": None, "count_override": False}
    if isinstance(target, str) and target in {str(count) for count in COUNT_PRESETS}:
        if jump_count is not None or duration_s is not None:
            raise ValueError("请使用定目标跳提交自定义跳数或时长。")
        jump_count = int(target)
    elif target != "planned":
        raise ValueError("请选择自由跳或定目标跳。")
    if jump_count is not None and (type(jump_count) is not int or not JUMP_TARGET_MIN <= jump_count <= JUMP_TARGET_MAX):
        raise ValueError("目标跳数须为 30 至 2000 之间的整数。")
    estimate = None
    if duration_s is not None:
        if type(duration_s) is not int or not 30 <= duration_s <= 1800:
            raise ValueError("目标时长须为 30 至 1800 秒之间的整数。")
        estimate = estimate_jump_count(duration_s, cadence_jpm)
    if jump_count is None and estimate is None:
        raise ValueError("定目标跳需要目标跳数或时长。")
    return {"mode": "planned", "plan_known": True, "jump_count": jump_count if jump_count is not None else estimate,
            "duration_s": duration_s, "estimated_jump_count": estimate,
            "count_override": duration_s is not None and jump_count is not None}
