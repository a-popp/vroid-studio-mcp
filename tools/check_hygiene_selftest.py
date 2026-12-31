#!/usr/bin/env python3
"""Negative self-test for check_hygiene.py: the gate must catch planted violations and exempt
placeholders. Runs in CI so a broken regex can never silently disable the publication gates.
Secret-shaped test material is constructed at runtime, never written literally."""
import importlib.util
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "check_hygiene", os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_hygiene.py"))
hyg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hyg)

bs = chr(92)
failures = []


def expect(desc, path, content, want_findings):
    findings = []
    hyg.check_file(path, content.encode("utf-8"), findings)
    got = len(findings)
    if got != want_findings:
        failures.append(f"{desc}: expected {want_findings} finding(s), got {got}: {findings}")
    else:
        print(f"  ok {desc}")


# --- must catch ---
expect("private key block", "x.cs",
       'var k = "' + "-----BEGIN " + "RSA PRIVATE KEY" + "-----" + '";', 1)
expect("token assignment", "x.py",
       'auth_token = "' + "ab12" * 8 + '"', 1)
expect("password assignment", "x.py",
       'password = "' + "xq" + "z9" * 6 + '"', 1)
expect("github token literal", "x.md",
       "use " + "ghp" + "_" + "A1b2" * 10 + " here", 1)
expect("bearer literal", "x.md",
       "Authorization: Bearer " + "cd34" * 9, 1)
expect("windows user path", "x.md",
       "see C:" + bs + "Users" + bs + "RealName" + bs + "docs", 1)
expect("linux home path", "x.md",
       "clone into /home/al" + "exk/dev please", 1)
expect("cyrillic", "x.md",
       "text " + chr(0x41F) + chr(0x440) + chr(0x430) + " cyrillic", 1)
expect("merge markers", "x.md",
       "a\n<" * 1 + "\n" + "<" * 7 + " HEAD\nstuff\n" + "=" * 7 + "\nother\n" + ">" * 7 + " branch\n", 1)
expect("cyrillic in json is still cyrillic", "x.json",
       '{"key": "' + chr(0x437) + chr(0x43D) + chr(0x430) + '"}', 1)

# --- must NOT catch ---
expect("bearer placeholder", "x.md", "send Authorization: Bearer <token> here", 0)
expect("bearer concatenation", "x.cs", 'hdrs["Authorization"] = "Bearer " + token', 0)
expect("user placeholder path", "x.md", "open /home/user/model.vroid then", 0)
expect("windows user placeholder", "x.md", "path C:" + bs + "Users" + bs + "user" + bs + "m.vroid", 0)
expect("angle-bracket placeholder", "x.md", "/home/<you>/dev", 0)  # not a valid linux-user match anyway
expect("docs example mention", "x.md", "auth_token is generated automatically when absent", 0)
expect("normal english text", "x.md", "the quick brown fox jumps over the lazy dog", 0)

if failures:
    for f in failures:
        print("FAIL " + f)
    print(f"\n{len(failures)} self-test failure(s)")
    sys.exit(1)
print("hygiene self-test passed")
