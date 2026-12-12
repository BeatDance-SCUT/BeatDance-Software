"""Local transport and motion filtering for the ESP-IDF wristband motor."""

from collections import OrderedDict
from math import isfinite
from secrets import randbelow
from struct import Struct


PACKET = Struct("!4sIIIIIii")
UINT32 = 1 << 32
COLUMNS = ("haptic_token", "haptic_beat", "haptic_start_ms", "haptic_end_ms", "haptic_active",
           "haptic_filter")
FILTER_VERSION = 1
AUDIO_ONLY = {"mute", "audio_suspended"}


def sample_columns(sample):
    token, _, beat, start, end, active = sample.haptic or (0,) * 6
    # A sample can overlap switching or mechanical rundown. Timestamps come from the device.
    since_start = (sample.t_us - start * 1000) % UINT32
    elapsed = (sample.t_us - end * 1000) % UINT32
    affected = bool(beat and (since_start <= 100000 if active else elapsed <= 30000))
    return dict(zip(COLUMNS, (token, beat, start, end, active, FILTER_VERSION if affected else 0)))


class MotionFilter:
    """Suppress marked impulses relative to the preceding motion trajectory."""

    def __init__(self):
        self.segment = None
        self.time = None
        self.axes = self.velocity = None

    def apply(self, segment, stamp, axes, version):
        if self.segment != segment or self.time is None or not 0 < stamp - self.time <= .06:
            self.axes = self.velocity = None
        previous = self.axes
        if version == FILTER_VERSION and previous is not None:
            velocity = self.velocity
            filtered = []
            for i, (value, old, velocity_i) in enumerate(zip(axes, previous, velocity)):
                noise_limit = .22 if i < 3 else 18.
                change = value - old
                if abs(change - velocity_i) > noise_limit and (
                        abs(velocity_i) < noise_limit / 2 or change * velocity_i < 0):
                    value = old + velocity_i * .5
                filtered.append(value)
            axes = tuple(filtered)
        self.velocity = (tuple(value - old for value, old in zip(axes, previous))
                         if previous is not None else (0.,) * len(axes))
        self.segment, self.time, self.axes = segment, stamp, axes
        return axes


class Haptics:
    """All calls run under the Studio live lock."""

    def __init__(self, enabled=False):
        self.enabled = enabled
        self.take = self.route = self.reference = None
        self.token = self.epoch = self.ack = 0
        self.serial = randbelow(1 << 31)
        self.event_ids = OrderedDict()
        self.pending = {}
        self.pending_stop = None
        self.last_target = None
        self.period = .35

    def send(self, packet):
        if self.route is not None:
            sock, address = self.route
            try:
                sock.sendto(packet, address)
            except OSError:
                pass  # Timed commands and stop retries expire locally.

    def change_take(self, take, now):
        if take is self.take:
            return
        self.stop(now)
        self.take = take
        self.reference = None
        self.event_ids.clear()
        self.last_target = None
        self.period = .35

    def sample(self, take, sample, address, sock, now, fitted):
        if not sample.haptic or address is None:
            return
        self.change_take(take, now)
        token, ack, *_ = sample.haptic
        if token != self.token or self.route != (sock, address):
            self.stop(now)
            self.token = token
            self.route = sock, address
            self.epoch = max(self.epoch, ack) + 1
            self.pending_stop = None
        self.ack = ack
        self.reference = None if fitted is None else (sample.seq, now, fitted)

    def stop(self, now):
        self.pending.clear()
        self.last_target = None
        if self.route is None or self.pending_stop is not None:
            return
        self.epoch += 1
        packet = PACKET.pack(b"BDS1", self.token, self.epoch, 0, 0, 0, 0, 0)
        self.send(packet)
        self.pending_stop = packet, self.epoch, now + .04, now + .24
        self.epoch += 1  # A subsequent plan supersedes this stop, even if packets reorder.

    def event(self, take, event, now):
        if event["kind"] == "cutoff" and event.get("reason") not in AUDIO_ONLY:
            self.stop(now)
        if (event["kind"] != "beat" or not self.enabled or take.pause or self.take is not take
                or self.reference is None or take.disconnect_at is not None):
            return
        reference, received, fitted = self.reference
        target = event["target_mono"]
        if now - received > .25 or not isfinite(target) or abs(target - now) > .8:
            return
        revision = event["seq"]
        supersedes = event.get("supersedes")
        if supersedes in self.event_ids:
            beat = self.event_ids[supersedes]
            # A real phase correction invalidates any in-flight copy of the previous revision.
            self.pending.pop(beat, None)
        else:
            self.serial += 1
            beat = self.serial
        self.event_ids[revision] = beat
        if len(self.event_ids) > 64:
            self.event_ids.popitem(last=False)
        difference = target - self.last_target if self.last_target is not None else 0
        tempo = event["beat"].get("drum_bpm")
        if isinstance(tempo, (int, float)) and 30 <= tempo <= 430:
            self.period = 60 / tempo
        elif .14 <= difference <= 2:
            self.period = difference
        self.last_target = target
        offset = round((target - fitted) * 1e6)
        if abs(offset) > 900000:
            return
        # Reserve the next possible beat using the most recent interval, with a guard for tempo shifts.
        next_offset = offset + round(max(.14, self.period * .85) * 1e6)
        packet = PACKET.pack(b"BDH1", self.token, self.epoch, beat, revision,
                             reference, offset, next_offset)
        self.pending_stop = None
        self.send(packet)
        event["haptic_plan"] = {"token": self.token, "beat": beat, "reference": reference,
                                "offset_us": offset}
        self.pending[beat] = packet, now + .023, target + max(.10, min(.7, self.period - .09))

    def tick(self, take, controller, now):
        if self.take is not take:
            self.change_take(take, now)
        if self.pending_stop:
            packet, epoch, retry, expiry = self.pending_stop
            if self.ack >= epoch or now >= expiry:
                self.pending_stop = None
            elif now >= retry:
                self.send(packet)
                self.pending_stop = packet, epoch, now + .04, expiry
        if not (take and controller and self.enabled and not take.pause and self.reference):
            return
        if now - self.reference[1] > .25:
            if self.last_target is not None:
                self.stop(now)
            self.reference = None
            return
        for beat, (packet, retry, expiry) in tuple(self.pending.items()):
            if now >= expiry:
                del self.pending[beat]
            elif retry is not None and now >= retry:
                self.send(packet)
                self.pending[beat] = packet, None, expiry
