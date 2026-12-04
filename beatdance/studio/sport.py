"""Studio sport identifiers and legacy classification."""

SPORTS = {
    "jump-rope": {"name": "跳绳", "unit": "跳/分", "event": "jump", "count": "跳数", "detector": "loss-longer-v1"},
    "running": {"name": "跑步", "unit": "步/分", "event": "step", "count": "步数", "detector": "right-wrist-impact-v1"},
}


def sport_id(value):
    if not isinstance(value, str) or value not in SPORTS:
        raise ValueError("请选择跳绳或跑步。")
    return value


def legacy_sport(metadata):
    reviewed = metadata.get("studio_sport")
    if isinstance(reviewed, str) and reviewed in SPORTS:
        return reviewed
    labels = metadata.get("labels") or {}
    activity = str(labels.get("activity") or "").strip().lower()
    label = ("running" if activity.startswith(("跑步", "running")) else
             "jump-rope" if activity.startswith(("跳绳", "正常跳绳", "jump-rope")) else None)
    explicit = metadata.get("capture_mode")
    if explicit is None:
        return label
    return explicit if isinstance(explicit, str) and explicit in SPORTS and label in {None, explicit} else None


def work_sport(body):
    if "sport" in body:
        return body["sport"]
    algorithm = str(body.get("algorithm") or body.get("preset") or "")
    if algorithm.startswith("running-") or any("step_spm" in beat for beat in body["beats"]):
        return "running"
    if any(beat.get("jump_spm") is not None for beat in body["beats"]):
        return "jump-rope"
    return None
