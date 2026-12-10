"""Select saved recordings and provide a labeled, offline listening demo."""

from bisect import bisect_right
from functools import partial
from hashlib import sha256
from io import BytesIO
from math import cos, sin, tau
from pathlib import Path

from ..capture_store import CaptureStore, read_json
from ..paths import DATA_ROOT
from ..recordings import load_raw_csv
from .continuous import VERSION as CONTINUOUS_VERSION
from .experiments import ROPE_CANDIDATES
from .guidance import VERSION as GUIDE_VERSION
from .rhythm import PRESET, MotionSample, arrange, arrange_continuous, samples_from_frame
from .running import RUNNING_CANDIDATES, running_demo
from .sport import legacy_sport


DEFAULT_ALGORITHM = PRESET
ARRANGEMENT_ALGORITHMS = {
    DEFAULT_ALGORITHM: ("动作跟拍编曲 v1", arrange),
    GUIDE_VERSION: ("个人节律引导 v1 · 双版对照", partial(arrange, guidance=True)),
    CONTINUOUS_VERSION: ("个人节律引导 · 连续音乐", arrange_continuous),
    **ROPE_CANDIDATES,
    **RUNNING_CANDIDATES,
}


DEMO = {
    "id": "demo", "title": "一段动作，两种声音", "source": "合成示例",
    "activity": "同速轻挥、同速重挥、加速、休止与重入", "synthetic": True, "mode": "jump-rope",
    "cues": [
        {"at_s": 0, "label": "轻挥"},
        {"at_s": 8, "label": "同速重挥"},
        {"at_s": 16, "label": "逐步加速"},
        {"at_s": 26, "label": "停跳"},
        {"at_s": 28, "label": "重新入拍"},
    ],
}
STOP_DEMO = {
    **DEMO, "id": "demo-start-stop", "title": "跳绳起停测试",
    "activity": "120 跳／分，先短停再长停",
    "cues": [{"at_s": time, "label": label} for time, label in
             [(0, "开跳"), (14, "短停"), (15, "续跳"), (26, "长停"), (31, "再开跳")]],
}
RUN_DEMO = {
    **DEMO, "id": "demo-running", "title": "跑步风格测试", "mode": "running",
    "activity": "合成单步网格 · 168 步／分",
    "cues": [{"at_s": 0.5, "label": "第 1 小节"}, {"at_s": 0.5 + 64 * 60 / 168, "label": "第 17 小节"},
             {"at_s": 0.5 + 128 * 60 / 168, "label": "第 33 小节"}],
}

GUIDE_DEMO = {
    **DEMO, "id": "demo-guidance", "title": "找回下一拍", "activity": "同一段跳绳 · 自由跟随与个人节律引导",
    "default_algorithm": GUIDE_VERSION,
    "cues": [{"at_s": time, "label": name} for time, name in (
        (0, "自然起跳"), (6.5, "单次慢拍"), (8.5, "持续加速"), (15, "单次漏检"),
        (16.45, "停跳"), (19.4, "重新入拍"))],
}
CONTINUOUS_DEMO = {
    **DEMO, "id": "demo-continuous", "title": "停跳后跟回下一拍",
    "activity": "120 跳／分起步 · 停跳四秒 · 110 跳／分持续换速",
    "default_algorithm": CONTINUOUS_VERSION,
    "cues": [{"at_s": time, "label": name} for time, name in
             [(0, "自然起跳"), (10, "停跳四秒"), (14, "复跳"), (24, "持续放慢")]],
}
DEMOS = (DEMO, CONTINUOUS_DEMO, GUIDE_DEMO, STOP_DEMO, RUN_DEMO)


def guidance_marks():
    return read_json(DATA_ROOT / "examples" / "rope_guidance" / "marks.json")


def guidance_demo_samples():
    """Generate timestamped sensor packets from the hand-authored action score."""
    sections = guidance_marks()["segments"]
    actions = [stamp for section in sections for stamp in section["landings_ms"]]
    omissions = {stamp for section in sections for stamp in section.get("suppress_imu_ms", [])}
    for stamp in range(0, 26701, 10):
        preceding = bisect_right(actions, stamp) - 1
        left = actions[preceding] if preceding >= 0 else 0
        right = actions[preceding + 1] if preceding + 1 < len(actions) else 26820
        active = stamp >= 250 and not 16445 <= stamp < 19400
        if not active:
            yield MotionSample(0, stamp / 1000, (0., 0., 1., 0., 0., 0.))
            continue
        if any(abs(stamp - missing) < 160 for missing in omissions):
            # Keep wrist rotation present while the landing signature is missing.
            yield MotionSample(0, stamp / 1000, (0., 0., 1., 105., 0., 0.))
            continue
        phase = tau * (stamp - left) / (right - left)
        yield MotionSample(0, stamp / 1000, (0.16 * sin(phase), 0., 1.35 + .95 * cos(phase),
                                              200 * sin(phase), 56 * cos(phase), 0.))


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


def stop_demo_samples():
    phase = 0.0
    for index in range(38 * 50):
        time = index / 50
        if 14 <= time < 15 or 26 <= time < 31:
            yield MotionSample(0, time, (0.0, 0.0, 1.0, 0.0, 0.0, 0.0))
            continue
        yield MotionSample(0, time, (0.16 * sin(phase), 0.0, 1.35 + 0.95 * cos(phase),
                                     200 * sin(phase), 56 * cos(phase), 0.0))
        phase += tau / 25


def continuous_demo_samples():
    phase = 0.
    for index in range(6400):
        time = index / 100
        if 10 <= time < 14:
            axes = (0., 0., 1., 0., 0., 0.)
        else:
            axes = (.16 * sin(phase), 0., 1.35 + .95 * cos(phase),
                    200 * sin(phase), 56 * cos(phase), 0.)
            phase += tau * (120 if time < 24 else 110) / 6000
        yield MotionSample(0, time, axes)


class Materials:
    def __init__(self, root):
        self.store = CaptureStore(root)

    def captures(self):
        captures = {item["key"]: item for item in self.store.captures()}
        for raw in self.store.recordings.glob("*/*/imu_raw.csv"):
            key = raw.parent.relative_to(self.store.recordings).as_posix()
            captures.setdefault(key, {"key": key, "metadata": {}, "error": "缺少批次信息。"})
        for key, item in sorted(captures.items(), reverse=True):
            try:
                path = self.store.capture_path(key) / "studio-sport.json"
                if path.is_file():
                    item["metadata"] = {**item["metadata"], **read_json(path)}
            except (OSError, ValueError):
                pass
            yield item

    def entries(self):
        for item in self.captures():
            key, metadata = item["key"], item["metadata"]
            activity = str(metadata.get("labels", {}).get("activity") or "未标注动作")
            synthetic = bool(metadata.get("synthetic")) or activity.lower().startswith(("synthetic", "合成"))
            entry = {
                "id": key, "title": Path(key).name, "source": "合成记录" if synthetic else "本地记录",
                "activity": activity, "synthetic": synthetic, "cues": [], "mode": legacy_sport(metadata),
            }
            if item["error"] and entry["mode"] is None:
                yield entry, "无法读取批次信息。"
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

    def listing(self, public_only=False):
        available, skipped = list(DEMOS), []
        for entry, reason in (() if public_only else self.entries()):
            if reason is None:
                available.append(entry)
            else:
                skipped.append({"id": entry["id"], "reason": reason})
        return {
            "available": available, "skipped": skipped,
            "default_algorithm": DEFAULT_ALGORITHM,
            "running_algorithms": list(RUNNING_CANDIDATES),
            "default_running_algorithm": "running-dnb",
            "algorithms": [
                {"id": key, "label": label}
                for key, (label, _) in ARRANGEMENT_ALGORITHMS.items()
            ],
        }

    def composition(self, key, algorithm=DEFAULT_ALGORITHM):
        if algorithm not in ARRANGEMENT_ALGORITHMS:
            raise ValueError("找不到这个编曲算法。")
        _, arrange_samples = ARRANGEMENT_ALGORITHMS[algorithm]
        if key in {demo["id"] for demo in DEMOS}:
            material = next(demo for demo in DEMOS if demo["id"] == key)
            self.check_mode(material, algorithm)
            if material is RUN_DEMO:
                result = running_demo(algorithm.removeprefix("running-"))
            elif material is GUIDE_DEMO:
                result = arrange_samples(guidance_demo_samples())
                result["annotations"] = guidance_marks()
            elif material is CONTINUOUS_DEMO:
                result = arrange_samples(continuous_demo_samples())
            else:
                result = arrange_samples(demo_samples() if material is DEMO else stop_demo_samples())
            return {
                "material": material, "fixture_version": 1, "algorithm": algorithm, **result,
            }
        for material, reason in self.entries():
            if material["id"] == key:
                if reason is not None:
                    raise ValueError(reason)
                self.check_mode(material, algorithm)
                raw = (self.store.capture_path(key) / "imu_raw.csv").read_bytes()
                frame = load_raw_csv(BytesIO(raw))
                return {
                    "material": material, "raw_sha256": sha256(raw).hexdigest(),
                    "algorithm": algorithm, **arrange_samples(samples_from_frame(frame)),
                }
        raise MaterialNotFound("找不到这条运动记录。")

    @staticmethod
    def check_mode(material, algorithm):
        if material["mode"] is None:
            raise ValueError("请先在节律画像中确认运动类型。")
        if (material["mode"] == "running") != (algorithm in RUNNING_CANDIDATES):
            raise ValueError("请选择与素材运动类型一致的编曲算法。")
