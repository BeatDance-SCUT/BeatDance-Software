"""Drive the production firmware scheduler with a deterministic device clock."""

from collections import deque
import ctypes as C
import json
from struct import Struct

from firmware_contract import FirmwareCodec, build_codec


WIRE = Struct("!4sIIIIIii")
NO_WAKE = (1 << 63) - 1


class Command(C.Structure):
    _fields_ = [(name, C.c_uint32) for name in ("token", "epoch", "beat", "revision", "reference")] + [
        ("offset", C.c_int64), ("next_offset", C.c_int64), ("stop", C.c_bool)]


class Plan(C.Structure):
    _fields_ = [("beat", C.c_uint32), ("revision", C.c_uint32),
                ("target", C.c_int64), ("next", C.c_int64)]


class State(C.Structure):
    _fields_ = [("epoch", C.c_uint32), ("beat", C.c_uint32),
                ("stopped", C.c_bool), ("active", C.c_bool),
                ("started", C.c_int64), ("ended", C.c_int64), ("off_at", C.c_int64),
                ("queue", Plan * 8), ("recent", C.c_uint32 * 32), ("recent_at", C.c_uint)]


class Motor:
    def __init__(self, library, token=12345):
        self.codec = FirmwareCodec(library)
        self.lib = self.codec.lib
        self.lib.bd_haptic_decode.argtypes = [C.c_char_p, C.c_size_t, C.POINTER(Command)]
        self.lib.bd_haptic_decode.restype = C.c_bool
        self.lib.bd_haptic_apply.argtypes = [C.POINTER(State), Command, C.c_int64, C.c_int64]
        self.lib.bd_haptic_apply.restype = C.c_bool
        self.lib.bd_haptic_update.argtypes = [C.POINTER(State), C.c_int64]
        self.lib.bd_haptic_update.restype = C.c_int64
        self.state = State()
        self.references = deque(maxlen=64)
        self.token = token
        self.wake = NO_WAKE
        self.started = []
        self.stopped = []
        self.commands = deque(maxlen=2048)
        self.targets = {}
        self.lateness = []

    def advance(self, now):
        while self.wake <= now:
            self.update(self.wake)

    def update(self, now):
        before = self.state.active
        self.wake = self.lib.bd_haptic_update(C.byref(self.state), now)
        self.record(before, now)

    def record(self, before, now):
        if before != self.state.active:
            (self.started if self.state.active else self.stopped).append((self.state.beat, now))
            if self.state.active:
                self.lateness.append(now - self.targets[self.state.beat])

    def receive(self, packet, now):
        self.advance(now)
        command = Command()
        if not self.lib.bd_haptic_decode(packet, len(packet), C.byref(command)) or command.token != self.token:
            return False
        stamp = dict(self.references).get(command.reference, -1)
        self.commands.append((packet, now))
        before = self.state.active
        if not self.lib.bd_haptic_apply(C.byref(self.state), command, stamp, now):
            return False
        if not command.stop:
            self.targets[command.beat] = stamp + command.offset - 20000
        self.record(before, now)
        self.update(now)
        return True

    def sample(self, seq, now, axes):
        self.advance(now)
        self.references.append((seq, now))
        row = json.loads(self.codec.motion(seq, axes))
        motor = self.state
        row["t_ms"] = now // 1000 % (1 << 32)
        row["haptic"] = [self.token, motor.epoch, motor.beat,
                         motor.started // 1000 % (1 << 32),
                         0 if motor.active else motor.ended // 1000 % (1 << 32), int(motor.active)]
        return json.dumps(row).encode()


def verify(library):
    motor = Motor(library)
    # The wire carries a sample sequence, so crossing a 32-bit microsecond timestamp is transparent.
    start = (1 << 32) - 100000
    motor.sample(0xffffffff, start, (0, 0, 1, 0, 0, 0))

    def plan(beat, target, next_target, *, epoch=1, revision=1, token=motor.token):
        return WIRE.pack(b"BDH1", token, epoch, beat, revision, 0xffffffff, target, next_target)

    assert motor.receive(plan(1, 100000, 400000), start + 10000)
    assert not motor.receive(plan(1, 100000, 400000), start + 15000)
    assert not motor.receive(plan(1, 100000, 400000, token=77), start + 16000)
    motor.advance(start + 200000)
    assert motor.started == [(1, start + 80000)]
    assert motor.stopped == [(1, start + 130000)]
    assert not motor.receive(plan(1, 100000, 400000), start + 200000)

    # Place two late beats before a known upcoming beat. Both fit in the free window.
    assert motor.receive(plan(4, 800000, 1100000), start + 420000)
    assert motor.receive(plan(2, 350000, 550000), start + 430000)
    assert motor.receive(plan(3, 425000, 800000), start + 431000)
    motor.advance(start + 900000)
    assert motor.started[-3:] == [(2, start + 430000), (3, start + 520000), (4, start + 780000)]

    # A fresh reference simulates later samples, and moves the next beat close to the late ones.
    motor.sample(0xffffffff, start + 1000000, (0, 0, 1, 0, 0, 0))
    assert motor.receive(plan(7, 290000, 590000), start + 1100000)
    assert motor.receive(plan(5, 150000, 290000), start + 1150000)
    assert motor.receive(plan(6, 155000, 290000), start + 1151000)
    motor.advance(start + 1271000)
    assert motor.started[-2:] == [(5, start + 1150000), (7, start + 1270000)]
    stop = WIRE.pack(b"BDS1", motor.token, 2, 0, 0, 0, 0, 0)
    assert motor.receive(stop, start + 1280000)
    assert not motor.state.active
    assert not motor.receive(plan(8, 500000, 800000), start + 1290000)
    motor.advance(start + 1600000)
    assert len({beat for beat, _ in motor.started}) == len(motor.started) == 6
    assert max(stop - begin for (_, stop), (_, begin) in zip(motor.stopped, motor.started)) == 50000
    print("Motor simulator: 6 pulses, 0 duplicates, 0 us schedule error for three future beats, "
          "3 late beats recovered, one dropped to protect the next beat, active stop after 10 ms.")

    endurance = Motor(library)
    for beat in range(1, 10801):
        now = beat * 333333
        endurance.sample(beat, now, (0, 0, 1, 0, 0, 0))
        wire = WIRE.pack(b"BDH1", endurance.token, 1, beat, beat, beat, 100000, 433333)
        assert endurance.receive(wire, now + 2000)
        assert not endurance.receive(wire, now + 22000)
    endurance.advance(now + 200000)
    assert len(endurance.started) == len(endurance.stopped) == 10800
    assert all(stamp == beat * 333333 + 80000 for beat, stamp in endurance.started)
    assert sum(end - begin for (_, end), (_, begin) in zip(endurance.stopped, endurance.started)) == 540000000
    print("One-hour 180 BPM scheduler replay: 10800 unique pulses, 540 s motor on-time, 15% duty.")


if __name__ == "__main__":
    verify(build_codec())
