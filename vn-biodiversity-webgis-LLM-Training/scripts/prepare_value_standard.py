"""Prepare v3 from the frozen v2 input; preserve questions, sources and targets."""

import argparse
from pathlib import Path

from prepare_value_learning import prepare


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen-bundle", type=Path, required=True)
    parser.add_argument("--reference-archive", type=Path)
    args = parser.parse_args()
    prepare(args.frozen_bundle, Path(__file__).resolve().parents[1], args.reference_archive)
