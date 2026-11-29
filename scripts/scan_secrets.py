"""Fail-closed scan of repository text for high-confidence credential material.

The scanner reports only a rule name and file/line, never the matching value.
It is a detection backstop, not a substitute for secret rotation or a vault.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path


RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS_ACCESS_KEY", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("SLACK_TOKEN", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
    ("PRIVATE_KEY", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("KITE_CREDENTIAL", re.compile(
        r"(?i)\bKITE_(?:API_KEY|API_SECRET|ACCESS_TOKEN)\s*=\s*['\"]?([A-Za-z0-9._-]{16,})"
    )),
)
PLACEHOLDERS = {"YOUR_API_KEY", "YOUR_SECRET", "REPLACE_ME", "CHANGEME", "EXAMPLE"}
ASSIGNED_SECRET = re.compile(
    r"(?i)\b(?:api[_-]?key|api[_-]?secret|access[_-]?token|password|client[_-]?secret)"
    r"\s*[:=]\s*['\"]?([A-Za-z0-9_./+=-]{20,})"
)


def tracked_paths(root: Path, include_untracked: bool) -> list[Path]:
    args = ["git", "ls-files", "--cached"]
    if include_untracked:
        args.extend(("--others", "--exclude-standard"))
    try:
        result = subprocess.run(args, cwd=root, check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError("cannot enumerate repository files with git") from exc
    paths: list[Path] = []
    for raw in result.stdout.splitlines():
        candidate = root / raw
        if candidate.is_file():
            paths.append(candidate)
    return sorted(set(paths))


def scan(paths: list[Path], root: Path) -> list[str]:
    findings: list[str] = []
    for path in paths:
        try:
            if path.stat().st_size > 5_000_000:
                continue
            raw = path.read_bytes()
            if b"\0" in raw:
                continue
            text = raw.decode("utf-8")
        except (OSError, UnicodeError):
            continue
        for line_number, line in enumerate(text.splitlines(), 1):
            for label, pattern in (*RULES, ("ASSIGNED_SECRET", ASSIGNED_SECRET)):
                match = pattern.search(line)
                if match is None:
                    continue
                value = match.group(1) if match.lastindex else match.group(0)
                if value.upper() in PLACEHOLDERS:
                    continue
                findings.append(f"{path.relative_to(root).as_posix()}:{line_number}: {label}")
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--include-untracked", action="store_true",
                        help="include non-ignored untracked files (useful before committing)")
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        findings = scan(tracked_paths(root, args.include_untracked), root)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if findings:
        print("Credential-like material detected; values are intentionally withheld:")
        print("\n".join(findings))
        return 1
    print("Secret scan passed; no high-confidence credential patterns found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
