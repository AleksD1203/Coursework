"""Check pure branch coverage for core engine modules from coverage.json."""

import argparse
import json
from pathlib import Path
import sys

CORE_PREFIX = "src/factory_engine/"


def _normalize_path(raw: str) -> str:
    return raw.replace("\\", "/")


def _is_core_module(norm_path: str) -> bool:
    if not norm_path.endswith(".py"):
        return False
    return norm_path.startswith(CORE_PREFIX) or f"/{CORE_PREFIX}" in norm_path


def _short_name(norm_path: str) -> str:
    marker = f"/{CORE_PREFIX}"
    if marker in norm_path:
        return norm_path.split(marker, 1)[1]
    if norm_path.startswith(CORE_PREFIX):
        return norm_path[len(CORE_PREFIX) :]
    return norm_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify branch coverage threshold for src/factory_engine modules."
    )
    parser.add_argument(
        "report",
        nargs="?",
        default="coverage.json",
        help="Path to JSON report produced by `coverage json` (default: coverage.json)",
    )
    parser.add_argument(
        "--min-branch",
        type=float,
        default=90.0,
        help="Minimum required aggregate branch coverage percentage (default: 90.0)",
    )
    args = parser.parse_args(argv)

    report_path = Path(args.report)
    if not report_path.is_file():
        print(f"error: coverage report not found: {report_path}", file=sys.stderr)
        return 2

    with report_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)

    files = data.get("files")
    if not isinstance(files, dict):
        print("error: invalid coverage.json structure (missing 'files')", file=sys.stderr)
        return 2

    rows: list[tuple[str, int, int]] = []
    for raw_path, info in sorted(files.items()):
        norm = _normalize_path(raw_path)
        if not _is_core_module(norm):
            continue
        summary = info.get("summary", {})
        total = int(summary.get("num_branches", 0))
        covered = int(summary.get("covered_branches", 0))
        rows.append((_short_name(norm), covered, total))

    if not rows:
        print(f"error: no modules matching '{CORE_PREFIX}' found in {report_path}", file=sys.stderr)
        return 2

    total_covered = sum(c for _, c, _ in rows)
    total_branches = sum(t for _, _, t in rows)
    if total_branches == 0:
        print("error: branch data missing (run pytest with --cov-branch)", file=sys.stderr)
        return 2

    print(f"{'Module':<22} {'Branches':>11} {'Missing':>8} {'Branch %':>9}")
    print("-" * 54)
    for name, covered, total in rows:
        missing = total - covered
        pct_str = f"{(covered / total) * 100.0:8.2f}%" if total > 0 else "      n/a"
        print(f"{name:<22} {covered:>5}/{total:<5} {missing:>8} {pct_str}")

    overall = (total_covered / total_branches) * 100.0
    print("-" * 54)
    print(
        f"{'TOTAL':<22} {total_covered:>5}/{total_branches:<5} "
        f"{total_branches - total_covered:>8} {overall:8.2f}%"
    )

    if overall < args.min_branch:
        print(
            f"\nFAIL: core branch coverage {overall:.2f}% is below {args.min_branch:.2f}%",
            file=sys.stderr,
        )
        return 1

    print(f"\nOK: core branch coverage {overall:.2f}% >= {args.min_branch:.2f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
