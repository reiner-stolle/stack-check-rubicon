#!/usr/bin/env python3

import argparse
import csv
import os
import re
import shutil
import subprocess
import time
from collections import Counter, defaultdict
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
STACK = SCRIPT_DIR.parent

RUBICON = Path(
    os.environ.get("RUBICON_ROOT", STACK.parent / "Rubicon")
).expanduser().resolve()

OPTIMIZER = RUBICON / "build/bin/optimizer-unit"
DAG_FILE = RUBICON / "dag.dot"

RESULT_DIR = STACK / "operator_scan"
DAG_DIR = RESULT_DIR / "dags"
LOG_DIR = RESULT_DIR / "logs"

QUERY_RESULTS = RESULT_DIR / "queries.tsv"
OPERATOR_RESULTS = RESULT_DIR / "operators.tsv"
CLASS_MATRIX = RESULT_DIR / "class_matrix.tsv"

TIMEOUT = 20

LOGICAL_PLAN_MARKER = "===== LOGICAL PLAN BEFORE PHYSICAL OPTIMIZATION ====="

GROUPER_CONNECTION_ERRORS = (
    "Received -1 Bytes. Channel closed? Terminating Receiver.",
    "Connection to server lost. Shutting down.",
)

PHYSICAL_OPERATORS = {
    "FILTER",
    "HASHJOIN",
    "MATERIALIZE",
    "AGGREGATE",
    "GROUP",
    "SORT",
    "MAP",
    "FETCH",
    "SET",
    "DATATRANSFER",
    "RESULT",
}


def relative_to_stack(path):
    try:
        return str(path.relative_to(STACK))
    except ValueError:
        return str(path)


def resolve_stack_path(path):
    path = Path(path)

    if path.is_absolute():
        return path

    return STACK / path


def read_log(log_path):
    if not log_path:
        return ""

    path = resolve_stack_path(log_path)

    try:
        return path.read_text(
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return ""


def reached_logical_plan(log_path):
    return LOGICAL_PLAN_MARKER in read_log(log_path)


def grouper_connection_lost(log_path):
    text = read_log(log_path).lower()

    return any(
        marker.lower() in text
        for marker in GROUPER_CONNECTION_ERRORS
    )


def find_operators(dag_path):
    text = dag_path.read_text(
        encoding="utf-8",
        errors="replace",
    )

    operators = []

    for label in re.findall(r'label="\{([^"]+)\}"', text):
        parts = [part.strip() for part in label.split("|")]

        if len(parts) < 2:
            continue

        name = parts[1]

        if name not in PHYSICAL_OPERATORS:
            continue

        detail = None

        if len(parts) > 2:
            value = parts[2]

            if not value.startswith(("IN:", "OUT:")):
                detail = value

        if name in {"MATERIALIZE", "RESULT"}:
            detail = None

        operators.append(f"{name} {detail}" if detail else name)

    return operators


def wait_for_dag(process, log_file):
    deadline = time.time() + TIMEOUT
    last_size = -1
    stable_checks = 0

    while time.time() < deadline:
        if grouper_connection_lost(log_file):
            raise SystemExit(
                "Connection to Grouper lost. Aborting Stack scan."
            )

        if DAG_FILE.exists():
            size = DAG_FILE.stat().st_size

            if size > 0 and size == last_size:
                stable_checks += 1
            else:
                stable_checks = 0

            last_size = size

            # Wait until dag.dot has stopped changing before copying it.
            if stable_checks >= 3:
                return True

        if process.poll() is not None and not DAG_FILE.exists():
            if grouper_connection_lost(log_file):
                raise SystemExit(
                    "Connection to Grouper lost. Aborting Stack scan."
                )

            return False

        time.sleep(0.2)

    return False


def stop_process(process):
    if process.poll() is not None:
        return

    process.terminate()

    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run_query(group, query_file):
    name = query_file.stem

    log_file = LOG_DIR / f"{group}_{name}.log"
    saved_dag = DAG_DIR / f"{group}_{name}.dot"

    # Remove stale output before starting the next query.
    DAG_FILE.unlink(missing_ok=True)
    saved_dag.unlink(missing_ok=True)

    sql = query_file.read_text(
        encoding="utf-8",
        errors="replace",
    ).strip()

    with log_file.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                str(OPTIMIZER),
                "-offline",
                "true",
                "-q",
                " ".join(sql.split()),
            ],
            cwd=RUBICON,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
        )

        try:
            if not wait_for_dag(process, log_file):
                if grouper_connection_lost(log_file):
                    raise SystemExit(
                        "Connection to Grouper lost. Aborting Stack scan."
                    )

                return None, log_file

            shutil.copy2(DAG_FILE, saved_dag)
            return find_operators(saved_dag), log_file

        finally:
            stop_process(process)


def scan_group(group):
    query_dir = STACK / group
    queries = sorted(query_dir.glob("*.sql"))

    print(f"{group}: {len(queries)} queries")

    results = []

    for number, query_file in enumerate(queries, 1):
        print(
            f"  [{number}/{len(queries)}] {query_file.name}",
            end=" ",
            flush=True,
        )

        try:
            operators, log_file = run_query(group, query_file)
        except Exception as error:
            print(f"ERROR: {error}")

            results.append({
                "class": group,
                "query": query_file.name,
                "status": "FAIL",
                "operators": "",
                "log": "",
            })
            continue

        log_value = relative_to_stack(log_file)

        if operators is None:
            if reached_logical_plan(log_file):
                print("LOGICAL_PASS")
            else:
                print("FAIL")

            # queries.tsv keeps PASS reserved for a physical DAG.
            results.append({
                "class": group,
                "query": query_file.name,
                "status": "FAIL",
                "operators": "",
                "log": log_value,
            })
            continue

        counts = Counter(operators)

        operator_text = ", ".join(
            f"{name}={count}"
            for name, count in sorted(counts.items())
        )

        print("PASS")

        results.append({
            "class": group,
            "query": query_file.name,
            "status": "PASS",
            "operators": operator_text,
            "log": log_value,
        })

    return results


def load_results():
    if not QUERY_RESULTS.exists():
        return []

    with QUERY_RESULTS.open(
        encoding="utf-8",
        errors="replace",
        newline="",
    ) as file:
        reader = csv.DictReader(file, delimiter="\t")

        return [
            {
                key.strip(): (value or "").replace("\r", "").strip()
                for key, value in row.items()
            }
            for row in reader
        ]


def save_results(results):
    results.sort(
        key=lambda row: (
            int(row["class"][1:]),
            row["query"],
        )
    )

    with QUERY_RESULTS.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "class",
                "query",
                "status",
                "operators",
                "log",
            ],
            delimiter="\t",
        )

        writer.writeheader()
        writer.writerows(results)


def read_operator_counts(value):
    counts = Counter()

    if not value:
        return counts

    for item in value.split(", "):
        if "=" not in item:
            continue

        name, count = item.rsplit("=", 1)

        try:
            counts[name] = int(count)
        except ValueError:
            pass

    return counts


def rebuild_operator_summary(results):
    node_counts = Counter()
    query_counts = Counter()
    group_counts = defaultdict(Counter)

    for row in results:
        if row["status"] != "PASS":
            continue

        operators = read_operator_counts(row["operators"])

        for name, count in operators.items():
            node_counts[name] += count
            query_counts[name] += 1
            group_counts[row["class"]][name] += 1

    operator_names = sorted(query_counts)

    with OPERATOR_RESULTS.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as file:
        writer = csv.writer(file, delimiter="\t")

        writer.writerow([
            "operator",
            "queries_using",
            "total_nodes",
            "classes",
        ])

        for name in operator_names:
            groups = [
                f"q{i}"
                for i in range(1, 17)
                if group_counts[f"q{i}"][name]
            ]

            writer.writerow([
                name,
                query_counts[name],
                node_counts[name],
                ",".join(groups),
            ])

    with CLASS_MATRIX.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as file:
        writer = csv.writer(file, delimiter="\t")
        writer.writerow(["class", *operator_names])

        for i in range(1, 17):
            group = f"q{i}"

            writer.writerow([
                group,
                *[
                    group_counts[group][name]
                    for name in operator_names
                ],
            ])


def clear_group(group):
    for path in DAG_DIR.glob(f"{group}_*"):
        path.unlink()

    for path in LOG_DIR.glob(f"{group}_*"):
        path.unlink()


def clear_all():
    for directory in (DAG_DIR, LOG_DIR):
        for path in directory.iterdir():
            if path.is_file():
                path.unlink()


def summarize(results):
    total = len(results)

    dag_pass = sum(
        row["status"] == "PASS"
        for row in results
    )

    logical_pass = sum(
        row["status"] == "FAIL"
        and row["log"]
        and reached_logical_plan(row["log"])
        for row in results
    )

    failed = total - dag_pass - logical_pass

    return total, dag_pass, logical_pass, failed


def main():
    parser = argparse.ArgumentParser(
        description="Run Stack queries through optimizer-unit."
    )

    parser.add_argument(
        "--group",
        choices=[f"q{i}" for i in range(1, 17)],
        help="Retest one query group and update the existing results.",
    )

    args = parser.parse_args()

    if not OPTIMIZER.exists():
        raise SystemExit(f"optimizer-unit not found: {OPTIMIZER}")

    RESULT_DIR.mkdir(exist_ok=True)
    DAG_DIR.mkdir(exist_ok=True)
    LOG_DIR.mkdir(exist_ok=True)

    print("Stack optimizer scan")
    print("====================")
    print()

    if args.group:
        if not QUERY_RESULTS.exists():
            raise SystemExit(
                "No existing scan found. Run the full scan first."
            )

        print(f"Retesting {args.group}")
        print()

        results = [
            row
            for row in load_results()
            if row["class"] != args.group
        ]

        clear_group(args.group)
        results.extend(scan_group(args.group))

    else:
        print("Running all query groups")
        print()

        clear_all()
        results = []

        for i in range(1, 17):
            results.extend(scan_group(f"q{i}"))

    save_results(results)
    rebuild_operator_summary(results)

    total, dag_pass, logical_pass, failed = summarize(results)

    print()
    print("====================")
    print(f"Total:        {total}")
    print(f"DAG PASS:     {dag_pass}")
    print(f"LOGICAL_PASS: {logical_pass}")
    print(f"FAIL:         {failed}")

    if args.group:
        group_results = [
            row
            for row in results
            if row["class"] == args.group
        ]

        _, group_dag_pass, group_logical_pass, group_fail = summarize(
            group_results
        )

        print()
        print(
            f"{args.group}: "
            f"{group_dag_pass} DAG PASS, "
            f"{group_logical_pass} LOGICAL_PASS, "
            f"{group_fail} FAIL"
        )


if __name__ == "__main__":
    main()
