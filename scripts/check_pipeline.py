#!/usr/bin/env python3

import argparse
import csv
import os
import re
import shlex
import subprocess
import time
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
STACK = SCRIPT_DIR.parent

RUBICON = Path(
    os.environ.get("RUBICON_ROOT", STACK.parent / "Rubicon")
).expanduser().resolve()

OPTIMIZER = RUBICON / "build/bin/optimizer-unit"
GROUPER = RUBICON / "build/bin/grouper"

RESULT_DIR = STACK / "operator_scan"
PIPELINE_LOG_DIR = RESULT_DIR / "pipeline_logs"
GROUPER_LOG_DIR = RESULT_DIR / "grouper_logs"

IP = os.environ.get("RUBICON_IP", "127.0.0.1")
PORT = int(os.environ.get("RUBICON_PORT", "23232"))
GROUPER_ARGS = shlex.split(os.environ.get("GROUPER_ARGS", ""))

TIMEOUT = 30
STARTUP_TIMEOUT = 10

LOGICAL_PLAN_MARKER = "===== LOGICAL PLAN BEFORE PHYSICAL OPTIMIZATION ====="
GROUPER_READY_MARKER = 'Type "exit" to terminate.'

JOIN_RE = re.compile(
    r"\[GROUPER_JOIN\]\s+"
    r"mode=(JOIN_(?:SEMI|ANTI))\s+"
    r"innerKeys=(\d+)\s+"
    r"outerKeys=(\d+)\s+"
    r"innerOut=([01])\s+"
    r"outerOut=([01])\s+"
    r"valid=([01])"
)

PLAN_RE = re.compile(
    r"\[GROUPER_PLAN\]\s+"
    r"items=(\d+)\s+"
    r"semi=(\d+)\s+"
    r"anti=(\d+)\s+"
    r"invalid=(\d+)"
)

EXPECTED_MODES = {
    "q9": "JOIN_ANTI",
    "q10": "JOIN_SEMI",
}

RESULT_FIELDS = [
    "group",
    "query",
    "status",
    "logical",
    "physical",
    "grouper",
    "plan_items",
    "existence",
    "existence_mode",
    "semi_count",
    "anti_count",
    "reason",
    "optimizer_log",
]


def read_text(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def relative_to_stack(path):
    try:
        return str(path.relative_to(STACK))
    except ValueError:
        return str(path)


def stop_process(process, timeout=2):
    if process is None or process.poll() is not None:
        return

    process.terminate()

    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def port_is_listening(port):
    """Return True if a local process is already listening on the port."""
    try:
        result = subprocess.run(
            ["ss", "-ltn"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return False

    return re.search(rf":{port}\b", result.stdout) is not None


def clear_group_logs(group):
    log_dir = PIPELINE_LOG_DIR / group

    if not log_dir.exists():
        return

    for path in log_dir.iterdir():
        if path.is_file():
            path.unlink()


def wait_for_grouper_ready(process, log_path, timeout=STARTUP_TIMEOUT):
    """Wait until Grouper has started its server and entered its console loop."""
    deadline = time.time() + timeout

    while time.time() < deadline:
        if process.poll() is not None:
            return False

        if GROUPER_READY_MARKER in read_text(log_path):
            return True

        time.sleep(0.05)

    return False


def start_grouper(log_path):
    if port_is_listening(PORT):
        raise RuntimeError(
            f"Port {PORT} is already in use. Another Grouper may already be running."
        )

    command = [str(GROUPER)]

    if PORT != 23232 and "-port" not in GROUPER_ARGS:
        command.extend(["-port", str(PORT)])

    command.extend(GROUPER_ARGS)

    log_handle = log_path.open("w", encoding="utf-8")

    process = subprocess.Popen(
        command,
        cwd=RUBICON,
        stdin=subprocess.PIPE,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        text=True,
    )

    if wait_for_grouper_ready(process, log_path):
        return process, log_handle

    stop_process(process)
    log_handle.close()
    raise RuntimeError(f"Grouper did not become ready. See {log_path}")


def stop_grouper(process):
    if process is None or process.poll() is not None:
        return

    # Grouper has a normal console shutdown path, so use it first.
    try:
        if process.stdin is not None:
            process.stdin.write("exit\n")
            process.stdin.flush()
    except (BrokenPipeError, OSError):
        pass

    try:
        process.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        pass

    stop_process(process)


def grouper_log_offset(log_path):
    try:
        return log_path.stat().st_size
    except OSError:
        return 0


def read_grouper_since(log_path, start_offset):
    """Read only Grouper output written after the current query started."""
    try:
        with log_path.open("rb") as file:
            file.seek(start_offset)
            data = file.read()

        return data.decode("utf-8", errors="replace")
    except OSError:
        return ""


def wait_for_grouper_plan(
    log_path,
    start_offset,
    optimizer_process,
    timeout=TIMEOUT,
):
    deadline = time.time() + timeout
    optimizer_exit_time = None

    while time.time() < deadline:
        text = read_grouper_since(log_path, start_offset)

        if PLAN_RE.search(text):
            return text

        if optimizer_process is not None and optimizer_process.poll() is not None:
            if optimizer_exit_time is None:
                optimizer_exit_time = time.time()
            elif time.time() - optimizer_exit_time >= 2:
                return None

        time.sleep(0.05)

    return None


def parse_grouper_output(text):
    joins = []

    for match in JOIN_RE.finditer(text):
        joins.append(
            {
                "mode": match.group(1),
                "inner_keys": int(match.group(2)),
                "outer_keys": int(match.group(3)),
                "inner_out": int(match.group(4)),
                "outer_out": int(match.group(5)),
                "valid": int(match.group(6)),
            }
        )

    match = PLAN_RE.search(text)
    if match is None:
        return joins, None

    plan = {
        "items": int(match.group(1)),
        "semi": int(match.group(2)),
        "anti": int(match.group(3)),
        "invalid": int(match.group(4)),
    }

    return joins, plan


def validate_existence_joins(group, joins, plan):
    errors = []

    for number, join in enumerate(joins, 1):
        if join["valid"] != 1:
            errors.append(f"existence join {number} was marked invalid by Grouper")

        if join["inner_keys"] <= 0:
            errors.append(f"existence join {number} has no correlation keys")

        if join["inner_keys"] != join["outer_keys"]:
            errors.append(
                f"existence join {number} has mismatched key counts "
                f"(inner={join['inner_keys']}, outer={join['outer_keys']})"
            )

        if join["inner_out"] != 0:
            errors.append(f"existence join {number} incorrectly produces inner output")

        if join["outer_out"] != 1:
            errors.append(f"existence join {number} does not produce outer output")

    actual_semi = sum(join["mode"] == "JOIN_SEMI" for join in joins)
    actual_anti = sum(join["mode"] == "JOIN_ANTI" for join in joins)

    if actual_semi != plan["semi"]:
        errors.append(
            f"Grouper SEMI summary mismatch "
            f"(summary={plan['semi']}, markers={actual_semi})"
        )

    if actual_anti != plan["anti"]:
        errors.append(
            f"Grouper ANTI summary mismatch "
            f"(summary={plan['anti']}, markers={actual_anti})"
        )

    if plan["invalid"] != 0:
        errors.append(f"Grouper reported {plan['invalid']} invalid existence join(s)")

    expected_mode = EXPECTED_MODES.get(group)
    if expected_mode is None:
        return errors

    expected_joins = [join for join in joins if join["mode"] == expected_mode]
    if not expected_joins:
        errors.append(f"expected at least one {expected_mode}, but Grouper received none")

    unexpected_modes = [
        join["mode"] for join in joins if join["mode"] != expected_mode
    ]
    if unexpected_modes:
        errors.append(
            "unexpected existence join mode(s): " + ", ".join(unexpected_modes)
        )

    return errors


def run_query(group, query_file, grouper_log, keep_pass_logs=False):
    name = query_file.stem
    log_dir = PIPELINE_LOG_DIR / group
    log_dir.mkdir(parents=True, exist_ok=True)

    stdout_log = log_dir / f"{name}.stdout.log"
    internal_log = log_dir / f"{name}.optimizer.log"

    sql = query_file.read_text(
        encoding="utf-8",
        errors="replace",
    ).strip()

    # Each query gets its own slice of the Grouper log.
    start_offset = grouper_log_offset(grouper_log)

    optimizer = None
    grouper_text = None

    try:
        with stdout_log.open("w", encoding="utf-8") as output:
            optimizer = subprocess.Popen(
                [
                    str(OPTIMIZER),
                    "-ip",
                    IP,
                    "-port",
                    str(PORT),
                    "-log",
                    str(internal_log),
                    "-q",
                    " ".join(sql.split()),
                ],
                cwd=RUBICON,
                stdout=output,
                stderr=subprocess.STDOUT,
                text=True,
            )

            grouper_text = wait_for_grouper_plan(
                grouper_log,
                start_offset,
                optimizer,
            )
    finally:
        stop_process(optimizer)

    optimizer_text = read_text(stdout_log)
    logical_ok = LOGICAL_PLAN_MARKER in optimizer_text

    grouper_ok = grouper_text is not None
    joins = []
    plan = None

    if grouper_ok:
        joins, plan = parse_grouper_output(grouper_text)
        grouper_ok = plan is not None

    # Online mode does not produce dag.dot. A nonempty plan received by Grouper
    # is the physical stage check for this regression.
    physical_ok = grouper_ok and plan["items"] > 0

    errors = []

    if not logical_ok:
        errors.append("logical plan marker not found")

    if not physical_ok:
        errors.append("no physical WorkItems received by Grouper")

    if not grouper_ok:
        errors.append("Grouper did not report receiving a plan")

    existence_errors = []

    if grouper_ok:
        existence_errors = validate_existence_joins(group, joins, plan)
        errors.extend(existence_errors)

    expected_mode = EXPECTED_MODES.get(group)

    if expected_mode is None:
        existence_ok = ""
    else:
        existence_ok = int(
            grouper_ok
            and not existence_errors
            and any(join["mode"] == expected_mode for join in joins)
        )

    passed = not errors

    if passed and not keep_pass_logs:
        stdout_log.unlink(missing_ok=True)
        internal_log.unlink(missing_ok=True)
        log_value = ""
    else:
        log_value = relative_to_stack(stdout_log)

    return {
        "group": group,
        "query": query_file.name,
        "status": "PASS" if passed else "FAIL",
        "logical": int(logical_ok),
        "physical": int(physical_ok),
        "grouper": int(grouper_ok),
        "plan_items": plan["items"] if plan else "",
        "existence": existence_ok,
        "existence_mode": expected_mode or "",
        "semi_count": plan["semi"] if plan else "",
        "anti_count": plan["anti"] if plan else "",
        "reason": "; ".join(errors),
        "optimizer_log": log_value,
    }


def print_result(result):
    stages = (
        f"L={'OK' if result['logical'] else 'FAIL'} "
        f"P={'OK' if result['physical'] else 'FAIL'} "
        f"G={'OK' if result['grouper'] else 'FAIL'}"
    )

    extra = ""

    if result["existence_mode"]:
        mode = result["existence_mode"].replace("JOIN_", "")
        extra = f" {mode}={'OK' if result['existence'] else 'FAIL'}"

    if result["status"] == "PASS":
        print(f"PASS [{stages}{extra}]")
    else:
        print(f"FAIL [{stages}{extra}] - {result['reason']}")


def failed_result(group, query_file, error):
    expected_mode = EXPECTED_MODES.get(group, "")

    return {
        "group": group,
        "query": query_file.name,
        "status": "FAIL",
        "logical": 0,
        "physical": 0,
        "grouper": 0,
        "plan_items": "",
        "existence": "" if not expected_mode else 0,
        "existence_mode": expected_mode,
        "semi_count": "",
        "anti_count": "",
        "reason": f"runner error: {error}",
        "optimizer_log": "",
    }


def selected_groups(group):
    if group == "all":
        return [f"q{i}" for i in range(1, 17)]

    return [group]


def main():
    parser = argparse.ArgumentParser(
        description="Run Stack SQL through the Optimizer to Grouper pipeline."
    )

    parser.add_argument(
        "group",
        nargs="?",
        default="all",
        choices=[*[f"q{i}" for i in range(1, 17)], "all"],
        help="Run one query group or all groups.",
    )

    parser.add_argument(
        "--keep-pass-logs",
        action="store_true",
        help="Keep optimizer logs for successful queries.",
    )

    args = parser.parse_args()

    if not OPTIMIZER.exists():
        raise SystemExit(f"optimizer-unit not found: {OPTIMIZER}")

    if not GROUPER.exists():
        raise SystemExit(f"grouper not found: {GROUPER}")

    groups = selected_groups(args.group)

    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    PIPELINE_LOG_DIR.mkdir(parents=True, exist_ok=True)
    GROUPER_LOG_DIR.mkdir(parents=True, exist_ok=True)

    for group in groups:
        clear_group_logs(group)

    grouper_log = GROUPER_LOG_DIR / f"grouper_{args.group}.log"
    results_file = RESULT_DIR / f"pipeline_{args.group}.tsv"

    print("Stack full pipeline regression")
    print("==============================")
    print()
    print("SQL -> Logical -> Physical -> Protobuf/TCP -> Grouper")
    print()
    print(f"Grouper address: {IP}:{PORT}")
    print()

    grouper = None
    grouper_handle = None
    all_results = []

    try:
        try:
            grouper, grouper_handle = start_grouper(grouper_log)
        except RuntimeError as error:
            raise SystemExit(str(error))

        print("Grouper ready.")
        print()

        # Flush each result immediately so long runs still leave useful output.
        with results_file.open("w", encoding="utf-8", newline="") as result_handle:
            writer = csv.DictWriter(
                result_handle,
                fieldnames=RESULT_FIELDS,
                delimiter="\t",
            )

            writer.writeheader()
            result_handle.flush()

            for group in groups:
                query_dir = STACK / group
                queries = sorted(query_dir.glob("*.sql"))

                if not queries:
                    raise RuntimeError(f"No SQL files found in {query_dir}")

                print(f"Checking {group}")
                print("=" * 20)

                group_results = []

                for number, query_file in enumerate(queries, 1):
                    print(
                        f"[{number}/{len(queries)}] {query_file.name} ",
                        end="",
                        flush=True,
                    )

                    try:
                        result = run_query(
                            group,
                            query_file,
                            grouper_log,
                            keep_pass_logs=args.keep_pass_logs,
                        )
                    except Exception as error:
                        result = failed_result(group, query_file, error)

                    print_result(result)

                    group_results.append(result)
                    all_results.append(result)

                    writer.writerow(result)
                    result_handle.flush()

                group_pass = sum(
                    result["status"] == "PASS"
                    for result in group_results
                )

                print()
                print(f"{group}: {group_pass}/{len(group_results)} PASS")
                print()

    except KeyboardInterrupt:
        print()
        print("Interrupted.")
        return 130

    finally:
        stop_grouper(grouper)

        if grouper_handle is not None:
            try:
                grouper_handle.flush()
            except OSError:
                pass

            grouper_handle.close()

    total = len(all_results)
    passed = sum(result["status"] == "PASS" for result in all_results)
    logical_pass = sum(result["logical"] for result in all_results)
    physical_pass = sum(result["physical"] for result in all_results)
    grouper_pass = sum(result["grouper"] for result in all_results)

    print("==============================")
    print("Final summary")
    print("==============================")
    print(f"Queries:   {total}")
    print(f"Logical:   {logical_pass}/{total}")
    print(f"Physical:  {physical_pass}/{total}")
    print(f"Grouper:   {grouper_pass}/{total}")
    print(f"PASS:      {passed}/{total}")
    print(f"FAIL:      {total - passed}")
    print()
    print(f"Results:   {relative_to_stack(results_file)}")
    print(f"Grouper:   {relative_to_stack(grouper_log)}")

    if total == 0:
        return 1

    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
