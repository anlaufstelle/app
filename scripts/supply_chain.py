#!/usr/bin/env python3
"""Run every supply-chain check and end with one line per part (``make supply-chain``, Refs #3379).

Parts: the full image scan (app image and third-party images), ``pip-audit``, ``make audit-js`` and
the preview of deadlines and updates, which reads the report of this scan. A red part does not stop
the others. Exit 0: every part OK; exit 1 otherwise. The preview is OK when it could complete all its
checks; its notices are listed in its own output.
"""

from __future__ import annotations

import argparse
import subprocess  # noqa: S404
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
Part = tuple[str, list[str]]


def parts(app_image: list[str], out_dir: Path, level: str, source_commit: str) -> list[Part]:
    """Name and command of every part; ``app_image`` is the app image option of the scan."""
    scripts = ROOT / "scripts"
    scan = [sys.executable, str(scripts / "scan_images.py"), *app_image, "--level", level, "--out-dir", str(out_dir)]
    preview = [sys.executable, str(scripts / "supply_chain_preview.py")]
    return [
        ("image scan", [*scan, "--source-commit", source_commit]),
        ("pip-audit", [str(Path(sys.executable).parent / "pip-audit"), "-r", "requirements.txt"]),
        ("audit-js", ["make", "--no-print-directory", "audit-js", f"PYTHON={sys.executable}"]),
        ("preview", [*preview, "--report", str(out_dir / "image-scan-report.json")]),
    ]


def run(commands: list[Part]) -> int:
    results = []
    for name, command in commands:
        print(f"\n━━━ {name}", flush=True)
        try:
            code = subprocess.run(command, cwd=ROOT, check=False).returncode  # noqa: S603
        except OSError as exc:
            print(f"{name}: {exc}", file=sys.stderr)
            results.append((name, "FAILED (not available)"))
            continue
        results.append((name, "OK" if code == 0 else f"FAILED (exit {code})"))
    print("\n== supply chain ==")
    for name, result in results:
        print(f"{name}: {result}")
    return 0 if all(result == "OK" for _, result in results) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Image scan, pip-audit, audit-js and preview in one run.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--build-app-image", action="store_true", help="build the app image locally and scan it")
    group.add_argument("--local-app-image", help="scan this image of the local Docker as the app image")
    group.add_argument("--app-image", help="published app image as <repo>@sha256:<digest>")
    parser.add_argument("--out-dir", required=True, type=Path, help="directory for the scan reports")
    parser.add_argument("--level", default="high", help="lowest blocking severity of the image scan")
    parser.add_argument("--source-commit", default="", help="full SHA of the scanned source tree")
    args = parser.parse_args(argv)
    if args.build_app_image:
        app_image = ["--build-app-image"]
    elif args.local_app_image:
        app_image = ["--local-app-image", args.local_app_image]
    else:
        app_image = ["--app-image", args.app_image]
    return run(parts(app_image, args.out_dir.resolve(), args.level, args.source_commit))


if __name__ == "__main__":
    sys.exit(main())
