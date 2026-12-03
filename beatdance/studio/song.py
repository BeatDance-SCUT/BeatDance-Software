"""Original instrumental phrase arranged against the drum clock."""

# Four melodic beats per bar. Two pitches divide a beat into eighth notes.
# The fifth bar recalls the opening. G7 leads back to C in the final bar.
PHRASE = (
    ("C",  48, (55, 60, 64), ((72,), (76, 79), (76,), (74, 76))),
    ("G",  43, (55, 59, 62), ((74,), (79,), (71, 74), (79,))),
    ("Am", 45, (57, 60, 64), ((81,), (76, 72), (76,), (74,))),
    ("F",  41, (53, 57, 60), ((77,), (81, 79), (77,), (76, 72))),
    ("C",  48, (55, 60, 64), ((72,), (76, 79), (76,), (79, 76))),
    ("F",  41, (53, 57, 60), ((81,), (77,), (72, 74), (77,))),
    ("G7", 43, (53, 59, 62), ((79,), (77, 74), (71,), (74, 71))),
    ("C",  48, (55, 60, 64), ((72, 76), (79,), (76,), (72,))),
)
SONG = {
    "id": "rope-song-v1", "key": "C major",
    "progression": [bar[0] for bar in PHRASE],
}

SECOND_PASS = PHRASE[:4] + (
    ("C", 48, (55, 60, 64), ((72,), (76, 79), (76,), (74, 72))),
    ("F", 41, (53, 57, 60), ((81,), (77,), (72, 77), (76,))),
    ("G7", 43, (53, 59, 62), ((79,), (77, 74), (71,), (74,))),
    ("C", 48, (55, 60, 64), ((72, 76), (79,), (76,), (72,))),
)
EXTENDED_PHRASE = PHRASE + SECOND_PASS


def pitched_note(track, midi, onset, period, offset, length, velocity, voice=None):
    note = {"track": track, "midi": midi, "start_s": onset + offset * period,
            "end_s": onset + (offset + length) * period, "velocity": velocity}
    if voice is not None:
        note["voice"] = voice
    return note


def pitched_beat(phrase_bar, beat, onset, period, phrase=PHRASE):
    chord, root, voicing, line = phrase[phrase_bar % len(phrase)]
    notes = []

    def add(track, midi, offset, length, velocity):
        notes.append(pitched_note(track, midi, onset, period, offset, length, velocity))

    pitches = line[beat]
    subdivision = 1 / len(pitches)
    for index, midi in enumerate(pitches):
        add("melody", midi, index * subdivision, 0.86 * subdivision, 0.88 if index == 0 else 0.7)
    if beat in (0, 2):
        add("bass", root if beat == 0 else root + 7, 0.0, 0.72, 0.82)
        for midi in voicing:
            add("harmony", midi, 0.06, 0.64, 0.64)
    return {"chord": chord, "notes": notes}


def ending_pitch(chord, last_midi):
    if chord == "G7":
        return min((72, 84), key=lambda midi: abs(midi - last_midi))
    voicing = next(bar[2] for bar in PHRASE if bar[0] == chord)
    return min((midi for midi in range(69, 85) if midi % 12 in {pitch % 12 for pitch in voicing}),
               key=lambda midi: abs(midi - last_midi))
