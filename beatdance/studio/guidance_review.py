"""Review recorded musical intent and browser receipts on the take timeline."""

from bisect import bisect_left
from statistics import median

from infra.evaluation import evaluate_events

from .continuous import CONTINUOUS_VERSIONS, VERSION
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


def nearest_beats(actions, beats):
    """Assign each action to its nearest pulse and keep the closest action per pulse."""
    grid = sorted(beats, key=lambda beat: beat["time_s"])
    times = [beat["time_s"] for beat in grid]
    pairs, unmatched = {}, []
    for stamp in sorted(actions):
        i = bisect_left(times, stamp)
        candidates = [j for j in (i - 1, i) if 0 <= j < len(times)]
        if not candidates:
            unmatched.append(stamp)
            continue
        index = min(candidates, key=lambda j: abs(stamp - times[j]))
        previous = pairs.get(index)
        tolerance = min(.42, 30 / grid[index]["bpm"]) if grid[index]["bpm"] else .42
        if abs(stamp - times[index]) > tolerance + 1e-9:
            unmatched.append(stamp)
        elif previous is None or abs(stamp - times[index]) < abs(previous - times[index]):
            if previous is not None:
                unmatched.append(previous)
            pairs[index] = stamp
        else:
            unmatched.append(stamp)
    result = [{"time": stamp, "kind": "false_positive", "predicted_time": stamp,
               "truth_time": None, "offset_seconds": None} for stamp in unmatched]
    for index, beat in enumerate(grid):
        stamp = pairs.get(index)
        at = beat["time_s"]
        result.append({"time": at if stamp is None else stamp, "number": beat["number"],
                       "kind": "false_negative" if stamp is None else "matched", "predicted_time": stamp,
                       "truth_time": at, "offset_seconds": None if stamp is None else stamp - at})
    return sorted(result, key=lambda pair: pair["time"])


def review_spans(events, end):
    starts = {"motion": (0., "listening"), "player": (0., "available")}
    spans = []
    flags = {"connected": True, "audio": True, "paused": False, "muted": False}

    def change(axis, at, state):
        start, old = starts[axis]
        if old != state:
            if at > start:
                spans.append({"axis": axis, "start_s": start, "end_s": at, "state": old})
            starts[axis] = at, state

    for event in events:
        at, kind = event["at_s"], event["kind"]
        guidance = event.get("guidance", {})
        if guidance.get("axis") == "motion":
            change("motion", at, guidance["reason"])
        if kind == "mute":
            flags["muted"] = event["muted"]
        elif kind == "transport":
            reason = event["reason"]
            if reason == "controller_disconnected":
                flags.update(connected=False, audio=False)
            elif reason == "controller_reconnected":
                flags["connected"] = True
            elif reason in {"audio_suspended", "audio_resumed"}:
                flags["audio"] = reason == "audio_resumed"
            elif reason in {"pause", "resume"}:
                flags["paused"] = reason == "pause"
            elif reason == "end":
                break
        else:
            continue
        state = ("paused" if flags["paused"] else "player_interrupted" if not (flags["connected"] and flags["audio"])
                 else "muted" if flags["muted"] else "available")
        change("player", at, state)
    for axis, (start, state) in starts.items():
        if end > start:
            spans.append({"axis": axis, "start_s": start, "end_s": end, "state": state})
    return sorted(spans, key=lambda span: span["start_s"])


def rejoin(matched, actions, start, end):
    offsets = {pair["predicted_time"]: pair for pair in matched if pair["kind"] == "matched"}
    times = [stamp for stamp in sorted(actions) if start <= stamp < end]
    streak, last = 0, None
    first_number = next((p["number"] for p in matched if p.get("truth_time") is not None
                         and times and p["truth_time"] >= times[0] - RECOVERY_S), None)
    for stamp in times:
        pair = offsets.get(stamp)
        if pair and abs(pair["offset_seconds"]) <= RECOVERY_S:
            number = pair["number"]
            streak = streak + 1 if last == number - 1 else 1
            last = number
            if streak == RECOVERY_ACTIONS:
                return {"start_s": start, "end_s": stamp, "beats_to_return": number - first_number + 1, "verified": True}
        else:
            streak, last = 0, None
    return {"start_s": start, "end_s": None, "beats_to_return": None, "verified": False}


def continuous_review(take, receipts, playback):
    events = take["events"]
    end = events[-1]["at_s"] if events else 0.
    spans = review_spans(events, end)
    superseded = {event["supersedes"] for event in events if "supersedes" in event}
    actions, beats, markers = [], [], []
    for event in events:
        kind, seq = event["kind"], event["seq"]
        if kind == "confirmation" and event.get("guidance"):
            actions.append({**event["guidance"], "take_segment": event["segment"], "time_s": event["estimate_s"],
                            "confirmed_s": event["at_s"], "seq": seq})
        elif kind in {"beat", "missed"} and seq not in superseded:
            beat = event["beat"]
            at = beat["target_s"]
            cutoff = receipts.get((seq, "cutoff"), {})
            missed = receipts.get((seq, "missed"), {})
            if kind == "missed":
                status = "missed"
            elif cutoff.get("cancelled"):
                status = "cancelled"
            elif (seq, "scheduled") in receipts:
                status = "scheduled"
            else:
                status = missed.get("reason") or ("missed" if missed else "unknown")
            beats.append({"time_s": at, "bpm": beat["drum_bpm"], "status": status, "seq": seq,
                          "section": beat["epoch"], "number": beat["number"], "bar": beat["bar"], "beat": beat["beat"]})
        elif kind in {"guidance", "mark", "mute", "transport"}:
            reason = (event.get("guidance", {}).get("reason") or event.get("reason") or event.get("label")
                      or ("mute" if event.get("muted") else "unmute"))
            markers.append({**event.get("guidance", {}), "time_s": event["at_s"], "reason": reason})
    times = [action["time_s"] for action in actions if action["eligible"]]
    usable = [beat for beat in beats if beat["status"] not in {"cancelled"} and beat["time_s"] < end]
    matches = nearest_beats(times, usable)
    played = nearest_beats(times, [beat for beat in usable if beat["status"] == "scheduled"])
    episodes = []
    motion = [span for span in spans if span["axis"] == "motion"]
    for previous, following in zip(motion, motion[1:]):
        if previous["state"] == "motion_stopped" and following["state"] == "moving":
            # The transition is logged when the first confirmation arrives.
            start = next((a["time_s"] for a in actions if a["eligible"] and
                          following["start_s"] <= a["confirmed_s"] < following["end_s"]), following["start_s"])
            episodes.append(rejoin(played, times, start, following["end_s"]))
    version = take["snapshot"]["guidance_version"]
    progress = {}
    if version != VERSION:
        progress = {
            "phases": [event for event in events if event["kind"] == "guide_phase"],
            "forecasts": [event for event in events if event["kind"] == "rhythm_forecast"],
        }
    return {"version": version, "actions": actions, "beats": sorted(beats, key=lambda beat: beat["time_s"]),
            "initial": next((marker for marker in markers if marker["reason"] == "entry"), None),
            "markers": markers, "matches": matches, "recoveries": episodes, "playback": playback, "spans": spans,
            **progress}


def take_review(take):
    if take["status"] == "recording" or not take["snapshot"].get("guidance_version"):
        return None
    receipts = {(row["seq"], row["kind"]): row for row in take["receipts"]}
    playback, _ = active_beats(take)
    if take["snapshot"]["guidance_version"] in CONTINUOUS_VERSIONS:
        return continuous_review(take, receipts, playback)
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
