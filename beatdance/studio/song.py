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


def pitched_beat(phrase_bar, beat, onset, period):
    chord, root, voicing, line = PHRASE[phrase_bar % len(PHRASE)]
    notes = []

    def add(track, midi, offset, length, velocity):
        notes.append({
            "track": track, "midi": midi,
            "start_s": onset + offset * period, "end_s": onset + (offset + length) * period,
            "velocity": velocity,
        })

    pitches = line[beat]
    subdivision = 1 / len(pitches)
    for index, midi in enumerate(pitches):
        add("melody", midi, index * subdivision, 0.86 * subdivision, 0.88 if index == 0 else 0.7)
    if beat in (0, 2):
        add("bass", root if beat == 0 else root + 7, 0.0, 0.72, 0.82)
        for midi in voicing:
            add("harmony", midi, 0.06, 0.64, 0.64)
    return {"chord": chord, "notes": notes}
