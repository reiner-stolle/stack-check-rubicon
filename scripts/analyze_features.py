#!/usr/bin/env python3

import csv
import re
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
STACK = SCRIPT_DIR.parent
RESULT_DIR = STACK / "operator_scan"

QUERY_RESULTS = RESULT_DIR / "queries.tsv"
FEATURE_SUMMARY = RESULT_DIR / "feature_summary.tsv"
FEATURE_CANDIDATES = RESULT_DIR / "feature_candidates.tsv"
FEATURE_MATRIX = RESULT_DIR / "feature_matrix.tsv"


FEATURE_NAMES = [
    "+",
    "-",
    "*",
    "/",
    "<",
    "<=",
    "<>",
    "=",
    ">=",
    ">",
    "AND",
    "OR",
    "CAST",
    "COUNT",
    "COUNT DISTINCT",
    "EXISTS",
    "FETCH FIRST/NEXT",
    "GROUP BY",
    "ILIKE",
    "IN",
    "INTERVAL",
    "LIKE",
    "LIMIT",
    "NOT",
    "NOT EXISTS",
    "OFFSET",
    "ORDER BY",
    "SELECT DISTINCT",
    "SUBQUERY",
    "SUM",
    "AVG",
    "MIN",
    "MAX",
]


WORD_PATTERNS = {
    "AND": re.compile(r"\bAND\b", re.IGNORECASE),
    "OR": re.compile(r"\bOR\b", re.IGNORECASE),
    "CAST": re.compile(r"\bCAST\s*\(", re.IGNORECASE),
    "COUNT": re.compile(r"\bCOUNT\s*\(", re.IGNORECASE),
    "COUNT DISTINCT": re.compile(
        r"\bCOUNT\s*\(\s*DISTINCT\b",
        re.IGNORECASE,
    ),
    "EXISTS": re.compile(r"\bEXISTS\b", re.IGNORECASE),
    "FETCH FIRST/NEXT": re.compile(
        r"\bFETCH\s+(?:FIRST|NEXT)\b",
        re.IGNORECASE,
    ),
    "GROUP BY": re.compile(r"\bGROUP\s+BY\b", re.IGNORECASE),
    "ILIKE": re.compile(r"\bILIKE\b", re.IGNORECASE),
    "IN": re.compile(r"\bIN\s*\(", re.IGNORECASE),
    "INTERVAL": re.compile(r"\bINTERVAL\b", re.IGNORECASE),
    "LIKE": re.compile(r"\bLIKE\b", re.IGNORECASE),
    "LIMIT": re.compile(r"\bLIMIT\b", re.IGNORECASE),
    "NOT": re.compile(r"\bNOT\b", re.IGNORECASE),
    "NOT EXISTS": re.compile(
        r"\bNOT\s+EXISTS\b",
        re.IGNORECASE,
    ),
    "OFFSET": re.compile(r"\bOFFSET\b", re.IGNORECASE),
    "ORDER BY": re.compile(r"\bORDER\s+BY\b", re.IGNORECASE),
    "SELECT DISTINCT": re.compile(
        r"\bSELECT\s+DISTINCT\b",
        re.IGNORECASE,
    ),
    "SUBQUERY": re.compile(
        r"\(\s*SELECT\b",
        re.IGNORECASE | re.DOTALL,
    ),
    "SUM": re.compile(r"\bSUM\s*\(", re.IGNORECASE),
    "AVG": re.compile(r"\bAVG\s*\(", re.IGNORECASE),
    "MIN": re.compile(r"\bMIN\s*\(", re.IGNORECASE),
    "MAX": re.compile(r"\bMAX\s*\(", re.IGNORECASE),
}


def strip_strings_and_comments(sql):
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    sql = re.sub(r"'(?:''|[^'])*'", "''", sql)
    return sql


def detect_features(sql):
    features = {
        name
        for name, pattern in WORD_PATTERNS.items()
        if pattern.search(sql)
    }

    cleaned = strip_strings_and_comments(sql)

    if "<=" in cleaned:
        features.add("<=")

    if ">=" in cleaned:
        features.add(">=")

    if re.search(r"<>|!=", cleaned):
        features.add("<>")

    if re.search(r"(?<![<>=!])<(?![=>])", cleaned):
        features.add("<")

    if re.search(r"(?<![<>=!])>(?!=)", cleaned):
        features.add(">")

    if re.search(r"(?<![<>=!])=(?!=)", cleaned):
        features.add("=")

    if "+" in cleaned:
        features.add("+")

    if re.search(r"(?<!-)-(?!-)", cleaned):
        features.add("-")

    if "/" in cleaned:
        features.add("/")

    # COUNT(*) is an aggregate, not a multiplication operator.
    star_cleaned = re.sub(
        r"\bCOUNT\s*\(\s*\*\s*\)",
        "COUNT()",
        cleaned,
        flags=re.IGNORECASE,
    )

    if "*" in star_cleaned:
        features.add("*")

    return features


def load_query_rows():
    if not QUERY_RESULTS.exists():
        raise SystemExit(f"Query results not found: {QUERY_RESULTS}")

    with QUERY_RESULTS.open(
        encoding="utf-8",
        errors="replace",
        newline="",
    ) as file:
        return list(csv.DictReader(file, delimiter="\t"))


def query_path(row):
    return STACK / row["class"].strip() / row["query"].strip()


def group_number(group):
    try:
        return int(group[1:])
    except (ValueError, IndexError):
        return 999999


def write_feature_matrix(rows):
    with FEATURE_MATRIX.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=["group", "query", "status", *FEATURE_NAMES],
            delimiter="\t",
        )
        writer.writeheader()
        writer.writerows(rows)


def write_feature_summary(stats):
    with FEATURE_SUMMARY.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, delimiter="\t")
        writer.writerow([
            "feature",
            "queries",
            "pass",
            "fail",
            "pass_rate",
            "groups",
        ])

        for feature in FEATURE_NAMES:
            feature_stats = stats[feature]
            total = feature_stats["queries"]

            if total == 0:
                continue

            passed = feature_stats["pass"]
            groups = sorted(feature_stats["groups"], key=group_number)

            writer.writerow([
                feature,
                total,
                passed,
                feature_stats["fail"],
                f"{passed / total:.4f}",
                ",".join(groups),
            ])


def write_feature_candidates(stats):
    candidates = []

    for feature in FEATURE_NAMES:
        feature_stats = stats[feature]

        if feature_stats["fail"] == 0:
            continue

        total = feature_stats["queries"]
        passed = feature_stats["pass"]

        candidates.append({
            "feature": feature,
            "queries": total,
            "pass": passed,
            "fail": feature_stats["fail"],
            "zero_pass": "yes" if passed == 0 else "no",
            "pass_rate": f"{passed / total:.4f}" if total else "0.0000",
        })

    # Put features with no passing queries first. They are useful suspects,
    # but the result is still correlation, not proof of unsupported SQL.
    candidates.sort(
        key=lambda row: (
            row["zero_pass"] != "yes",
            -int(row["fail"]),
            FEATURE_NAMES.index(row["feature"]),
        )
    )

    with FEATURE_CANDIDATES.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "feature",
                "queries",
                "pass",
                "fail",
                "zero_pass",
                "pass_rate",
            ],
            delimiter="\t",
        )
        writer.writeheader()
        writer.writerows(candidates)


def main():
    RESULT_DIR.mkdir(exist_ok=True)

    rows = load_query_rows()
    matrix_rows = []

    stats = {
        feature: {
            "queries": 0,
            "pass": 0,
            "fail": 0,
            "groups": set(),
        }
        for feature in FEATURE_NAMES
    }

    for row in rows:
        path = query_path(row)

        if not path.exists():
            continue

        sql = path.read_text(
            encoding="utf-8",
            errors="replace",
        )

        features = detect_features(sql)
        group = (row.get("class") or "").strip()
        query = (row.get("query") or "").strip()
        status = (row.get("status") or "").strip()

        matrix_row = {
            "group": group,
            "query": query,
            "status": status,
        }

        for feature in FEATURE_NAMES:
            present = feature in features
            matrix_row[feature] = "1" if present else "0"

            if not present:
                continue

            feature_stats = stats[feature]
            feature_stats["queries"] += 1
            feature_stats["groups"].add(group)

            if status == "PASS":
                feature_stats["pass"] += 1
            else:
                feature_stats["fail"] += 1

        matrix_rows.append(matrix_row)

    matrix_rows.sort(
        key=lambda row: (
            group_number(row["group"]),
            row["query"],
        )
    )

    write_feature_matrix(matrix_rows)
    write_feature_summary(stats)
    write_feature_candidates(stats)

    print(f"Wrote {FEATURE_SUMMARY}")
    print(f"Wrote {FEATURE_CANDIDATES}")
    print(f"Wrote {FEATURE_MATRIX}")


if __name__ == "__main__":
    main()
