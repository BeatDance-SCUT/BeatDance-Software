"""Run the bundled 400 m FPCA and GRU on a stored running round."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path

from beatdance.paths import PROJECT_ROOT
from beatdance.personal_rhythm import utc_time
from beatdance.rhythm_baseline import start_round
from beatdance.rhythm_capture import load_rounds
from beatdance.rhythm_fpca import FunctionalBaseline
from beatdance.rhythm_online import GRUForecast, issues


DATASET = PROJECT_ROOT / "data" / "running_400m" / "rhythm_archive"
MODEL_DIR = PROJECT_ROOT / "models" / "running_400m_fpca_gru"


def replay(archive, directory, round_id=None, position_s=30):
    from .train_running_fpca_gru import _crop

    fpca = FunctionalBaseline.load(directory / "fpca.json")
    gru = GRUForecast.load(directory / "gru.json")
    history = load_rounds(directory / "history")
    frozen = utc_time(fpca.frozen_at)
    records = load_rounds(archive)
    if round_id is None:
        records = sorted((r for r in records if utc_time(r.plan.started_at) >= frozen),
                         key=lambda r: (r.plan.started_at, r.plan.round_id))
    else:
        records = [r for r in records if r.plan.round_id == round_id]
    if not records:
        raise ValueError("no round matches the replay selection")
    horizon, = gru.artifact["plan_lengths"]
    record = _crop(records[0], horizon)
    result = replay_record(record, fpca, gru, history, position_s)
    if result is None:
        raise ValueError(f"no prediction is available at the {position_s}-second window")
    return result


def replay_record(record, fpca, gru, history, position_s):
    active = start_round(record.plan, history, baseline_model=fpca, online_model=gru)
    issue = next((i for i in issues(record, active.baseline, common_targets=False)
                  if position_s is None or i.position == position_s), None)
    if issue is None:
        return None
    values = gru.predict(record.plan, active.baseline, issue.prefix, issue.targets, issue.published_s)
    return {
        "round_id": record.plan.round_id,
        "baseline": asdict(active.baseline),
        "forecast": {"position_s": issue.position, "published_s": issue.published_s,
                     "coordinates": issue.targets, "steps_per_min": values},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DATASET)
    parser.add_argument("--model-dir", type=Path, default=MODEL_DIR)
    parser.add_argument("--round-id", help="default: earliest round after the model freeze")
    parser.add_argument("--at", type=int, default=30, help="target issue position in seconds")
    args = parser.parse_args()
    try:
        result = replay(args.archive, args.model_dir, args.round_id, args.at)
    except (ImportError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
