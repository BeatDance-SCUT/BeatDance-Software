"""Train a matched two-stage FPCA and running GRU pair from one feedback protocol."""

import argparse
from pathlib import Path

from beatdance.personal_rhythm import utc_time
from beatdance.rhythm_capture import load_rounds, write_json
from beatdance.rhythm_fpca import fit_running_fpca
from beatdance.rhythm_online import fit_running_gru
from beatdance.studio.trend_baseline import RUNNING_MODEL_DIR
from .train_running_fpca_gru import chronological_split


def train(archive, output, *, feedback, fit_before, frozen_at, epochs=30):
    import torch

    torch.set_num_threads(1)
    fit_before, frozen_at = utc_time(fit_before), utc_time(frozen_at)
    records = [record for record in load_rounds(archive) if record.plan.sport == "running"
               and record.plan.feedback == feedback and not record.plan.synthetic]
    fitting, validation, _ = chronological_split(records, fit_before, frozen_at)
    if not fitting or not validation:
        raise ValueError("the chosen feedback group requires both fitting and validation rounds")
    shape = fit_running_fpca(fitting, fit_before)
    if not shape.groups:
        raise ValueError("the chosen feedback group has no scoreable FPCA fitting rounds")
    baselines = {r.plan.round_id: fit_running_fpca(fitting, r.plan.started_at).predict(r.plan, fitting)
                 for r in fitting}
    baselines.update({r.plan.round_id: shape.predict(r.plan, fitting) for r in validation})
    gru = fit_running_gru(fitting + validation, baselines, fit_before, frozen_at, feedback=feedback, epochs=epochs)
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "fpca.json", {**shape.to_dict(), "frozen_at": frozen_at.isoformat()})
    write_json(output / "gru.json", gru.artifact)
    print(f"{feedback} validation MAE {gru.artifact['validation_mae']:.3f} steps/min")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--feedback", choices=("studio-motion", "studio-guide"), required=True)
    parser.add_argument("--fit-before", required=True)
    parser.add_argument("--frozen-at", required=True)
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    train(args.archive, args.output or RUNNING_MODEL_DIR / args.feedback, feedback=args.feedback,
          fit_before=args.fit_before, frozen_at=args.frozen_at, epochs=args.epochs)
