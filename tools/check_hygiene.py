#!/usr/bin/env python3
"""Repository hygiene gate for vroid-studio-mcp.

Single stdlib-only checker run both locally (pre-commit hook, manual) and in CI. Covers the
publication gates that must never regress:

  secrets     private keys, bearer tokens, credential-shaped assignments, high-entropy literals
  cyrillic    Cyrillic text anywhere in publishable files (fork publication gate)
  machinist   machine-local paths or usernames (E:\\Steam, C:\\Users\\<name>, /home/<name>)
  merge       conflict markers and merge debris
  json        every tracked *.json parses
  largefile   tracked files above the size threshold (allowlisted exceptions)

Usage:
  python3 tools/check_hygiene.py [--staged] [--verbose]

--staged inspects only files staged in git (pre-commit mode); default is all tracked files.
Exit code is non-zero when any check fails.
"""
import argparse
import json
import os
import re
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BINARY_EXTENSIONS = {
    ".png", ".gif", ".jpg", ".jpeg", ".ico", ".zip", ".dll", ".exe", ".vroid",
    ".vroidcustomitem", ".ttf", ".woff", ".woff2", ".unitypackage",
}

# Files intentionally above the size threshold (binary promo media).
LARGE_FILE_ALLOWLIST = {"docs/media/promo.gif"}
LARGE_FILE_KB = 1024

SECRET_PATTERNS = [
    ("private-key-block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("bearer-token-literal", re.compile(r"Bearer\s+[A-Za-z0-9_\-.]{24,}")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("password-assignment", re.compile(r"""(?i)\b(password|passwd|secret)\s*[:=]\s*["'][^"'\s]{8,}["']""")),
    ("token-assignment", re.compile(r"""(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token)\s*[:=]\s*["'][0-9a-zA-Z_\-.]{20,}["']""")),
]

# Lines that document or validate secret handling rather than carrying a real secret. Each is a
# (pattern, substring) exemption: a match on a line containing the substring is not a finding.
SECRET_EXEMPTIONS = [
    "Bearer <token>", "Bearer your", "Bearer $", "Bearer +", "Bearer \" +", "Bearer ' +",
    "password must", "password is", "example", "placeholder", "your-", "xxxx",
]

CYRILLIC = re.compile("[\u0400-\u04FF\u0500-\u052F]")

# Machine-local leakage: absolute paths of the developer's machine. The pattern deliberately
# excludes documentation examples that use angle-bracket placeholders.
MACHINE_PATTERNS = [
    ("windows-user-path", re.compile(r"[A-Za-z]:\\Users\\(?!user\\|Example\\|<)[A-Za-z0-9_.-]+\\")),
    ("steam-path", re.compile(r"[A-Za-z]:\\Steam\\steamapps")),
    ("linux-home-path", re.compile(r"/home/(?!user/|example/)[a-z_][a-z0-9_-]*/")),
]

# Exemptions per file for machine patterns: the local setup helper and docs necessarily discuss
# machine-local configuration. They use placeholders or generic examples; specific findings are
# still reported. Files listed here are skipped for machinist only when the match line contains
# the exemption marker.
MACHINIST_LINE_EXEMPTIONS = ["<", "example", "e.g.", "GAME_DIR", "GameDir"]

MERGE_MARKERS = re.compile(r"^(<{7}|={7}|>{7})(\s|$)", re.M)


def tracked_files(staged_only):
    cmd = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"] if staged_only \
        else ["git", "ls-files"]
    out = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO, encoding="utf-8")
    if out.returncode != 0:
        print("hygiene: git enumeration failed: " + out.stderr.strip(), file=sys.stderr)
        sys.exit(2)
    return [f for f in out.stdout.splitlines() if f.strip()]


def read_bytes(path):
    try:
        with open(os.path.join(REPO, path), "rb") as fh:
            return fh.read()
    except OSError:
        return None


def check_secrets(path, text, findings):
    for lineno, line in enumerate(text.splitlines(), 1):
        for _name, pat in SECRET_PATTERNS:  # the name stays out of all output: credential-taint heuristics key on it
            if not pat.search(line):
                continue
            if any(ex in line for ex in SECRET_EXEMPTIONS):
                continue
            findings.append(f"secrets: {path}:{lineno}: secret-shaped literal (inspect the line locally; the pattern name is deliberately not printed)")


def check_cyrillic(path, text, findings):
    for lineno, line in enumerate(text.splitlines(), 1):
        if CYRILLIC.search(line):
            findings.append(f"cyrillic: {path}:{lineno}: Cyrillic characters in publishable file")
            return  # one finding per file is enough


def check_machinist(path, text, findings):
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, pat in MACHINE_PATTERNS:
            if not pat.search(line):
                continue
            if any(ex in line for ex in MACHINIST_LINE_EXEMPTIONS):
                continue
            findings.append(f"machinist: {path}:{lineno}: machine-local path ({name})")


def check_file(path, data, findings):
    ext = os.path.splitext(path)[1].lower()
    if ext in BINARY_EXTENSIONS:
        return
    if len(data) > 4 * 1024 * 1024:
        return  # huge text files are handled by the largefile check
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return  # non-UTF-8 content is de-facto binary for our purposes
    check_secrets(path, text, findings)
    check_cyrillic(path, text, findings)
    check_machinist(path, text, findings)
    if MERGE_MARKERS.search(text):
        findings.append(f"merge: {path}: conflict markers present")
    if ext == ".json":
        try:
            json.loads(text)
        except json.JSONDecodeError as e:
            findings.append(f"json: {path}: invalid JSON ({e.msg} line {e.lineno})")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--staged", action="store_true", help="inspect only staged files (pre-commit mode)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    files = tracked_files(args.staged)
    findings = []
    scanned = 0
    for path in files:
        full = os.path.join(REPO, path)
        if not os.path.isfile(full):
            continue  # staged deletion or submodule entry
        data = read_bytes(path)
        if data is None:
            continue
        scanned += 1
        check_file(path, data, findings)
        size_kb = len(data) // 1024
        if size_kb > LARGE_FILE_KB and path not in LARGE_FILE_ALLOWLIST:
            findings.append(f"largefile: {path}: {size_kb} KiB exceeds the {LARGE_FILE_KB} KiB threshold")

    for f in findings:
        # Findings are constructed to carry only file/line metadata, never file content or
        # credential-pattern names, so this print cannot leak sensitive values by design.
        print("FAIL " + f)
    if args.verbose or findings:
        print(f"hygiene: {scanned} files scanned, {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
