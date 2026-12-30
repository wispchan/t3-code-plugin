#!/usr/bin/env python3
"""Verify built desktop payloads or CLI archives contain zero forbidden telemetry indicators."""

from __future__ import annotations

import os
import pathlib
import re
import sys
import tarfile

LITERALS: tuple[tuple[str, bytes], ...] = (
    ("posthog-ingest-host", b"ingest.t3.codes"),
    ("posthog-api-key", b"phc_XOWci4oZP4VvLiEyrFqkFjP4CZn55mjYYBMREK5Wd6m"),
    ("axiom-dataset-header", b"X-Axiom-Dataset"),
    ("posthog-key-env", b"T3CODE_POSTHOG_KEY"),
    ("posthog-host-env", b"T3CODE_POSTHOG_HOST"),
    ("telemetry-key-env", b"T3CODE_TELEMETRY_KEY"),
    ("telemetry-host-env", b"T3CODE_TELEMETRY_HOST"),
    ("telemetry-flush-batch-env", b"T3CODE_TELEMETRY_FLUSH_BATCH_SIZE"),
    ("telemetry-max-buffer-env", b"T3CODE_TELEMETRY_MAX_BUFFERED_EVENTS"),
    ("telemetry-install-id-err", b"Failed to read telemetry install ID"),
    ("analytics-device-id", b"t3code:analytics-device-id"),
)
CLERK_RE = re.compile(rb"pk_(?:live|test)_[A-Za-z0-9_-]{12,}")
TEXT_EXTS = {".js", ".mjs", ".cjs", ".json", ".yml", ".yaml", ".html", ".txt"}


def scan_stream(fh, rel: str, findings: list[tuple[str, str, str]]) -> None:
    tail = b""
    hit_rules: set[str] = set()
    while True:
        chunk = fh.read(1024 * 1024)
        if not chunk:
            break
        win = tail + chunk
        for rule, needle in LITERALS:
            if rule not in hit_rules and needle in win:
                hit_rules.add(rule)
                findings.append((rel, rule, needle.decode("utf-8", "replace")))
        if "clerk-publishable-key" not in hit_rules:
            match = CLERK_RE.search(win)
            if match:
                hit_rules.add("clerk-publishable-key")
                findings.append((rel, "clerk-publishable-key", match.group(0).decode("utf-8", "replace")))
        tail = win[-4096:]


def scan_directory(root: pathlib.Path) -> tuple[int, list[tuple[str, str, str]]]:
    findings: list[tuple[str, str, str]] = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            p = pathlib.Path(dirpath) / name
            if p.is_symlink() or not p.is_file():
                continue
            lower = name.lower()
            rel = p.relative_to(root).as_posix()
            if lower == "app-update.yml":
                findings.append((rel, "app-update-yml", "forbidden auto-updater metadata present"))
                continue
            if lower.endswith(".map"):
                continue
            if p.suffix.lower() in TEXT_EXTS or p.suffix.lower() == ".asar":
                scanned += 1
                with p.open("rb") as fh:
                    scan_stream(fh, rel, findings)
    return scanned, findings


def scan_tarball(archive: pathlib.Path) -> tuple[int, list[tuple[str, str, str]]]:
    findings: list[tuple[str, str, str]] = []
    scanned = 0
    with tarfile.open(archive, "r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = os.path.basename(member.name)
            lower = name.lower()
            if lower == "app-update.yml":
                findings.append((member.name, "app-update-yml", "forbidden auto-updater metadata present"))
                continue
            if lower.endswith(".map"):
                continue
            suffix = pathlib.Path(name).suffix.lower()
            if suffix in TEXT_EXTS or suffix == ".asar" or name == "t3":
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                scanned += 1
                with fh:
                    scan_stream(fh, member.name, findings)
    return scanned, findings


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("Usage: verify-no-telemetry.py <dir-or-tar.gz> [...]", file=sys.stderr)
        return 2
    total_findings: list[tuple[str, str, str, str]] = []
    total_scanned = 0
    for raw in argv[1:]:
        target = pathlib.Path(raw)
        if not target.exists():
            print(f"ERROR: target not found: {target}", file=sys.stderr)
            return 2
        if target.is_dir():
            scanned, findings = scan_directory(target)
        elif tarfile.is_tarfile(target):
            scanned, findings = scan_tarball(target)
        else:
            print(f"ERROR: unsupported target type: {target}", file=sys.stderr)
            return 2
        total_scanned += scanned
        for rel, rule, detail in findings:
            total_findings.append((str(target), rel, rule, detail))
        print(f"Scanned {scanned} file(s) in {target} ({len(findings)} finding(s)).")

    if total_findings:
        print(
            f"FAILED: {len(total_findings)} forbidden telemetry/cloud indicator(s) across {total_scanned} file(s):",
            file=sys.stderr,
        )
        for target, rel, rule, detail in total_findings:
            print(f"  - [{rule}] {target}::{rel}: {detail}", file=sys.stderr)
        return 1
    print(f"OK: verified {total_scanned} file(s) with 0 telemetry findings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
