"""Validate packet order and unwrap the v1 device clock for both receivers."""

from dataclasses import dataclass

UINT32 = 2**32
REBOOT_THRESHOLD = UINT32 // 2


@dataclass
class PacketClock:
    previous: object = None
    received: float | None = None
    elapsed_us: int = 0
    segment: int = 0

    def accept(self, sample, now):
        gap = 0
        if self.previous is not None:
            previous = self.previous
            delta_seq = (sample.seq - previous.seq) % UINT32
            delta_us = (sample.t_us - previous.t_us) % UINT32
            if (sample.seq < previous.seq and sample.t_us < previous.t_us
                    and delta_seq >= REBOOT_THRESHOLD and delta_us >= REBOOT_THRESHOLD
                    and now - self.received >= 2):
                self.segment += 1
                self.elapsed_us = 0
            elif delta_seq == 0 or delta_seq >= REBOOT_THRESHOLD or not 0 < delta_us < REBOOT_THRESHOLD:
                return None
            else:
                self.elapsed_us += delta_us
                gap = delta_seq - 1
        self.previous = sample
        self.received = now
        return gap
