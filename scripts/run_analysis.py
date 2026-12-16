#!/usr/bin/env python3

import argparse
import subprocess
import sys
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
STACK = SCRIPT_DIR.parent
SCRIPTS = SCRIPT_DIR


def run(script, *args):
    command = [
        sys.executable,
        str(SCRIPTS / script),
        *args,
    ]

    print()
    print("========================================")
    print(script)
    print("========================================")
    print()

    # check=True is important: a grouper disconnect in scan_operators.py
    # must stop the whole analysis instead of being reported as query failures.
    subprocess.run(
        command,
        cwd=STACK,
        check=True,
    )


def main():
    parser = argparse.ArgumentParser(
        description="Run the Stack optimizer analysis pipeline."
    )

    parser.add_argument(
        "--skip-scan",
        action="store_true",
        help="Rebuild reports from the existing scan."
    )

    parser.add_argument(
        "--group",
        choices=[f"q{i}" for i in range(1, 17)],
        help="Retest one group, then rebuild all reports."
    )

    args = parser.parse_args()

    if args.skip_scan and args.group:
        parser.error(
            "--skip-scan and --group cannot be used together"
        )

    if not args.skip_scan:
        scan_args = []

        if args.group:
            scan_args = [
                "--group",
                args.group,
            ]

        run(
            "scan_operators.py",
            *scan_args,
        )

    run("analyze_features.py")
    run("summarize_keywords.py")
    run("create_group_summary.py")
    run("create_summary.py")


if __name__ == "__main__":
    main()
