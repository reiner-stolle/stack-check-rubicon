#!/usr/bin/env python3

import csv
from collections import Counter
from pathlib import Path

from analyze_features import FEATURE_NAMES, detect_features


SCRIPT_DIR = Path(__file__).resolve().parent
STACK = SCRIPT_DIR.parent
RESULT_DIR = STACK / "operator_scan"

OUTPUT = RESULT_DIR / "keyword_summary_by_group.tsv"


def group_number(group):
    try:
        return int(group[1:])
    except (ValueError, IndexError):
        return 999999


def scan_group(group):
    query_dir = STACK / group
    queries = sorted(query_dir.glob("*.sql"))
    counts = Counter()

    for query_file in queries:
        sql = query_file.read_text(
            encoding="utf-8",
            errors="replace",
        )

        for feature in detect_features(sql):
            counts[feature] += 1

    keywords = ", ".join(
        f"{feature} ({counts[feature]})"
        for feature in FEATURE_NAMES
        if counts[feature] > 0
    )

    return {
        "group": group,
        "queries": len(queries),
        "keywords": keywords,
    }


def main():
    RESULT_DIR.mkdir(exist_ok=True)

    rows = [
        scan_group(f"q{i}")
        for i in range(1, 17)
    ]

    rows.sort(
        key=lambda row: group_number(row["group"])
    )

    with OUTPUT.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "group",
                "queries",
                "keywords",
            ],
            delimiter="\t",
        )

        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {OUTPUT}")


if __name__ == "__main__":
    main()
