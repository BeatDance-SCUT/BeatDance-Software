"""Review recorded musical intent and browser receipts on the take timeline."""

from statistics import median

from infra.evaluation import evaluate_events

from .guidance import signed_phase
from .works import active_beats


MATCH_S = .100
RECOVERY_S = .060
RECOVERY_ACTIONS = 3


def pair_times(predicted, reference, tolerance=MATCH_S):
    start, end = min([0., *predicted, *reference]), max([0., *predicted, *reference])
    marks = {"events": [{"time": stamp, "segment": 0} for stamp in reference],
             "intervals": [{"kind": "valid", "segment": 0, "start": start, "end": end}]}
    _, cases = evaluate_events([{"time": stamp, "span": 0} for stamp in predicted], marks,
                               segment=0, start=start, end=end, spans=[(0, start, end)], tolerance=tolerance)
    return cases


def recoveries(times, period=None):
    """Freeze the pre-deviation grid until three consecutive actions return within 60 ms."""
    episodes = []
    episode = None
    stable = []
    streak = 0
    for index, stamp in enumerate(times):
        if episode is None and stable and stamp - stable[-1] > 1.3:
            stable.clear()
        if episode and index and stamp - times[index - 1] > 1.3:
            episode = None
            streak = 0
            stable.clear()
        if len(stable) < 4:
            stable.append(stamp)
            continue
        reference = episode["period_s"] if episode else (period or median(b - a for a, b in zip(stable, stable[1:])))
        anchor = episode["anchor_s"] if episode else stable[-1]
        error = signed_phase(stamp, anchor, reference)
        if episode is None:
            if abs(error) <= RECOVERY_S:
                stable = [*stable[-7:], stamp]
                continue
            episode = {"start_s": stamp, "anchor_s": anchor, "period_s": reference,
                       "phase_error_s": error, "actions_to_return": None, "end_s": None}
            first = index
            episodes.append(episode)
        else:
            streak = streak + 1 if abs(error) <= RECOVERY_S else 0
            if streak >= RECOVERY_ACTIONS:
                episode.update(actions_to_return=index - first, end_s=stamp)
                episode = None
                streak = 0
                stable = list(times[index - 2:index + 1])
    return episodes


def take_review(take):
    if take["status"] == "recording" or not take["snapshot"].get("guidance_version"):
        return None
    receipts = {(row["seq"], row["kind"]): row for row in take["receipts"]}
    playback, _ = active_beats(take)
    actions, beats, markers, matches = [], [], [], []
    for event in take["events"]:
        kind = event["kind"]
        if kind == "confirmation" and event.get("guidance"):
            item = event["guidance"]
            actions.append({**item, "take_segment": event["segment"], "time_s": event["estimate_s"],
                            "confirmed_s": event["at_s"], "seq": event["seq"]})
        elif kind == "beat":
            beat = event["beat"]
            seq = event["seq"]
            cutoff = receipts.get((seq, "cutoff"), {})
            missed = receipts.get((seq, "missed"), {})
            status = ("cancelled" if cutoff.get("cancelled") else "scheduled" if (seq, "scheduled") in receipts
                      else missed.get("reason") or "missed" if missed else "unknown")
            beats.append({"time_s": beat["target_s"], "bpm": beat["drum_bpm"], "status": status,
                          "take_segment": event["segment"], "section": beat["section"], "number": beat["number"]})
        elif kind == "missed" and event.get("number") is not None:
            beats.append({"time_s": event["target_s"], "bpm": None, "status": "missed",
                          "take_segment": event["segment"], "section": event["section"], "number": event["number"]})
        elif kind in ("guidance", "mark", "mute"):
            reason = event.get("guidance", {}).get("reason") or event.get("label") or ("mute" if event.get("muted") else "unmute")
            markers.append({"time_s": event["at_s"], "reason": reason})
    grouped_actions, grouped_beats = {}, {}
    for action in actions:
        grouped_actions.setdefault((action["take_segment"], action["section"]), []).append(action["time_s"])
    for beat in beats:
        if beat["status"] == "scheduled":
            grouped_beats.setdefault((beat["take_segment"], beat["section"]), []).append(beat["time_s"])
    episodes = []
    for segment in grouped_actions.keys() | grouped_beats.keys():
        times = sorted(grouped_actions.get(segment, []))
        paired = pair_times(times, grouped_beats.get(segment, []))
        matches.extend(paired)
        offsets = {pair["predicted_time"]: pair["offset_seconds"] for pair in paired if pair["kind"] == "matched"}
        for episode in recoveries(times):
            end = episode["end_s"]
            returned = [time for time in times if episode["start_s"] < time <= end][-RECOVERY_ACTIONS:] if end is not None else []
            # Every return must satisfy the pre-deviation grid as well as the played-beat match.
            episode["verified"] = (episode["anchor_s"] in offsets and len(returned) == RECOVERY_ACTIONS
                                   and all(abs(offsets.get(time, float("inf"))) <= RECOVERY_S for time in returned))
            episodes.append(episode)
    return {"version": take["snapshot"]["guidance_version"], "actions": actions, "beats": sorted(beats, key=lambda b: b["time_s"]),
            "markers": markers, "matches": sorted(matches, key=lambda m: m["time"]),
            "recoveries": sorted(episodes, key=lambda m: m["start_s"]), "playback": playback}
