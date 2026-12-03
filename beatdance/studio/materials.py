"""Select saved recordings and provide a labeled, offline listening demo."""

from hashlib import sha256
from io import BytesIO
from math import cos, sin, tau
from pathlib import Path

from infra.store import Store

from ..recordings import capture_mode, load_raw_csv
from .rhythm import MotionSample, arrange, samples_from_frame


DEMO = {
    "id": "demo", "title": "一段动作，两种声音", "source": "合成示例",
    "activity": "同速轻挥、同速重挥、加速、休止与重入", "synthetic": True,
    "cues": [
        {"at_s": 0, "label": "轻挥"},
        {"at_s": 8, "label": "同速重挥"},
        {"at_s": 16, "label": "逐步加速"},
        {"at_s": 26, "label": "停跳"},
        {"at_s": 28, "label": "重新入拍"},
    ],
}


class MaterialNotFound(LookupError):
    pass


def demo_samples():
    """50 Hz source with independent angular speed and cadence changes."""
    phase = 0.0
    for index in range(36 * 50):
        time = index / 50
        if 26 <= time < 28:
            yield MotionSample(0, time, (0.0, 0.0, 1.0, 0.0, 0.0, 0.0))
            continue
        speed = 112 + min(max(time - 16, 0) * 5, 47) if time < 26 else 124
        amplitude = 120 if time < 8 else 295 if time < 28 else 200
        yield MotionSample(0, time, (
            0.16 * sin(phase), 0.0, 1.35 + 0.95 * cos(phase),
            amplitude * sin(phase), 0.28 * amplitude * cos(phase), 0.0,
        ))
        phase += tau * speed / (60 * 50)


class Materials:
    def __init__(self, root):
        self.store = Store(root)

    def entries(self):
        for item in self.store.captures():
            key, metadata = item["key"], item["metadata"]
            activity = str(metadata.get("labels", {}).get("activity") or "未标注动作")
            synthetic = bool(metadata.get("synthetic")) or activity.startswith("synthetic")
            entry = {
                "id": key, "title": Path(key).name, "source": "合成记录" if synthetic else "本地记录",
                "activity": activity, "synthetic": synthetic, "cues": [],
            }
            if item["error"]:
                yield entry, "无法读取批次信息。"
                continue
            if capture_mode(metadata) == "running" or activity.startswith("静置"):
                continue
            if metadata.get("status") == "recording":
                yield entry, "采集尚未结束。"
                continue
            try:
                path = self.store.capture_path(key) / "imu_raw.csv"
                with path.open(encoding="utf-8-sig") as stream:
                    stream.readline()
                    has_samples = any(line.strip() for line in stream)
            except FileNotFoundError:
                yield entry, "缺少 imu_raw.csv。"
                continue
            except (OSError, ValueError):
                yield entry, "无法读取 imu_raw.csv。"
                continue
            yield entry, None if has_samples else "只有表头，没有样本。"

    def listing(self):
        available, skipped = [DEMO], []
        for entry, reason in self.entries():
            if reason is None:
                available.append(entry)
            else:
                skipped.append({"id": entry["id"], "reason": reason})
        return {"available": available, "skipped": skipped}

    def composition(self, key):
        if key == DEMO["id"]:
            return {"material": DEMO, "fixture_version": 1, **arrange(demo_samples())}
        for material, reason in self.entries():
            if material["id"] == key:
                if reason is not None:
                    raise ValueError(reason)
                raw = (self.store.capture_path(key) / "imu_raw.csv").read_bytes()
                frame = load_raw_csv(BytesIO(raw))
                return {
                    "material": material, "raw_sha256": sha256(raw).hexdigest(),
                    **arrange(samples_from_frame(frame)),
                }
        raise MaterialNotFound("找不到这个跳绳记录。")
