"""Run the second registered policy and retrieval cohort separately."""
import argparse
import json
from pathlib import Path

from .independent_cases import evaluate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    report = evaluate(version="v2")
    args.output.mkdir(exist_ok=True, parents=True)
    path = args.output / "independent-v2.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(path, json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
