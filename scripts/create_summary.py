#!/usr/bin/env python3

import csv
from collections import defaultdict
from pathlib import Path

from analyze_features import FEATURE_NAMES


SCRIPT_DIR = Path(__file__).resolve().parent
STACK = SCRIPT_DIR.parent
RESULT_DIR = STACK / "operator_scan"

QUERY_RESULTS = RESULT_DIR / "queries.tsv"
OPERATOR_RESULTS = RESULT_DIR / "operators.tsv"
FEATURE_MATRIX = RESULT_DIR / "feature_matrix.tsv"
FEATURE_CANDIDATES = RESULT_DIR / "feature_candidates.tsv"
GROUP_SUMMARY = RESULT_DIR / "group_summary.tsv"
SUMMARY_MD = RESULT_DIR / "summary.md"


def group_number(group):
    try:
        return int(group[1:])
    except (ValueError, IndexError):
        return 999999


def read_tsv(path):
    if not path.exists():
        return []

    with path.open(
        encoding="utf-8",
        errors="replace",
        newline="",
    ) as file:
        return list(csv.DictReader(file, delimiter="\t"))


def markdown_text(value):
    return (value or "").replace("|", r"\|")


def suspected_blockers():
    """Find features that occur in failed queries but not passing ones."""
    rows_by_group = defaultdict(list)

    for row in read_tsv(FEATURE_MATRIX):
        group = (row.get("group") or "").strip()

        if group:
            rows_by_group[group].append(row)

    blockers = {}

    for group, rows in rows_by_group.items():
        passing = [
            row
            for row in rows
            if (row.get("status") or "").strip() == "PASS"
        ]
        failing = [
            row
            for row in rows
            if (row.get("status") or "").strip() != "PASS"
        ]

        candidates = []

        for feature in FEATURE_NAMES:
            fail_count = sum(row.get(feature) == "1" for row in failing)
            pass_count = sum(row.get(feature) == "1" for row in passing)

            if fail_count and pass_count == 0:
                candidates.append(
                    f"{feature} ({fail_count}/{len(failing)} fails)"
                )

        blockers[group] = ", ".join(candidates) or "unknown"

    return blockers


def group_table(group_rows, blockers):
    if not group_rows:
        return []

    has_logical_summary = "dag_pass" in group_rows[0]

    if has_logical_summary:
        lines = [
            "| Group | Queries | DAG pass | Logical pass | Fail | Suspected blocker | Keywords |",
            "|---|---:|---:|---:|---:|---|---|",
        ]

        for row in sorted(
            group_rows,
            key=lambda item: group_number(item["group"]),
        ):
            lines.append(
                "| {group} | {queries} | {dag} | {logical} | {fail} | {blocker} | {keywords} |".format(
                    group=row["group"],
                    queries=row["queries"],
                    dag=row["dag_pass"],
                    logical=row["logical_pass"],
                    fail=row["fail"],
                    blocker=markdown_text(blockers.get(row["group"], "unknown")),
                    keywords=markdown_text(row.get("keywords")),
                )
            )

        return lines

    lines = [
        "| Group | Queries | Pass | Fail | Suspected blocker | Keywords |",
        "|---|---:|---:|---:|---|---|",
    ]

    for row in sorted(
        group_rows,
        key=lambda item: group_number(item["group"]),
    ):
        lines.append(
            "| {group} | {queries} | {passed} | {fail} | {blocker} | {keywords} |".format(
                group=row["group"],
                queries=row["queries"],
                passed=row["pass"],
                fail=row["fail"],
                blocker=markdown_text(blockers.get(row["group"], "unknown")),
                keywords=markdown_text(row.get("keywords")),
            )
        )

    return lines


def operator_table(operators):
    if not operators:
        return []

    lines = [
        "",
        "## Physical operators",
        "",
        "| Operator | Queries using | Total nodes | Groups |",
        "|---|---:|---:|---|",
    ]

    for row in operators:
        lines.append(
            "| {operator} | {queries} | {nodes} | {groups} |".format(
                operator=markdown_text(row.get("operator")),
                queries=row.get("queries_using", ""),
                nodes=row.get("total_nodes", ""),
                groups=markdown_text(row.get("classes")),
            )
        )

    return lines


def candidate_table(candidates):
    if not candidates:
        return []

    lines = [
        "",
        "## Feature candidates",
        "",
        "| Feature | Queries | Pass | Fail | Zero pass | Pass rate |",
        "|---|---:|---:|---:|---|---:|",
    ]

    for row in candidates:
        lines.append(
            "| {feature} | {queries} | {passed} | {fail} | {zero} | {rate} |".format(
                feature=markdown_text(row.get("feature")),
                queries=row.get("queries", ""),
                passed=row.get("pass", ""),
                fail=row.get("fail", ""),
                zero=row.get("zero_pass", ""),
                rate=row.get("pass_rate", ""),
            )
        )

    return lines


def main():
    RESULT_DIR.mkdir(exist_ok=True)

    queries = read_tsv(QUERY_RESULTS)
    operators = read_tsv(OPERATOR_RESULTS)
    candidates = read_tsv(FEATURE_CANDIDATES)
    groups = read_tsv(GROUP_SUMMARY)

    total = len(queries)
    passed = sum(
        (row.get("status") or "").strip() == "PASS"
        for row in queries
    )

    blockers = suspected_blockers()

    lines = [
        "# Stack optimizer benchmark summary",
        "",
        f"* Queries: **{total}**",
        f"* Physical DAG pass: **{passed}**",
        f"* No physical DAG: **{total - passed}**",
        "",
        "Feature candidates are workload correlations. "
        "They help narrow down failures, but do not prove that a SQL feature is unsupported.",
        "",
        "## Query groups",
        "",
    ]

    lines.extend(group_table(groups, blockers))
    lines.extend(operator_table(operators))
    lines.extend(candidate_table(candidates))

    lines.extend([
        "",
        "## Interpretation",
        "",
        "* `PASS` in `queries.tsv` means a physical `dag.dot` was generated.",
        "* Logical only success is derived from the optimizer log marker by `add_logical_summary.py`.",
        "* `feature_candidates.tsv` is intended for debugging and query reduction.",
        "",
    ])

    SUMMARY_MD.write_text(
        "\n".join(lines),
        encoding="utf-8",
    )

    print(f"Wrote {SUMMARY_MD}")


if __name__ == "__main__":
    main()
