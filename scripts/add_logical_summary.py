#!/usr/bin/env python3

import csv
from collections import defaultdict
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
STACK = SCRIPT_DIR.parent
RESULT_DIR = STACK / "operator_scan"

QUERY_RESULTS = RESULT_DIR / "queries.tsv"
GROUP_SUMMARY = RESULT_DIR / "group_summary.tsv"

LOGICAL_PLAN_MARKER = "===== LOGICAL PLAN BEFORE PHYSICAL OPTIMIZATION ====="


def reached_logical_plan(log_path):
    if not log_path:
        return False

    path = Path(log_path)

    if not path.exists():
        return False

    try:
        return LOGICAL_PLAN_MARKER in path.read_text(
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return False


def load_keywords():
    # Keep the keyword column produced by the normal reporting scripts.
    keywords = {}

    if not GROUP_SUMMARY.exists():
        return keywords

    with GROUP_SUMMARY.open(
        encoding="utf-8",
        errors="replace",
        newline="",
    ) as f:
        reader = csv.DictReader(f, delimiter="\t")

        for row in reader:
            group = (row.get("group") or "").strip()

            if not group:
                continue

            keywords[group] = (
                row.get("keywords") or ""
            ).strip()

    return keywords


def load_query_status():
    groups = defaultdict(
        lambda: {
            "queries": 0,
            "dag_pass": 0,
            "logical_pass": 0,
            "fail": 0,
        }
    )

    with QUERY_RESULTS.open(
        encoding="utf-8",
        errors="replace",
        newline="",
    ) as f:
        reader = csv.DictReader(f, delimiter="\t")

        for row in reader:
            group = (row.get("class") or "").strip()

            if not group:
                continue

            counts = groups[group]
            counts["queries"] += 1

            if (row.get("status") or "").strip() == "PASS":
                counts["dag_pass"] += 1
                continue

            log_path = (row.get("log") or "").strip()

            if reached_logical_plan(log_path):
                counts["logical_pass"] += 1
            else:
                counts["fail"] += 1

    return groups


def group_number(group):
    try:
        return int(group[1:])
    except (ValueError, IndexError):
        return 999999


def main():
    if not QUERY_RESULTS.exists():
        raise SystemExit(
            f"Query results not found: {QUERY_RESULTS}"
        )

    keywords = load_keywords()
    groups = load_query_status()

    with GROUP_SUMMARY.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as f:
        writer = csv.writer(f, delimiter="\t")

        writer.writerow([
            "group",
            "queries",
            "dag_pass",
            "logical_pass",
            "fail",
            "keywords",
        ])

        for group in sorted(groups, key=group_number):
            counts = groups[group]

            writer.writerow([
                group,
                counts["queries"],
                counts["dag_pass"],
                counts["logical_pass"],
                counts["fail"],
                keywords.get(group, ""),
            ])


if __name__ == "__main__":
    main()
