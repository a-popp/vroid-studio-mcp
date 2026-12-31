#!/usr/bin/env python3
"""Send one command to the raw TCP protocol of a running vroid-studio-mcp instance.

    python3 tools/tcp_cmd.py "state"
    python3 tools/tcp_cmd.py "test argparsetest"   # run an in-plugin test; exit 1 on failure

The bearer token is read from the machine-local plugin configuration (never printed, never
accepted as a command-line argument so it cannot leak into shell history or CI logs). Search
order: $GAME_DIR, run/game, the standard Steam install path. Exit code is non-zero when the
command errors or a test reports failure.
"""
import json
import os
import socket
import sys

TCP = ("127.0.0.1", 17890)
CONFIG_NAME = os.path.join("BepInEx", "config", "com.kokokoshka.vroidstudiomcp.servers.json")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def find_config():
    candidates = []
    if os.environ.get("GAME_DIR"):
        candidates.append(os.environ["GAME_DIR"])
    candidates.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run", "game"))
    candidates.append(os.path.join("E:\\", "Steam", "steamapps", "common", "VRoid Studio"))
    for base in candidates:
        path = os.path.join(base, CONFIG_NAME)
        if os.path.isfile(path):
            return path
    return None


def load_token():
    cfg = find_config()
    if not cfg:
        return None
    try:
        data = json.load(open(cfg, encoding="utf-8"))
        return data.get("auth_token") or data.get("authToken")
    except (OSError, json.JSONDecodeError):
        return None


def send(command, timeout=120.0):
    token = load_token()
    with socket.create_connection(TCP, timeout=5) as sock:
        sock.settimeout(timeout)
        f = sock.makefile("rw", encoding="utf-8", newline="\n")
        if token:
            f.write("auth " + token + "\n")
            f.flush()
            handshake = json.loads(f.readline().rstrip("\n") or "{}")
            if not handshake.get("ok"):
                return {"ok": False, "error": "TCP authentication failed"}
        f.write(command + "\n")
        f.flush()
        return json.loads(f.readline().rstrip("\n") or "{}")


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    command = sys.argv[1]
    try:
        result = send(command)
    except (OSError, json.JSONDecodeError) as e:
        print(f"tcp_cmd: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    text = json.dumps(result, ensure_ascii=False, indent=1)
    print(text[:4000])
    if not result.get("ok"):
        return 1
    # `test <name>` returns ok with a result string; a failing test reports ok:false already,
    # but guard against a test payload that embeds a failure marker.
    payload = result.get("result")
    if isinstance(payload, str) and "fail" in payload.lower() and command.startswith("test "):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
