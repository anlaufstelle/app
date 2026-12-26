"""Partition pytest's collected unit files by measured duration (Refs #2598)."""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import TextIO

ROOT = Path(__file__).resolve().parents[2]
WEIGHTS = Path(__file__).with_name("test_weights.json")
SELECTION = ["-m", "not e2e", "--ignore=src/tests/e2e"]
DEFAULT_WEIGHT = 1.0
SLOWEST = "slowest"


def collected_files(output: str) -> Counter[str]:
    files: Counter[str] = Counter()
    for line in output.splitlines():
        path, separator, _ = line.strip().partition("::")
        if separator and path.endswith(".py"):
            files[path] += 1
    if not files:
        raise ValueError("No test files collected")
    return files


def validate_partition(files: Counter[str], buckets: list[list[str]]) -> None:
    flattened = [path for bucket in buckets for path in bucket]
    if not all(buckets) or Counter(flattened) != Counter(dict.fromkeys(files, 1)):
        raise ValueError("Invalid partition: missing, duplicate, unexpected files or empty slice")


def partition(files: Counter[str], weights: dict[str, float], slices: int) -> list[list[str]]:
    if slices < 1 or slices > len(files):
        raise ValueError("Slice count must be between 1 and the collected file count")
    if any(not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 for value in weights.values()):
        raise ValueError("Weights must be finite, non-negative durations")
    buckets: list[list[str]] = [[] for _ in range(slices)]
    loads = [0.0] * slices
    for path in sorted(files, key=lambda path: (-weights.get(path, DEFAULT_WEIGHT), path)):
        index = min(range(slices), key=lambda index: (loads[index], len(buckets[index]), index))
        buckets[index].append(path)
        loads[index] += weights.get(path, DEFAULT_WEIGHT)
    for bucket in buckets:
        bucket.sort()
    validate_partition(files, buckets)
    return buckets


def slice_index(value: str) -> int | str:
    """A 1-based slice number, or ``slowest`` for the slice with the highest weighted load."""
    if value == SLOWEST:
        return value
    try:
        return int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a slice number or {SLOWEST!r}, got {value!r}") from None


def slowest_index(buckets: list[list[str]], weights: dict[str, float]) -> int:
    """1-based index of the slice with the highest weighted load; the lower index wins a tie."""
    loads = [sum(weights.get(path, DEFAULT_WEIGHT) for path in bucket) for bucket in buckets]
    return loads.index(max(loads)) + 1


def update_weights(paths: list[Path], output: Path) -> None:
    """Write the seconds per file; a file that several logs contain counts with its mean, not with its sum.

    The seconds stay as measured: the pace of the machine behind each log is not removed.
    """
    measured: dict[str, list[float]] = {}
    pattern = re.compile(r"^\s*([\d.]+)s\s+(?:setup|call|teardown)\s+(.+?\.py)::")
    for path in paths:
        seconds: Counter[str] = Counter()
        for line in path.read_text().splitlines():
            match = pattern.match(line)
            if match:
                seconds[match[2]] += float(match[1])
        for file, value in seconds.items():
            measured.setdefault(file, []).append(value)
    if not measured:
        raise ValueError("No pytest durations found")
    weights = {file: round(sum(values) / len(values), 6) for file, values in sorted(measured.items())}
    output.write_text(json.dumps(weights, indent=2) + "\n")


def validate_coverage(directory: Path, result: str | None, slices: int) -> None:
    # A matrix result is success only when every matrix child succeeded.
    if result != "success":
        raise ValueError(f"Unit matrix did not succeed: {result}")
    for index in range(1, slices + 1):
        path = directory / f"unit-coverage-{index}" / f".coverage.{index}"
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing coverage artifact for slice {index}: {path}")


class Output:
    """Lines for the visible log and the file. After close() nothing more is written."""

    def __init__(self, log: TextIO) -> None:
        self.log, self.lock, self.closed = log, threading.Lock(), False

    def write(self, text: str) -> None:
        with self.lock:
            if not self.closed:
                sys.stdout.write(text)
                sys.stdout.flush()
                self.log.write(text)
                # A cancelled job ends this process without notice; what is not on disk then is lost.
                self.log.flush()

    def close(self) -> None:
        with self.lock:
            self.closed = True


def prepare_progress(folder: Path) -> tuple[list[str], dict[str, str]]:
    """Extra pytest options and variables that make the processes note their tests in a fresh folder."""
    if not (Path(__file__).with_name("slice_progress.py")).is_file():
        return [], {}
    if folder.is_dir():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    return ["-p", "scripts.ci.slice_progress"], {"UNIT_SLICE_PROGRESS": str(folder.resolve())}


def run_logged(command: list[str], args: argparse.Namespace, began: float) -> int:
    """Run pytest, copy its output into the log and return its exit code; watching it is optional."""
    options: list[str] = []
    variables: dict[str, str] = {}
    trouble = None
    if args.progress:
        try:
            options, variables = prepare_progress(args.progress)
        except OSError as error:
            trouble = error
    with (
        args.log.open("w") as log,
        subprocess.Popen(
            [*command, *options],
            cwd=ROOT,
            env={**os.environ, **variables},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        ) as process,
    ):
        if process.stdout is None:
            raise ValueError("Missing pytest output pipe")
        output = Output(log)
        if variables:
            try:
                import slice_watch

                stacks_at = None if args.stacks_after is None else began + args.stacks_after
                slice_watch.start(
                    args.progress.resolve(), lambda text: output.write(text + "\n"), args.watch_interval, stacks_at
                )
            except Exception as error:
                trouble = error
        if trouble:
            output.write(f"test_slices: slice runs without a watcher ({type(trouble).__name__})\n")
        for line in process.stdout:
            output.write(line)
        output.close()
        return process.wait()


def main() -> int:
    began = time.monotonic()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slices", type=int, default=3)
    # ``slowest`` runs only the heaviest slice: the Stage smoke run (Refs #3121).
    parser.add_argument("--index", type=slice_index)
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--collection", type=Path)
    parser.add_argument("--weights", type=Path, default=WEIGHTS)
    parser.add_argument("--validate", type=Path)
    parser.add_argument("--durations", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, default=WEIGHTS)
    parser.add_argument("--coverage-dir", type=Path)
    parser.add_argument("--test-result")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--log", type=Path)
    parser.add_argument("--progress", type=Path, help="folder for the last test of each process (needs --log)")
    parser.add_argument("--watch-interval", type=float, default=30, help="seconds between two lines about the run")
    parser.add_argument("--stacks-after", type=float, help="seconds after which the stacks are printed once")
    parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        if args.durations:
            update_weights(args.durations, args.output)
            return 0
        if args.coverage_dir:
            validate_coverage(args.coverage_dir, args.test_result, args.slices)
            return 0
        if args.collection:
            output = args.collection.read_text()
        else:
            result = subprocess.run(
                [sys.executable, "-m", "pytest", *SELECTION, "--collect-only", "-q", "-p", "no:cacheprovider"],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            if result.returncode:
                sys.stderr.write(result.stdout + result.stderr)
                return result.returncode
            output = result.stdout
        files = collected_files(output)
        if args.validate:
            validate_partition(files, json.loads(args.validate.read_text()))
            return 0
        weights = json.loads(args.weights.read_text())
        buckets = partition(files, weights, args.slices)
        if args.summary:
            for index, bucket in enumerate(buckets, 1):
                seconds = sum(weights.get(path, DEFAULT_WEIGHT) for path in bucket)
                print(
                    f"Slice {index}: {len(bucket)} files, {sum(files[path] for path in bucket)} tests, "
                    f"{seconds / 60:.2f} weighted minutes"
                )
            return 0
        if args.index == SLOWEST:
            args.index = slowest_index(buckets, weights)
            print(f"test_slices: slowest slice: {args.index} of {args.slices}", file=sys.stderr)
        if args.index is None or not 1 <= args.index <= args.slices:
            raise ValueError("Specify --index within the slice count or --summary")
        bucket = buckets[args.index - 1]
        if args.run:
            extra = args.pytest_args
            if extra[:1] == ["--"]:
                extra = extra[1:]
            command = [sys.executable, "-m", "pytest", *bucket, *SELECTION, *extra]
            if args.log:
                return run_logged(command, args, began)
            return subprocess.call(command, cwd=ROOT)
        print("\n".join(bucket))
        return 0
    except (ValueError, OSError, TypeError) as error:
        print(f"test_slices: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
