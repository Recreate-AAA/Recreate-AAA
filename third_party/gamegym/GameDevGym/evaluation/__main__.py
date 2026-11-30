from __future__ import annotations

import argparse
import json
from pathlib import Path

from .api import ALL_VISUAL_METRICS, DEFAULT_VISUAL_METRICS, evaluate_visual_sequences
from .models import MetricSpec


def _parse_metric(value: str) -> MetricSpec:
    name, separator, raw_weight = value.partition("=")
    if not separator:
        raise argparse.ArgumentTypeError("Metric must use NAME=WEIGHT")
    try:
        weight = float(raw_weight)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Metric weight must be a number") from error
    return MetricSpec(name=name, weight=weight)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run modular GameGym evaluation metrics")
    parser.add_argument("candidate", type=Path, help="Candidate screenshot directory")
    parser.add_argument("reference", type=Path, help="Reference screenshot directory")
    parser.add_argument(
        "--all-metrics",
        action="store_true",
        help="Evaluate all visual metrics with weight 1. Overrides defaults and --metric.",
    )
    parser.add_argument("--metric", action="append", type=_parse_metric, dest="metrics")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    if args.all_metrics:
        specs = ALL_VISUAL_METRICS
    elif args.metrics:
        specs = tuple(args.metrics)
    else:
        specs = DEFAULT_VISUAL_METRICS
    payload = evaluate_visual_sequences(args.candidate, args.reference, specs=specs).to_dict()
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
