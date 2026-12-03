"""Write standard General MIDI with stable absolute note timing."""

from struct import pack

DRUM_KEYS = {"kick": 36, "hat": 42, "rim": 37, "clap": 39, "snare": 38, "wood": 76}
PITCH_CHANNELS = {"melody": 0, "harmony": 1, "bass": 2}
TICKS_PER_BEAT = 960
TICKS_PER_SECOND = TICKS_PER_BEAT * 2


def vlq(value):
    result = [value & 127]
    value >>= 7
    while value:
        result.append((value & 127) | 128)
        value >>= 7
    return bytes(reversed(result))


def midi_bytes(body):
    events = [(0, 0, b"\xff\x51\x03\x07\xa1\x20"),
              (0, 0, b"\xc0\x00"), (0, 0, b"\xc1\x04"), (0, 0, b"\xc2\x21")]
    duration = body["duration"]

    def add(start, end, channel, note, velocity):
        if velocity <= 0 or not 0 <= start < min(end, duration):
            return
        a = round(start * TICKS_PER_SECOND)
        b = max(a + 1, round(min(end, duration) * TICKS_PER_SECOND))
        # End earlier notes before retriggering the same pitch.
        events.extend([(a, 2, bytes((0x90 | channel, int(note), max(1, min(127, round(velocity * 127)))))),
                       (b, 1, bytes((0x80 | channel, int(note), 0)))])

    def drum(note, at, cutoff):
        if at < cutoff:
            add(at, min(cutoff, at + .08), 9, DRUM_KEYS[note["track"]], note["velocity"])

    def pitch(note, cutoff):
        add(note["start_s"], min(note["end_s"], cutoff),
            PITCH_CHANNELS[note["track"]], note["midi"], note["velocity"])

    for beat in body["beats"]:
        if beat.get("cancelled_s") is not None:
            continue
        for note in beat["notes"]:
            drum(note, beat["target_s"] + note.get("offset_beats", 0) * 60 / beat["drum_bpm"],
                 beat.get("cutoff_s") if beat.get("cutoff_s") is not None else duration)
        if body["song"] and beat.get("music"):
            for note in beat["music"]["notes"]:
                pitch(note, beat["music"].get("cutoff_s", duration))
    for cue in body.get("cues", []):
        if cue.get("cancelled_s") is not None:
            continue
        if cue.get("drum"):
            drum(cue["drum"], cue["at_s"], duration)
        if body["song"] and cue.get("note"):
            pitch(cue["note"], cue.get("cutoff_s", duration))

    previous = 0
    track = bytearray()
    for tick, _, event in sorted(events):
        track.extend(vlq(tick - previous))
        track.extend(event)
        previous = tick
    track.extend(vlq(max(0, round(duration * TICKS_PER_SECOND) - previous)))
    track.extend(b"\xff\x2f\x00")
    return b"MThd" + pack(">IHHH", 6, 0, 1, TICKS_PER_BEAT) + b"MTrk" + pack(">I", len(track)) + track
