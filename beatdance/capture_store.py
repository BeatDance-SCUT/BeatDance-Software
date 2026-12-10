"""Shared capture lookup, validation and storage."""

import csv
from datetime import datetime, timezone
import hashlib
import io
import ipaddress
import json
import math
from pathlib import Path
import re
from uuid import uuid4

import pandas as pd

from .imu_udp import FLAT_AXES, RAW_COLUMNS, REBOOT_THRESHOLD, UINT32, parse_packet, utc_now
from .paths import PROJECT_ROOT
from .recordings import normalize_frame
from .validation import integer, number


LEGACY_RAW_COLUMNS = [
    "pc_time", "device", "sender_ip", "seq", "t_ms", "imu_id",
    "ax_g", "ay_g", "az_g", "gx_dps", "gy_dps", "gz_dps", "temp_c",
    "v", "segment", "time", "seq_gap",
]
RAW_COLUMNS_WITHOUT_TIME = [key for key in RAW_COLUMNS if key != "time"]


def new_id(prefix):
    return f"{prefix}_{datetime.now(timezone.utc):%Y%m%dT%H%M%S}_{uuid4().hex[:10]}"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def write_json(path, value):
    """Atomically replace metadata; immutable callers allocate a new id first."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def validate_capture(raw_bytes, metadata):
    """Validate the accepted-row CSV contract, without altering supplied bytes."""
    if (not isinstance(metadata, dict) or type(metadata.get("schema_version")) is not int
            or type(metadata.get("protocol_version")) is not int
            or metadata.get("schema_version") != 1 or metadata.get("protocol_version") != 1):
        raise ValueError("expected session schema 1 / UDP protocol 1")
    if not isinstance(metadata.get("capture_id"), str) or not metadata["capture_id"]:
        raise ValueError("session requires capture_id")
    labels = metadata.get("labels", {})
    if not isinstance(labels, dict) or any(not isinstance(v, str) for v in labels.values()):
        raise ValueError("session labels must contain strings")
    if metadata.get("status") not in ("stopped", "error"):
        raise ValueError("only closed captures can be imported or used in datasets")
    reader = csv.DictReader(io.StringIO(raw_bytes.decode("utf-8-sig"), newline=""))
    if reader.fieldnames in (RAW_COLUMNS, RAW_COLUMNS_WITHOUT_TIME):
        return validate_flat_rows(reader)
    if reader.fieldnames != LEGACY_RAW_COLUMNS:
        raise ValueError("raw CSV columns differ from the software capture contract")
    rows, owner, previous = [], None, None
    for line, row in enumerate(reader, 2):
        try:
            if None in row or any(v is None for v in row.values()):
                raise ValueError("incomplete CSV row")
            values = dict(row)
            for key in ("v", "seq", "t_ms", "segment", "seq_gap"):
                values[key] = integer(row[key], key)
            for key in ("pc_time", "time", "ax_g", "ay_g", "az_g", "gx_dps", "gy_dps", "gz_dps", "temp_c"):
                values[key] = number(row[key], key)
            ipaddress.IPv4Address(values["sender_ip"])
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", values["device"]):
                raise ValueError("invalid device ID")
            if values["imu_id"] not in ("0x70", "0x71"):
                raise ValueError("invalid IMU ID")
            parse_packet(json.dumps({"v": values["v"], "device": values["device"], "seq": values["seq"],
                                    "t_ms": values["t_ms"], "imu_id": values["imu_id"],
                                    "acc_g": [values[k] for k in ("ax_g", "ay_g", "az_g")],
                                    "gyro_dps": [values[k] for k in ("gx_dps", "gy_dps", "gz_dps")],
                                    "temp_c": values["temp_c"]}).encode())
            current_owner = (values["device"], values["sender_ip"])
            if owner is not None and current_owner != owner:
                raise ValueError("mixed device ownership")
            if values["time"] < 0:
                raise ValueError("negative device-relative time")
            if previous is not None:
                if values["segment"] < previous["segment"]:
                    raise ValueError("segments must be ordered")
                if values["segment"] == previous["segment"]:
                    delta_seq = (values["seq"] - previous["seq"]) % (2 ** 32)
                    delta_ms = (values["t_ms"] - previous["t_ms"]) % (2 ** 32)
                    if not 0 < delta_seq < 2 ** 31 or not 0 < delta_ms < 2 ** 31:
                        raise ValueError("duplicate or out-of-order raw sample")
                    if values["seq_gap"] != delta_seq - 1 or not math.isclose(values["time"] - previous["time"], delta_ms / 1000, abs_tol=1e-7):
                        raise ValueError("raw timing / sequence gap mismatch")
                elif values["segment"] != previous["segment"] + 1 or values["time"] != 0 or values["seq_gap"] != 0:
                    raise ValueError("new segment must start at zero")
            elif values["segment"] != 0 or values["time"] != 0 or values["seq_gap"] != 0:
                raise ValueError("first raw sample must start at zero")
            owner, previous = current_owner, values
            rows.append(values)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"CSV line {line}: {exc}") from exc
    declared = metadata.get("owner")
    if owner and declared and list(owner) != list(declared):
        raise ValueError("session owner differs from CSV")
    return pd.DataFrame(rows, columns=LEGACY_RAW_COLUMNS)


def validate_flat_rows(reader):
    """Check the persisted counters before normalizing flat CSVs for analysis."""
    rows = []
    previous = None
    has_time = "time" in reader.fieldnames
    elapsed_us = 0
    for line, row in enumerate(reader, 2):
        try:
            if None in row or any(value is None for value in row.values()):
                raise ValueError("incomplete CSV row")
            values = {key: integer(row[key], key) for key in ("seg", "seq", "t_us", "t_ms")}
            values.update({key: number(row[key], key) for key in ("host_s", *FLAT_AXES)})
            segment, seq, t_us = values["seg"], values["seq"], values["t_us"]
            if seq >= UINT32 or t_us >= UINT32 or values["t_ms"] != t_us // 1000:
                raise ValueError("invalid raw counters")
            if previous is not None and segment == previous["seg"]:
                delta_seq = (seq - previous["seq"]) % UINT32
                delta_us = (t_us - previous["t_us"]) % UINT32
                if not 0 < delta_seq < REBOOT_THRESHOLD or not 0 < delta_us < REBOOT_THRESHOLD:
                    raise ValueError("duplicate or out-of-order raw sample")
                elapsed_us += delta_us
            else:
                expected_segment = 0 if previous is None else previous["seg"] + 1
                if segment != expected_segment:
                    raise ValueError("segments must be consecutive and start at zero")
                elapsed_us = 0
            if has_time:
                values["time"] = number(row["time"], "time")
                if not math.isclose(values["time"], elapsed_us / 1e6, rel_tol=0, abs_tol=1e-7):
                    raise ValueError("raw timing mismatch")
            previous = values
            rows.append(values)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"CSV line {line}: {exc}") from exc
    return normalize_frame(pd.DataFrame(rows, columns=reader.fieldnames))


class CaptureStore:
    """Locate captures within a workspace and preserve their raw bytes on import."""

    def __init__(self, root=PROJECT_ROOT):
        self.root = Path(root).resolve()
        self.recordings = self.root / "data" / "recordings"

    def capture_path(self, key):
        if not isinstance(key, str) or "\\" in key or len(Path(key).parts) != 2:
            raise ValueError("capture key must be date/directory")
        path = (self.recordings / key).resolve()
        if not path.is_relative_to(self.recordings.resolve()) or any(p in (".", "..") for p in Path(key).parts):
            raise ValueError("capture path escapes recordings")
        return path

    def captures(self):
        found = []
        for path in sorted(self.recordings.glob("*/*/session.json"), reverse=True):
            key = path.parent.relative_to(self.recordings).as_posix()
            try:
                meta = read_json(path)
                if not isinstance(meta.get("labels", {}), dict):
                    raise ValueError("invalid session labels")
                found.append({"key": key, "metadata": meta, "error": None})
            except (OSError, ValueError) as exc:
                found.append({"key": key, "metadata": {}, "error": str(exc)})
        return found

    def capture(self, key):
        path = self.capture_path(key)
        raw = (path / "imu_raw.csv").read_bytes()
        meta_bytes = (path / "session.json").read_bytes()
        meta = json.loads(meta_bytes)
        frame = validate_capture(raw, meta)
        return frame, meta, {"raw_sha256": digest(raw), "session_sha256": digest(meta_bytes)}

    def import_capture(self, raw_bytes, metadata):
        validate_capture(raw_bytes, metadata)
        key = f"{datetime.now(timezone.utc):%Y-%m-%d}/{new_id('import')}"
        path = self.capture_path(key)
        path.mkdir(parents=True, exist_ok=False)
        (path / "imu_raw.csv").write_bytes(raw_bytes)
        imported = {**metadata, "capture_id": path.name, "imported_at_utc": utc_now(),
                    "source_capture_id": metadata.get("capture_id")}
        write_json(path / "session.json", imported)
        return key
