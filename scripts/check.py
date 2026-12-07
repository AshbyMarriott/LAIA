#!/usr/bin/env python3
"""Run every baseline check, save the output, and compare counts with the baseline.

There is no CI, so this is how a change is checked. Run it through scripts/check.sh.

    scripts/check.sh                    # pytest, ruff, mypy, mobile typecheck, mock evals
    scripts/check.sh --real             # also real-model evals (host only, takes minutes)
    scripts/check.sh --update-baseline  # accept the measured counts as the new baseline

Each run writes to local/check-results/<time>-<commit>/: every tool's output, pytest's
JUnit XML, summary.md and summary.json. local/check-results/latest points at the newest.

A count above its baseline in scripts/check_baseline.json is a regression and makes the
exit status 1. A count below it is an improvement: accept it with --update-baseline so it
can't slip back unnoticed. Exit status 2 means a check couldn't run at all.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = ROOT / "scripts" / "check_baseline.json"
RESULTS_ROOT = ROOT / "local" / "check-results"
# pytest drops every table in this database. Override with LAIA_TEST_DATABASE_URL.
DEFAULT_TEST_DB = "postgresql+asyncpg://laia:laia@localhost:5433/laia_test"
TEST_DB_CONTAINER = "laia-test-postgres"


@dataclass
class Step:
    name: str
    # Counts compared with the baseline, e.g. {"failed": 0}. Empty if the step was skipped.
    metrics: dict[str, int] = field(default_factory=dict)
    # Shown in the summary, never compared: passed counts, notes, warnings.
    info: list[str] = field(default_factory=list)
    skipped: str | None = None
    broken: str | None = None
    seconds: float = 0.0
    output_file: str | None = None


def run(cmd: list[str], out: Path, *, env: dict[str, str] | None = None, cwd: Path = ROOT) -> str:
    """Run a command, save stdout and stderr to `out`, and return them."""
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        env={**os.environ, **(env or {})},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    text = f"$ {' '.join(cmd)}\n(exit {proc.returncode})\n\n{proc.stdout}"
    out.write_text(text, encoding="utf-8")
    return proc.stdout


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout.strip()


# --- test database ---


def ensure_test_database(url: str) -> str | None:
    """Start the test Postgres container if needed. Returns an error message or None."""
    parsed = urlparse(url.replace("+asyncpg", ""))
    db_name = parsed.path.lstrip("/")
    if "test" not in db_name:
        return f"refusing {db_name!r}: pytest drops every table, so the name must contain 'test'"
    host, port = parsed.hostname or "localhost", parsed.port or 5432

    if shutil.which("docker"):
        state = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", TEST_DB_CONTAINER],
            capture_output=True,
            text=True,
        )
        if state.returncode == 0 and state.stdout.strip() == "false":
            print(f"  starting {TEST_DB_CONTAINER}", flush=True)
            subprocess.run(["docker", "start", TEST_DB_CONTAINER], capture_output=True)

    for _ in range(30):
        if shutil.which("pg_isready"):
            ready = subprocess.run(
                ["pg_isready", "-q", "-h", host, "-p", str(port)], capture_output=True
            )
            if ready.returncode == 0:
                return None
        else:
            try:
                with socket.create_connection((host, port), timeout=1):
                    return None
            except OSError:
                pass
        time.sleep(1)
    return f"no Postgres at {host}:{port} (is {TEST_DB_CONTAINER} running?)"


# --- steps ---


def step_pytest(results: Path, db_url: str) -> Step:
    step = Step("pytest", output_file="pytest.txt")
    output = run(
        [sys.executable, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider",
         f"--junitxml={results / 'pytest.xml'}"],
        results / "pytest.txt",
        env={"DATABASE_URL": db_url},
    )
    tail = output.strip().splitlines()[-1] if output.strip() else ""
    counts = {k: int(n) for n, k in re.findall(r"(\d+) (passed|failed|errors?)", tail)}
    if not counts:
        step.broken = f"couldn't read the result line: {tail!r}"
        return step
    step.metrics["failed"] = counts.get("failed", 0) + counts.get("error", 0) + counts.get(
        "errors", 0
    )
    step.info.append(f"{counts.get('passed', 0)} passed")
    return step


def step_ruff(results: Path) -> Step:
    step = Step("ruff", output_file="ruff.txt")
    output = run([sys.executable, "-m", "ruff", "check", "."], results / "ruff.txt")
    if "All checks passed" in output:
        step.metrics["errors"] = 0
    elif found := re.search(r"Found (\d+) errors?", output):
        step.metrics["errors"] = int(found.group(1))
    else:
        step.broken = "couldn't read ruff's result"
    return step


def step_mypy(results: Path) -> Step:
    step = Step("mypy", output_file="mypy.txt")
    output = run([sys.executable, "-m", "mypy"], results / "mypy.txt")
    if "Success: no issues found" in output:
        step.metrics["errors"] = 0
    elif found := re.search(r"Found (\d+) errors? in (\d+) files?", output):
        step.metrics["errors"] = int(found.group(1))
        step.info.append(f"in {found.group(2)} files")
    else:
        step.broken = "couldn't read mypy's result"
    return step


def step_mobile(results: Path) -> Step:
    step = Step("mobile typecheck", output_file="mobile-typecheck.txt")
    mobile = ROOT / "mobile"
    tsc = mobile / "node_modules" / ".bin" / "tsc"
    if not tsc.exists():
        step.skipped = "mobile/node_modules isn't installed (cd mobile && npm ci)"
        step.output_file = None
        return step
    npm = shutil.which("npm")
    if npm is None:
        step.skipped = "npm isn't on PATH"
        step.output_file = None
        return step

    # npm writes node_modules/.package-lock.json on install. If the real lockfile is newer,
    # dependencies may have changed since, and errors could come from a stale install.
    installed = mobile / "node_modules" / ".package-lock.json"
    lockfile = mobile / "package-lock.json"
    if not installed.exists() or lockfile.stat().st_mtime > installed.stat().st_mtime:
        step.info.append("WARNING: node_modules may be older than package-lock.json; "
                         "run `cd mobile && npm ci` if errors look unrelated")

    output = run([npm, "run", "typecheck"], results / "mobile-typecheck.txt", cwd=mobile)
    step.metrics["errors"] = len(re.findall(r"error TS\d+", output))
    return step


def eval_step(name: str, cmd: list[str], out: Path, env: dict[str, str] | None = None) -> Step:
    step = Step(name, output_file=out.name)
    output = run(cmd, out, env=env)
    start = output.rfind("\n{")
    try:
        summary = json.loads(output[start:] if start >= 0 else output)
        total, passed = int(summary["total"]), int(summary["passed"])
        wrong = int(summary["silent_wrong_writes"])
    except (ValueError, KeyError, TypeError):
        step.broken = "no summary JSON at the end of the output"
        return step
    step.metrics = {"failed": total - passed, "silent_wrong_writes": wrong}
    step.info.append(f"{passed}/{total} passed")
    if summary.get("failed_utterances"):
        step.info.append("failed: " + ", ".join(summary["failed_utterances"]))
    return step


def step_mock_evals(results: Path, db_url: str, suite: str) -> Step:
    return eval_step(
        f"evals mock {suite}",
        [sys.executable, "-m", "evals.harness.run", "--mock", "--database-url", db_url,
         "--utterances", f"evals/utterances/{suite}.json"],
        results / f"evals-mock-{suite}.txt",
        env={"PYTHONPATH": str(ROOT / "src")},
    )


def step_real_evals(results: Path, suite: str, build: bool) -> Step:
    cmd = ["docker", "compose", "run", "--rm"]
    if build:
        # Evals run src/ from the image, so pipeline changes need a rebuild.
        cmd.append("--build")
    cmd += ["evals", "--utterances", f"evals/utterances/{suite}.json"]
    return eval_step(f"evals real {suite}", cmd, results / f"evals-real-{suite}.txt")


# --- comparison and reporting ---


def compare(steps: list[Step], baseline: dict[str, int]) -> tuple[list[str], list[str]]:
    regressions, improvements = [], []
    for step in steps:
        for metric, measured in step.metrics.items():
            key = f"{step.name}.{metric}"
            expected = baseline.get(key)
            if expected is None:
                improvements.append(f"{key} = {measured} (no baseline yet)")
            elif measured > expected:
                regressions.append(f"{key}: {measured}, baseline {expected}")
            elif measured < expected:
                improvements.append(f"{key}: {measured}, baseline {expected}")
    return regressions, improvements


def write_summary(
    results: Path,
    steps: list[Step],
    baseline: dict[str, int],
    regressions: list[str],
    improvements: list[str],
    commit: str,
) -> str:
    lines = [f"# Check results: {commit}", "", f"{datetime.now():%Y-%m-%d %H:%M:%S}", ""]
    lines += ["| Check | Result | Baseline | Notes |", "|---|---|---|---|"]
    for step in steps:
        if step.skipped:
            result, base = "skipped", "-"
        elif step.broken:
            result, base = "**could not run**", "-"
        else:
            result = ", ".join(f"{k} {v}" for k, v in step.metrics.items())
            base = ", ".join(
                f"{k} {baseline.get(f'{step.name}.{k}', '-')}" for k in step.metrics
            )
        notes = "; ".join(filter(None, [*step.info, step.skipped, step.broken]))
        lines.append(f"| {step.name} | {result} | {base} | {notes} ({step.seconds:.0f}s) |")
    lines.append("")
    if regressions:
        lines += ["## Regressions", "", *[f"- {r}" for r in regressions], ""]
    if improvements:
        lines += ["## Better than baseline", "", *[f"- {i}" for i in improvements], "",
                  "Run with `--update-baseline` to accept these.", ""]
    if not regressions and not improvements:
        lines += ["Everything matches the baseline.", ""]
    text = "\n".join(lines)
    (results / "summary.md").write_text(text, encoding="utf-8")
    (results / "summary.json").write_text(
        json.dumps(
            {
                "commit": commit,
                "steps": [step.__dict__ for step in steps],
                "regressions": regressions,
                "improvements": improvements,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return text


def update_baseline(steps: list[Step], baseline: dict[str, int], commit: str) -> None:
    for step in steps:
        for metric, measured in step.metrics.items():
            baseline[f"{step.name}.{metric}"] = measured
    data = {"_updated": f"{commit} {datetime.now():%Y-%m-%d}", **dict(sorted(baseline.items()))}
    BASELINE_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run all checks and compare with the baseline")
    parser.add_argument("--real", action="store_true", help="also run real-model evals")
    parser.add_argument(
        "--update-baseline", action="store_true", help="accept measured counts as the baseline"
    )
    args = parser.parse_args()

    sha = git("rev-parse", "--short", "HEAD") or "nogit"
    dirty = bool(git("status", "--porcelain", "--untracked-files=no"))
    commit = f"{sha}-dirty" if dirty else sha
    results = RESULTS_ROOT / f"{datetime.now():%Y%m%d-%H%M%S}-{commit}"
    results.mkdir(parents=True)
    latest = RESULTS_ROOT / "latest"
    latest.unlink(missing_ok=True)
    latest.symlink_to(results.name)

    raw = json.loads(BASELINE_PATH.read_text()) if BASELINE_PATH.exists() else {}
    baseline = {k: v for k, v in raw.items() if not k.startswith("_")}

    db_url = os.environ.get("LAIA_TEST_DATABASE_URL", DEFAULT_TEST_DB)
    print(f"Results: {results.relative_to(ROOT)}", flush=True)
    if error := ensure_test_database(db_url):
        print(f"Test database: {error}", file=sys.stderr)
        return 2

    plan = [
        lambda: step_pytest(results, db_url),
        lambda: step_ruff(results),
        lambda: step_mypy(results),
        lambda: step_mobile(results),
        lambda: step_mock_evals(results, db_url, "full_suite"),
        lambda: step_mock_evals(results, db_url, "conversations"),
    ]
    if args.real:
        plan += [
            lambda: step_real_evals(results, "full_suite", build=True),
            lambda: step_real_evals(results, "conversations", build=False),
        ]

    steps = []
    for make_step in plan:
        started = time.perf_counter()
        step = make_step()
        step.seconds = time.perf_counter() - started
        status = step.skipped and f"skipped: {step.skipped}"
        status = status or (step.broken and f"COULD NOT RUN: {step.broken}")
        status = status or ", ".join(f"{k} {v}" for k, v in step.metrics.items())
        # flush: show progress as it happens, even when piped to tee or a file.
        print(f"  {step.name:<26} {status}  ({step.seconds:.0f}s)", flush=True)
        steps.append(step)

    regressions, improvements = compare(steps, baseline)
    print()
    print(write_summary(results, steps, baseline, regressions, improvements, commit))

    if args.update_baseline:
        update_baseline(steps, baseline, commit)
        print(f"Baseline updated: {BASELINE_PATH.relative_to(ROOT)}")
        return 0
    if any(step.broken for step in steps):
        return 2
    return 1 if regressions else 0


if __name__ == "__main__":
    sys.exit(main())
