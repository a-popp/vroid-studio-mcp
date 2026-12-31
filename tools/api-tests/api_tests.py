#!/usr/bin/env python3
"""External API test harness for vroid-studio-mcp.

Runs against a *running* app (TCP command socket + MCP HTTP endpoint) and checks the things an
in-plugin test cannot: the transport/protocol itself, queue semantics under concurrency, and an
end-to-end "change -> the MCP-screenshot actually changed" render scenario.

The in-plugin tests (Tests/*.cs, `test <name> <path>` over TCP) cover deterministic engine
behaviour on the main thread. This harness is deliberately external: an in-process test that called
the MCP endpoint would deadlock, because MCP calls and the test coroutine share the same
main-thread command queue.

Usage (assumes the app is already running):
    python3 tools/api-tests/api_tests.py --model /path/to/model.vroid
    python3 tools/api-tests/api_tests.py --suite protocol
    python3 tools/api-tests/api_tests.py --list

Exit code is non-zero if any check fails.
"""
import argparse
import base64
import hashlib
import http.client
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor

# Windows consoles may default to a legacy code page; protocol details can contain Unicode paths/labels.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_TCP = "127.0.0.1:17890"
DEFAULT_MCP = "http://127.0.0.1:17891/mcp/"


class Fail(Exception):
    pass

def load_machine_token():
    """Read the bearer token from the machine-local plugin configuration, when present.
    Never printed. Search order mirrors the local dev setup: $GAME_DIR, run/game relative to
    the repository, then the standard Steam installation path."""
    candidates = []
    if os.environ.get("GAME_DIR"):
        candidates.append(os.environ["GAME_DIR"])
    candidates.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run", "game"))
    candidates.append(os.path.join("E:\\", "Steam", "steamapps", "common", "VRoid Studio"))
    for base in candidates:
        cfg = os.path.join(base, "BepInEx", "config", "com.kokokoshka.vroidstudiomcp.servers.json")
        if os.path.isfile(cfg):
            try:
                data = json.load(open(cfg, encoding="utf-8"))
                token = data.get("auth_token") or data.get("authToken")
                if token:
                    return token
            except (OSError, json.JSONDecodeError):
                pass
    return None



def decode_png_rgb(data):
    """Decode the plugin's 8-bit non-interlaced RGB/RGBA PNG screenshots with stdlib only."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise Fail("screenshot: not a PNG")
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    compressed = bytearray()
    while pos + 12 <= len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        kind = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width = int.from_bytes(payload[0:4], "big")
            height = int.from_bytes(payload[4:8], "big")
            bit_depth, color_type, _compression, _filter, interlace = payload[8:13]
        elif kind == b"IDAT":
            compressed.extend(payload)
        elif kind == b"IEND":
            break
    if bit_depth != 8 or color_type not in (2, 6) or interlace != 0:
        raise Fail(f"screenshot: unsupported PNG format depth={bit_depth} type={color_type} interlace={interlace}")
    channels = 3 if color_type == 2 else 4
    stride = width * channels
    raw = zlib.decompress(bytes(compressed))
    rows = []
    prev = bytearray(stride)
    offset = 0
    for _y in range(height):
        filter_type = raw[offset]
        row = bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        if filter_type == 1:  # Sub
            for i in range(channels, stride):
                row[i] = (row[i] + row[i - channels]) & 0xff
        elif filter_type == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xff
        elif filter_type == 3:  # Average
            for i in range(stride):
                left = row[i - channels] if i >= channels else 0
                row[i] = (row[i] + ((left + prev[i]) // 2)) & 0xff
        elif filter_type == 4:  # Paeth
            for i in range(stride):
                a = row[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                pp = a + b - c
                pa = abs(pp - a)
                pb = abs(pp - b)
                pc = abs(pp - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                row[i] = (row[i] + pred) & 0xff
        elif filter_type != 0:
            raise Fail(f"screenshot: unsupported PNG filter {filter_type}")
        if channels == 3:
            rows.append(row)
        else:
            rgb = bytearray(width * 3)
            rgb[0::3] = row[0::4]
            rgb[1::3] = row[1::4]
            rgb[2::3] = row[2::4]
            rows.append(rgb)
        prev = row
    return width, height, b"".join(rows)


PNG_SIG = bytes([137, 80, 78, 71, 13, 10, 26, 10])


def encode_png_rgba(width, height, rgba):
    """Encode raw RGBA bytes as an 8-bit non-interlaced PNG with stdlib only (filter type 0)."""
    def chunk(kind, payload):
        body = kind + payload
        return len(payload).to_bytes(4, "big") + body + zlib.crc32(body).to_bytes(4, "big")
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(rgba[y * stride:(y + 1) * stride])
    ihdr = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, 6, 0, 0, 0])
    return PNG_SIG + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")


def decode_png_rgba_pixels(data):
    """Decode an 8-bit non-interlaced RGBA PNG (color type 6) into (width, height, bytearray RGBA),
    handling all standard row filters. Used for texture-layer roundtrips where alpha matters."""
    if not data.startswith(PNG_SIG):
        raise Fail("not a PNG")
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    compressed = bytearray()
    while pos + 12 <= len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        kind = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width = int.from_bytes(payload[0:4], "big")
            height = int.from_bytes(payload[4:8], "big")
            bit_depth, color_type, _c, _f, interlace = payload[8:13]
        elif kind == b"IDAT":
            compressed.extend(payload)
        elif kind == b"IEND":
            break
    if bit_depth != 8 or color_type != 6 or interlace != 0:
        raise Fail(f"unsupported PNG for rgba decode depth={bit_depth} type={color_type}")
    channels = 4
    stride = width * channels
    raw = zlib.decompress(bytes(compressed))
    out = bytearray(width * height * channels)
    prev = bytearray(stride)
    offset = 0
    for y in range(height):
        filter_type = raw[offset]
        row = bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        if filter_type == 1:
            for i in range(channels, stride):
                row[i] = (row[i] + row[i - channels]) & 0xff
        elif filter_type == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xff
        elif filter_type == 3:
            for i in range(stride):
                left = row[i - channels] if i >= channels else 0
                row[i] = (row[i] + ((left + prev[i]) // 2)) & 0xff
        elif filter_type == 4:
            for i in range(stride):
                a = row[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                pp = a + b - c
                pa, pb, pc = abs(pp - a), abs(pp - b), abs(pp - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                row[i] = (row[i] + pred) & 0xff
        elif filter_type != 0:
            raise Fail(f"unsupported PNG filter {filter_type}")
        out[y * stride:(y + 1) * stride] = row
        prev = row
    return width, height, out


def png_difference(before, after, threshold=8):
    """Return differing-pixel statistics for two same-sized screenshot PNG byte strings."""
    wb, hb, pb = decode_png_rgb(before)
    wa, ha, pa = decode_png_rgb(after)
    if (wb, hb) != (wa, ha):
        return {"size_changed": True, "changed": wb * hb, "pixels": wb * hb, "fraction": 1.0}
    changed = 0
    total = wb * hb
    for i in range(0, total * 3, 3):
        if (abs(pb[i] - pa[i]) > threshold or abs(pb[i + 1] - pa[i + 1]) > threshold
                or abs(pb[i + 2] - pa[i + 2]) > threshold):
            changed += 1
    return {"size_changed": False, "changed": changed, "pixels": total, "fraction": changed / total if total else 0.0}


class Harness:
    def __init__(self, tcp, mcp, model, timeout, verbose=False, bearer=None):
        self.tcp_host, self.tcp_port = tcp.rsplit(":", 1)
        self.tcp_port = int(self.tcp_port)
        self.mcp = mcp
        self.model = model
        self.timeout = timeout
        self.verbose = verbose
        self.bearer = bearer
        self.passed = 0
        self.failed = 0
        self._id = 0
        self._eye_category = None

    # ---------- reporting ----------
    def check(self, name, cond, detail=None):
        if cond:
            self.passed += 1
            print(f"  PASS {name}" + (f"  {detail}" if detail else ""))
        else:
            self.failed += 1
            print(f"  FAIL {name}" + (f"  {detail}" if detail else ""))

    def info(self, msg):
        if self.verbose:
            print(f"       {msg}")

    # ---------- MCP ----------
    def _next_id(self):
        self._id += 1
        return self._id

    def mcp_raw(self, payload, timeout=None, headers=None, auth=True):
        body = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
        hdrs = {"Content-Type": "application/json"}
        if auth and self.bearer:
            hdrs["Authorization"] = "Bearer " + self.bearer
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(self.mcp, data=body, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def mcp_rpc(self, method, params=None, timeout=None):
        payload = {"jsonrpc": "2.0", "id": self._next_id(), "method": method}
        if params is not None:
            payload["params"] = params
        status, raw = self.mcp_raw(payload, timeout)
        doc = json.loads(raw) if raw else None
        return status, doc

    def tool_raw(self, name, args=None):
        return self.mcp_rpc("tools/call", {"name": name, "arguments": args or {}})

    def tool_text(self, name, args=None, timeout=None):
        status, doc = self.mcp_rpc("tools/call", {"name": name, "arguments": args or {}}, timeout)
        if doc is None or "result" not in doc:
            raise Fail(f"{name}: no result ({status} {doc})")
        res = doc["result"]
        text = "".join(b.get("text", "") for b in res.get("content", []))
        return res.get("isError", False), text

    def tool_ok(self, name, args=None, timeout=None):
        err, text = self.tool_text(name, args, timeout)
        if err:
            raise Fail(f"{name}: {text}")
        return text

    def screenshot_png(self):
        status, doc = self.mcp_rpc("tools/call", {"name": "screenshot", "arguments": {"mode": "inline"}})
        if doc is None or "result" not in doc:
            raise Fail(f"screenshot: no result ({status})")
        for block in doc["result"].get("content", []):
            if block.get("type") == "image" and block.get("data"):
                return base64.b64decode(block["data"])
        raise Fail("screenshot: no image block")

    def screenshot_sha(self):
        return hashlib.sha256(self.screenshot_png()).hexdigest()

    def stable_png(self, need=3, timeout=15.0):
        """Screenshot bytes once `need` consecutive frames agree (scene settled)."""
        last = None
        stable = 0
        t0 = time.time()
        while time.time() - t0 < timeout:
            png = self.screenshot_png()
            if png == last:
                stable += 1
                if stable >= need:
                    return png
            else:
                stable = 1
                last = png
            time.sleep(0.05)
        return last

    def stable_sha(self, need=3, timeout=15.0):
        png = self.stable_png(need, timeout)
        return hashlib.sha256(png).hexdigest() if png is not None else None

    # ---------- TCP ----------
    def tcp_line(self, line, timeout=None):
        with socket.create_connection((self.tcp_host, self.tcp_port), timeout=5) as s:
            s.settimeout(timeout or self.timeout)
            f = s.makefile("rw", encoding="utf-8", newline="\n")
            if self.bearer:
                f.write("auth " + self.bearer + "\n")
                f.flush()
                handshake = json.loads(f.readline().rstrip("\n") or "{}")
                if not handshake.get("ok"):
                    raise Fail("TCP authentication failed")
            f.write(line + "\n")
            f.flush()
            return f.readline().rstrip("\n")

    def tcp_state(self):
        return json.loads(self.tcp_line("state"))["result"]

    def at_model_select(self):
        return self.tcp_state()["in_edit"] is False

    def ensure_model_select(self):
        if not self.at_model_select():
            self.tcp_line("main_menu true")
            for _ in range(40):
                if self.at_model_select():
                    return
                time.sleep(0.25)

    def face_eye_category(self):
        """English UI builds have used both 'Irises' and 'Eyes' for this tab; accept either."""
        if self._eye_category:
            return self._eye_category
        data = json.loads(self.tool_ok("categories", {"section": "Face"}))
        names = {c.get("name") for c in data.get("categories", [])}
        for name in ("Irises", "Eyes"):
            if name in names:
                self._eye_category = name
                return name
        raise Fail("no iris/eye category in Face categories: " + ", ".join(sorted(names)))

    # ---------- suites ----------
    def suite_protocol(self):
        print("[protocol] MCP JSON-RPC")
        status, doc = self.mcp_rpc("initialize", {"protocolVersion": "2025-06-18"})
        self.check("initialize.200", status == 200)
        self.check("initialize.server", doc and doc["result"]["serverInfo"]["name"] == "vroid-studio-mcp")
        self.check("initialize.version", doc and doc["result"]["protocolVersion"] == "2025-06-18")

        status, doc = self.mcp_rpc("initialize", {"protocolVersion": "1999-01-01"})
        self.check("initialize.unknown-version-negotiated",
                   doc and doc["result"]["protocolVersion"] == "2025-06-18",
                   doc and doc["result"]["protocolVersion"])

        status, doc = self.mcp_rpc("tools/list", {})
        names = [t["name"] for t in doc["result"]["tools"]] if doc else []
        for need in ("state", "sections", "open", "enter", "set_param", "screenshot", "exit", "batch", "help", "status"):
            self.check(f"tools-list.{need}", need in names)

        # status is answered out of the main-thread queue and reports queue depth
        try:
            err, text = self.tool_text("status", {})
            sd = json.loads(text) if not err else {}
            self.check("status.shape", (not err) and "queued" in sd, (text or "")[:80])
        except Exception as e:
            self.check("status.shape", False, repr(e)[:100])

        status, doc = self.mcp_rpc("nope/nope", {})
        self.check("unknown-method.-32601", doc and doc["error"]["code"] == -32601)

        # notifications (no id) must not receive a body
        status, raw = self.mcp_raw('{"jsonrpc":"2.0","method":"ping"}')
        self.check("notification.no-body", status == 202 and not raw, f"HTTP {status}")

        # malformed JSON -> JSON-RPC parse error over HTTP 200
        status, raw = self.mcp_raw("this is not json")
        doc = json.loads(raw) if raw else None
        self.check("parse-error.-32700", status == 200 and doc and doc["error"]["code"] == -32700, f"HTTP {status}")

        # top-level JSON-RPC array (batching) is not supported -> graceful -32600, not an HTTP 500
        status, raw = self.mcp_raw(json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]))
        doc = json.loads(raw) if raw else None
        self.check("batch-array.-32600", status == 200 and doc and doc.get("error", {}).get("code") == -32600,
                   f"HTTP {status} {raw[:80]!r}")
        # any non-object root is an invalid request, not a server fault
        status, raw = self.mcp_raw('"just a string"')
        doc = json.loads(raw) if raw else None
        self.check("non-object.-32600", status == 200 and doc and doc.get("error", {}).get("code") == -32600,
                   f"HTTP {status} {raw[:80]!r}")

        # wrong-typed fields must be clean JSON-RPC errors, never an HTTP 500
        for name, body in (("method-number", '{"jsonrpc":"2.0","id":1,"method":5}'),
                           ("id-object", '{"jsonrpc":"2.0","id":{"a":1},"method":"ping"}')):
            status, raw = self.mcp_raw(body)
            doc = json.loads(raw) if raw else None
            self.check(f"malformed.{name}.{'-32600'}",
                       status == 200 and doc and doc.get("error", {}).get("code") == -32600,
                       f"HTTP {status} {raw[:80]!r}")
        status, raw = self.mcp_raw('{"jsonrpc":"2.0","id":1,"method":"tools/call","params":[1]}')
        self.check("malformed.params-array-no500", status == 200, f"HTTP {status}")

        # id echo (integer and string)
        for want in (7, "abc"):
            status, raw = self.mcp_raw(json.dumps({"jsonrpc": "2.0", "id": want, "method": "ping"}))
            doc = json.loads(raw)
            self.check(f"id-echo.{want}", doc.get("id") == want)

        # connection churn: many sequential fresh connections must all be served (a chunked/keep-alive
        # leak used to stall the listener after ~140 requests)
        bad = 0
        for _ in range(300):
            status, raw = self.mcp_raw('{"jsonrpc":"2.0","id":1,"method":"ping"}')
            if status != 200 or not raw:
                bad += 1
        self.check("sequential-300", bad == 0, f"{bad} failures")

    def http_request(self, method, body=None, headers=None, auth=True):
        """Small raw HTTP helper for transport-security checks; returns status/body/headers."""
        url = urllib.parse.urlparse(self.mcp)
        hdrs = {}
        if body is not None:
            hdrs["Content-Type"] = "application/json"
        if auth and self.bearer:
            hdrs["Authorization"] = "Bearer " + self.bearer
        if headers:
            hdrs.update(headers)
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=self.timeout)
        try:
            conn.request(method, url.path or "/", body=body, headers=hdrs)
            res = conn.getresponse()
            data = res.read()
            return res.status, data, {k.lower(): v for k, v in res.getheaders()}
        finally:
            conn.close()

    def tcp_exchange(self, lines, timeout=None):
        with socket.create_connection((self.tcp_host, self.tcp_port), timeout=5) as s:
            s.settimeout(timeout or self.timeout)
            f = s.makefile("rw", encoding="utf-8", newline="\n")
            replies = []
            for line in lines:
                f.write(line + "\n")
                f.flush()
                replies.append(f.readline().rstrip("\n"))
                if line.startswith("auth ") and (not replies[-1] or json.loads(replies[-1]).get("ok") is not True):
                    break
            return replies

    def suite_security(self):
        print("[security] authentication, browser origin, host and size guards")
        ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})

        status, _raw = self.mcp_raw(ping, auth=False)
        self.check("mcp.unauthenticated-401", status == 401, f"HTTP {status}")
        bad_header = "Bearer " + "incorrect"
        status, _raw = self.mcp_raw(ping, headers={"Authorization": bad_header}, auth=False)
        self.check("mcp.wrong-token-401", status == 401, f"HTTP {status}")
        status, body, _hdrs = self.http_request("POST", ping)
        self.check("mcp.authorized-200", status == 200 and b"result" in body, f"HTTP {status}")

        for label, origin in (("cross-origin", "https://evil.example"), ("null-origin", "null")):
            status, _body, hdrs = self.http_request("POST", ping, headers={"Origin": origin})
            self.check(f"mcp.{label}-403", status == 403 and hdrs.get("access-control-allow-origin") in (None, ""),
                       f"HTTP {status} acao={hdrs.get('access-control-allow-origin')!r}")
        status, _body, hdrs = self.http_request("OPTIONS", None, headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,authorization",
        }, auth=False)
        self.check("mcp.preflight-denied", status == 403 and not hdrs.get("access-control-allow-origin"),
                   f"HTTP {status}")

        status, _body, _hdrs = self.http_request("POST", ping, headers={"Host": "evil.example"})
        self.check("mcp.bad-host-403", status == 403, f"HTTP {status}")

        big = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "padding": "x" * (1024 * 1024 + 16)})
        status, _body, _hdrs = self.http_request("POST", big)
        self.check("mcp.oversized-413", status == 413, f"HTTP {status}")

        replies = self.tcp_exchange(["ping"])
        reply = json.loads(replies[0]) if replies and replies[0] else {}
        self.check("tcp.unauthenticated-rejected", reply.get("ok") is False and "authentication" in reply.get("error", ""),
                   reply.get("error"))
        replies = self.tcp_exchange(["auth incorrect", "ping"])
        reply = json.loads(replies[0]) if replies and replies[0] else {}
        self.check("tcp.wrong-token-rejected", reply.get("ok") is False, reply.get("error"))
        try:
            pong = json.loads(self.tcp_line("ping"))
            self.check("tcp.authenticated-ping", pong.get("ok") and pong.get("result") == "pong")
        except Exception as e:
            self.check("tcp.authenticated-ping", False, repr(e)[:100])
        if self.bearer:
            replies = self.tcp_exchange(["auth " + self.bearer, "x" * (64 * 1024 + 1)])
            reply = json.loads(replies[-1]) if replies and replies[-1] else {}
            self.check("tcp.oversized-line-rejected", reply.get("ok") is False and "line too long" in reply.get("error", ""),
                       reply.get("error"))

    def suite_tcp(self):
        print("[tcp] command socket")
        r = json.loads(self.tcp_line("ping"))
        self.check("ping", r.get("ok") and r.get("result") == "pong")
        r = json.loads(self.tcp_line("nosuchcmd"))
        self.check("unknown-command", r.get("ok") is False and "error" in r)
        unicode_probe = "こんにちは"
        r = json.loads(self.tcp_line(unicode_probe))
        self.check("unicode-preserved", r.get("ok") is False and unicode_probe in r.get("error", ""), r.get("error"))
        # batch array
        r = json.loads(self.tcp_line('["ping","state"]'))
        self.check("batch-array", isinstance(r, list) and len(r) == 2 and r[0].get("result") == "pong")
        # json-rpc line
        r = json.loads(self.tcp_line('{"jsonrpc":"2.0","id":5,"method":"ping"}'))
        self.check("jsonrpc-line", r.get("id") == 5 and "result" in r)

    def suite_queue(self):
        print("[queue] concurrency + batching")
        # concurrent read-only requests must all succeed and not deadlock. Retry transient
        # connection errors (the OS/http.sys backlog can drop a few under a cold burst).
        def one(_):
            for _attempt in range(3):
                try:
                    err, _t = self.tool_text("state", {})
                    return not err
                except Exception:
                    time.sleep(0.2)
            return False
        self.tool_text("state", {})  # warm up
        with ThreadPoolExecutor(max_workers=40) as ex:
            res = list(ex.map(one, range(40)))
        self.check("concurrent-40", all(res), f"{sum(res)}/40")

        # a large batch must complete and return one result per op
        n = 200
        status, doc = self.mcp_rpc("tools/call", {"name": "batch",
                                  "arguments": {"operations": [{"method": "ping"} for _ in range(n)]}},
                                   timeout=max(self.timeout, 60))
        text = doc["result"]["content"][0]["text"] if doc and "result" in doc else "[]"
        try:
            arr = json.loads(text)
        except Exception:
            arr = []
        self.check("large-batch-200", len(arr) == n and all(x.get("ok") for x in arr), f"{len(arr)}/{n}")

        # ordering: last write wins, read back through the production handler
        if self.model:
            if self.at_model_select():
                self.tool_ok("open", {"path": self.model})
            path = "Face/Face Sets/Eye Size X"
            for v in ("0.7", "0.2", "0.9"):
                self.tool_ok("set_param", {"section": "Face", "category": "Face Sets", "index": path, "value": v})
            txt = self.tool_ok("enter", {"section": "Face", "category": "Face Sets", "view": "keep"})
            data = json.loads(txt)
            back = [p["value"] for p in data["parameters"] if p["path"] == path]
            self.check("ordering.last-wins", back and abs(float(back[0]) - 0.9) < 1e-6, back)
            self.tool_ok("set_param", {"section": "Face", "category": "Face Sets", "index": path, "value": "0.537"})
        else:
            self.info("ordering check skipped (no model)")

    def suite_guards(self):
        print("[guards] session state machine at the model select")
        self.ensure_model_select()
        for name, args in (("save", {}), ("enter", {"section": "Face", "category": "Face Sets"}),
                           ("set_param", {"section": "Face", "category": "Face Sets", "index": "0", "value": "0"}),
                           ("camera", {"action": "reset"}), ("screenshot", {})):
            err, text = self.tool_text(name, args)
            self.check(f"{name}.rejected-at-select", err and "no model open" in text, text)
        # ui_screenshot is intentionally available without a model (when the dev tool is enabled)
        status, doc = self.mcp_rpc("tools/list", {})
        names = [t["name"] for t in doc["result"]["tools"]] if doc else []
        if "ui_screenshot" in names:
            err, text = self.tool_text("ui_screenshot", {"mode": "inline"}, timeout=max(self.timeout, 30))
            self.check("ui_screenshot.allowed-at-select", not err, text[:80])
        err, text = self.tool_text("open", {"path": "/no/such/model.vroid"})
        self.check("open.missing-file", err and "file not found" in text, text)
        err, text = self.tool_text("open", {"path": "/tmp"})
        self.check("open.directory", err and ("not a file" in text or "file not found" in text), text)

    def suite_fileops(self):
        print("[fileops] save-as overwrite and unsaved-change guards")
        if not self.model:
            self.info("skipped (pass --model)")
            return
        self.ensure_model_select()
        self.tool_ok("open", {"path": self.model})
        with tempfile.TemporaryDirectory() as td:
            first = os.path.join(td, "first.vroid")
            occupied = os.path.join(td, "occupied.vroid")
            bad_ext = os.path.join(td, "model.txt")

            err, text = self.tool_text("save", {"path": bad_ext})
            self.check("saveas.rejects-non-vroid", err and ".vroid" in text, text)

            err, text = self.tool_text("save", {"path": first}, timeout=max(self.timeout, 60))
            self.check("saveas.new-file", not err and os.path.isfile(first), text)
            if os.path.isfile(first):
                shutil.copyfile(first, occupied)
                err, text = self.tool_text("save", {"path": occupied})
                self.check("saveas.existing-refused", err and "overwrite=true" in text, text)
                before = os.path.getsize(occupied)
                err, text = self.tool_text("save", {"path": occupied, "overwrite": True}, timeout=max(self.timeout, 60))
                self.check("saveas.explicit-overwrite", not err and os.path.isfile(occupied), text)
                self.check("saveas.overwrite-wrote-file", not err and os.path.getsize(occupied) >= before)

            # Dirty the model through the production parameter path, then verify destructive session
            # operations require an explicit decision rather than silently discarding it.
            self.tool_ok("enter", {"section": "Face", "category": "Face Sets", "view": "keep"})
            self.tool_ok("set_param", {"section": "Face", "category": "Face Sets", "index": "Face/Face Sets/Eye Size X", "value": "0.8"})
            err, text = self.tool_text("main_menu", {})
            self.check("main-menu.dirty-refused", err and "discard=true" in text, text)
            err, text = self.tool_text("exit", {})
            self.check("exit.dirty-requires-mode", err and "mode=save" in text and "mode=discard" in text, text)
            err, text = self.tool_text("main_menu", {"discard": True}, timeout=max(self.timeout, 30))
            self.check("main-menu.explicit-discard", not err, text)
            self.check("main-menu.returned-select", self.at_model_select())

    def suite_render(self):
        print("[render] change -> MCP screenshot changed (end-to-end)")
        if not self.model:
            self.info("skipped (pass --model)")
            return
        self.ensure_model_select()
        self.tool_ok("open", {"path": self.model})
        st = self.tcp_state()
        self.check("open.edit-ready", st["in_edit"] and st["ready"], st)

        # names are case-sensitive: exact section/category works, a case variant is rejected
        eye = self.face_eye_category()
        err, text = self.tool_text("enter", {"section": "face", "category": eye})
        self.check("case.section-strict", err and "unknown section" in text, text)
        err, text = self.tool_text("enter", {"section": "Face", "category": eye.lower()})
        self.check("case.tab-strict", err and "no tab" in text, text)

        # numeric
        txt = self.tool_ok("enter", {"section": "Face", "category": "Face Sets", "view": "keep"})
        data = json.loads(txt)
        path = "Face/Face Sets/Eye Size X"
        orig = next((p["value"] for p in data["parameters"] if p["path"] == path), None)
        self.tool_ok("set_param", {"section": "Face", "category": "Face Sets", "index": path, "value": "1.0"})
        h_hi = self.stable_sha()
        self.tool_ok("set_param", {"section": "Face", "category": "Face Sets", "index": path, "value": "-1.0"})
        h_lo = self.stable_sha()
        self.check("numeric.screenshot-changed", h_hi != h_lo, f"{str(h_hi)[:8]} vs {str(h_lo)[:8]}")
        rb = json.loads(self.tool_ok("enter", {"section": "Face", "category": "Face Sets", "view": "keep"}))
        rb = next((p["value"] for p in rb["parameters"] if p["path"] == path), None)
        self.check("numeric.readback", rb is not None and abs(float(rb) + 1.0) < 1e-6, rb)
        if orig is not None:
            self.tool_ok("set_param", {"section": "Face", "category": "Face Sets", "index": path, "value": str(orig)})

        # color
        color_path = f"Face/{eye}/Both Eyes"
        self.tool_ok("enter", {"section": "Face", "category": eye, "view": "keep"})
        self.tool_ok("set_param", {"section": "Face", "category": eye, "index": color_path, "value": "#FF0000"})
        h_r = self.stable_sha()
        self.tool_ok("set_param", {"section": "Face", "category": eye, "index": color_path, "value": "#00FF00"})
        h_g = self.stable_sha()
        self.check("color.screenshot-changed", h_r != h_g, f"{str(h_r)[:8]} vs {str(h_g)[:8]}")

        # batch returns captured frames inline (apply -> camera -> capture in one call); args are named
        status, doc = self.mcp_rpc("tools/call", {"name": "batch", "arguments": {"operations": [
            {"method": "enter", "arguments": {"section": "Face", "category": eye, "view": "keep"}},
            {"method": "camera", "arguments": {"action": "frame", "region": "face"}},
            {"method": "screenshot", "arguments": {"mode": "inline"}},
        ]}}, timeout=max(self.timeout, 60))
        content = doc["result"]["content"] if doc and "result" in doc else []
        imgs = [c for c in content if isinstance(c, dict) and c.get("type") == "image"]
        self.check("batch.inline-image", len(imgs) == 1 and imgs[0].get("mimeType") == "image/png",
                   f"{len(content)} content blocks, {len(imgs)} images")

        # globals are reported apart from the category parameter list
        data = json.loads(self.tool_ok("enter", {"section": "Face", "category": "Nose", "view": "keep"}))
        ppaths = [p["path"] for p in data.get("parameters", [])]
        gpaths = [p["path"] for p in data.get("globals", [])]
        self.check("globals.skin-separated", "Skin/Color" in gpaths and "Skin/Color" not in ppaths, gpaths)

        # presets() reports the applied selection (read-only): each entry carries `selected`, and at
        # most one real preset is marked; the clear slot carries null.
        plist = json.loads(self.tool_ok("presets", {"section": "Face", "category": eye}))
        self.check("presets.selected-field", all("selected" in e for e in plist) and len(plist) > 1, f"{len(plist)} entries")
        self.check("presets.selected-single", sum(1 for e in plist if e.get("selected") is True) <= 1,
                   [e.get("name") for e in plist if e.get("selected") is True])

        # invalid set: error + screenshot unchanged (stable, so residual settling cannot fool it).
        # Enter the target category first: entering a category can itself change the preview
        # (edit-mode highlight), and set_param always re-enters it, so compare within one category.
        self.tool_ok("enter", {"section": "Face", "category": "Face Sets", "view": "keep"})
        png0 = self.stable_png()
        err, text = self.tool_text("set_param", {"section": "Face", "category": "Face Sets", "index": path, "value": "NaN"})
        self.check("invalid.nan-error", err and "finite" in text, text)
        err, text = self.tool_text("set_param", {"section": "Face", "category": "Face Sets", "index": "Face/Face Sets/Nope", "value": "0"})
        self.check("invalid.missing-error", err, text)
        png1 = self.stable_png()
        # Exact PNG hashes are too strict for the live editor: a handful of pixels can differ even
        # in consecutive settled frames. Decode the screenshot and require that invalid input causes
        # no material pixel change; valid numeric/color edits are orders of magnitude larger.
        diff = png_difference(png0, png1, threshold=8)
        self.check("invalid.no-render-change", not diff["size_changed"] and diff["fraction"] < 0.0001,
                   f"{diff['changed']}/{diff['pixels']} pixels changed")

        # save-as to a directory: error and fast (must not wait the full fallback timeout on failure).
        # The directory name ends in .vroid so the exercise reaches the directory check rather than
        # the extension guard.
        bad_dir = tempfile.mkdtemp(suffix=".vroid")
        try:
            t0 = time.time()
            err, text = self.tool_text("save", {"path": bad_dir}, timeout=max(self.timeout, 30))
            dt = time.time() - t0
            self.check("save-badpath.error", err and "not a file path" in text, text)
            self.check("save-badpath.fast", dt < 5.0, f"{dt:.2f}s")
        finally:
            try: os.rmdir(bad_dir)
            except OSError: pass

        # failed open: fast + session recoverable
        self.ensure_model_select()
        fd, bad = tempfile.mkstemp(suffix=".vroid")
        os.write(fd, b"not a vroid model\n")
        os.close(fd)
        t0 = time.time()
        err, text = self.tool_text("open", {"path": bad}, timeout=max(self.timeout, 30))
        dt = time.time() - t0
        self.check("failed-open.error", err and "failed to load" in text, text)
        self.check("failed-open.fast", dt < 5.0, f"{dt:.2f}s")
        os.unlink(bad)
        st = self.tcp_state()
        self.check("failed-open.session-reset", st["in_edit"] is False, st)
        self.tool_ok("open", {"path": self.model})
        self.check("failed-open.reopen-ok", self.tcp_state()["in_edit"] is True)

    def suite_stress(self):
        print("[stress] edge arguments must error, not hang")
        self.ensure_model_select()
        eye = "Eyes"
        color_path = "Face/Eyes/Both Eyes"
        if self.model:
            self.tool_ok("open", {"path": self.model})
            eye = self.face_eye_category()
            color_path = f"Face/{eye}/Both Eyes"
        cases = [
            ("camera", {"action": "rotate", "value": 999999}, True),
            ("camera", {"action": "frame", "region": "nose"}, True),
            ("camera", {"action": "frame", "region": "face", "angle": "up"}, True),
            ("set_param", {"section": "Face", "category": eye, "index": color_path, "value": "#11223344"}, True),
            ("preset_preview_range", {"section": "Face", "category": "Face Sets", "start": 2147483647, "count": 12}, True),
            ("preset_preview_list", {"section": "Face", "category": "Face Sets", "indexes": list(range(1, 20))}, True),
        ]
        for name, args, want_err in cases:
            t0 = time.time()
            err, text = self.tool_text(name, args, timeout=max(self.timeout, 45))
            self.check(f"{name}.rejected", bool(err) == want_err and (time.time() - t0) < 30, text[:80])

    # ---------- misuse matrix ----------
    # The threat model is "honest but careless client", not a DoS attacker: every command must answer
    # a wrong/missing/ill-typed argument with a clean error, never HTTP 500, a hang, or a wedged
    # session. After every case the server must still answer (MCP ping bypasses the queue) and a
    # model-open session must stay in_edit.
    def _misuse_case(self, name, tool, args, want_err=True, timeout=None):
        try:
            err, text = self.tool_text(tool, args, timeout)
        except Exception as e:
            self.check(f"misuse.{name}", False, repr(e)[:100])
            return
        self.check(f"misuse.{name}", bool(err) == want_err, (text or "")[:90])

    def _alive(self, model_expected=False):
        try:
            status, doc = self.mcp_rpc("ping", {})
            if status != 200 or not doc or "result" not in doc:
                return False, f"ping HTTP {status}"
        except Exception as e:
            return False, f"ping {e!r}"
        try:
            status, doc = self.mcp_rpc("tools/call", {"name": "state", "arguments": {}},
                                       timeout=max(self.timeout, 15))
            st = json.loads(doc["result"]["content"][0]["text"]) if doc and "result" in doc else {}
        except Exception as e:
            return False, f"state {e!r}"
        if model_expected and st.get("in_edit") is not True:
            return False, f"state={st}"
        return True, ""

    def suite_misuse(self):
        print("[misuse] malformed/incorrect usage against every command")
        # --- model-select context: model-dependent commands must refuse cleanly, not crash ---
        self.ensure_model_select()
        required = [
            ("categories", {"section": "Face"}),
            ("enter", {"section": "Face", "category": "Irises"}),
            ("presets", {"section": "Face", "category": "Irises"}),
            ("select_preset", {"section": "Face", "category": "Irises", "index": 0}),
            ("set_param", {"section": "Face", "category": "Irises", "index": "0", "value": "0"}),
            ("camera", {"action": "reset"}),
            ("screenshot", {}),
            ("save", {}),
            ("preset_preview_list", {"section": "Face", "category": "Irises", "indexes": [0]}),
            ("preset_preview_range", {"section": "Face", "category": "Irises"}),
        ]
        for tool, args in required:
            self._misuse_case(f"select.{tool}.no-model", tool, args, want_err=True)
        for name, tool, args in (
            ("open.missing", "open", {}),
            ("open.badtype", "open", {"path": ["x"]}),
            ("open.dir", "open", {"path": "/tmp"}),
            ("open.nofile", "open", {"path": "/no/such/model.vroid"}),
            ("create.missing", "create", {}),
            ("create.badgender", "create", {"gender": "cat"}),
            ("create.badtype", "create", {"gender": ["x"]}),
        ):
            self._misuse_case(f"select.{name}", tool, args, want_err=True)
        self.check("misuse.alive-after-select", self._alive()[0], "server must still answer")

        if not self.model:
            self.info("model-open matrix skipped (pass --model)")
            return
        self.tool_ok("open", {"path": self.model})
        eye = self.face_eye_category()
        color_path = f"Face/{eye}/Both Eyes"
        iris_size_path = f"Face/{eye}/Iris Size (X)"

        cases = [
            # categories: args missing / unknown / wrong case / wrong type
            ("categories.noarg", "categories", {}, True),
            ("categories.unknown", "categories", {"section": "Nope"}, True),
            ("categories.lowercase", "categories", {"section": "face"}, True),
            ("categories.badtype", "categories", {"section": 5}, True),
            # enter
            ("enter.nocat", "enter", {"section": "Face"}, True),
            ("enter.noargs", "enter", {}, True),
            ("enter.unknownsec", "enter", {"section": "Nope", "category": eye}, True),
            ("enter.unknowntab", "enter", {"section": "Face", "category": "Nope"}, True),
            ("enter.lowertab", "enter", {"section": "Face", "category": eye.lower()}, True),
            ("enter.badview", "enter", {"section": "Face", "category": eye, "view": "nope"}, True),
            ("enter.badtype", "enter", {"section": "Face", "category": 5}, True),
            # presets
            ("presets.noarg", "presets", {}, True),
            ("presets.unknowntab", "presets", {"section": "Face", "category": "Nope"}, True),
            # select_preset
            ("select.missing", "select_preset", {"section": "Face", "category": eye}, True),
            ("select.negative", "select_preset", {"section": "Face", "category": eye, "index": -1}, True),
            ("select.oob", "select_preset", {"section": "Face", "category": eye, "index": 9999}, True),
            ("select.nonint", "select_preset", {"section": "Face", "category": eye, "index": "abc"}, True),
            ("select.float", "select_preset", {"section": "Face", "category": eye, "index": 1.9}, True),
            # set_param
            ("set.missing", "set_param", {"section": "Face", "category": eye}, True),
            ("set.noargs", "set_param", {}, True),
            ("set.unknownparam", "set_param", {"section": "Face", "category": eye, "index": "Nope", "value": "1"}, True),
            ("set.badfloat", "set_param", {"section": "Face", "category": eye, "index": iris_size_path, "value": "abc"}, True),
            ("set.nan", "set_param", {"section": "Face", "category": eye, "index": iris_size_path, "value": "NaN"}, True),
            ("set.inf", "set_param", {"section": "Face", "category": eye, "index": iris_size_path, "value": "Infinity"}, True),
            ("set.badcolor", "set_param", {"section": "Face", "category": eye, "index": color_path, "value": "#ZZZ"}, True),
            ("set.color-oob", "set_param", {"section": "Face", "category": eye, "index": color_path, "value": "2,0,0"}, True),
            ("set.crosscat", "set_param", {"section": "Face", "category": eye, "index": "Face/Eyebrows/Eyebrow Thickness", "value": "0.5"}, True),
            ("set.oob-index", "set_param", {"section": "Face", "category": eye, "index": "9999", "value": "0.5"}, True),
            ("set.badtype", "set_param", {"section": "Face", "category": eye, "index": ["x"], "value": "0.5"}, True),
            # camera: every validated action with a missing/invalid value
            ("cam.noaction", "camera", {}, True),
            ("cam.unknown", "camera", {"action": "nope"}, True),
            ("cam.frame-badregion", "camera", {"action": "frame", "region": "nose"}, True),
            ("cam.frame-badangle", "camera", {"action": "frame", "region": "face", "angle": "up"}, True),
            ("cam.angles-onearg", "camera", {"action": "angles", "x": 10}, True),
            ("cam.angles-nan", "camera", {"action": "angles", "x": "NaN", "y": 0}, True),
            ("cam.zoom-noarg", "camera", {"action": "zoom"}, True),
            ("cam.zoom-huge", "camera", {"action": "zoom", "value": 1e30}, True),
            ("cam.angles-huge", "camera", {"action": "angles", "x": 1e30, "y": 0}, True),
            ("cam.view-onearg", "camera", {"action": "view", "x": 0.5}, True),
            ("cam.rotate-bad", "camera", {"action": "rotate", "value": 99}, True),
            # screenshot
            ("shot.badmode", "screenshot", {"mode": "nope"}, True),
            # save
            ("save.badpath", "save", {"path": "/tmp"}, True),
            ("save.missing-parent", "save", {"path": "/no/such/dir/m.vroid"}, True),
            # previews
            ("prev.list.missing", "preset_preview_list", {"section": "Face", "category": eye}, True),
            ("prev.list.empty", "preset_preview_list", {"section": "Face", "category": eye, "indexes": []}, True),
            ("prev.list.oob", "preset_preview_list", {"section": "Face", "category": eye, "indexes": [9999]}, True),
            ("prev.list.many", "preset_preview_list", {"section": "Face", "category": eye, "indexes": list(range(1, 20))}, True),
            ("prev.list.badmode", "preset_preview_list", {"section": "Face", "category": eye, "indexes": [1], "mode": "nope"}, True),
            ("prev.range.neg", "preset_preview_range", {"section": "Face", "category": eye, "start": -1}, True),
            ("prev.range.count0", "preset_preview_range", {"section": "Face", "category": eye, "start": 1, "count": 0}, True),
            ("prev.range.count13", "preset_preview_range", {"section": "Face", "category": eye, "start": 1, "count": 13}, True),
            ("prev.range.oob", "preset_preview_range", {"section": "Face", "category": eye, "start": 99999}, True),
            # batch: malformed top-level shape is a tool error; per-op failures surface element-wise.
            # Operations take NAMED arguments only; batch itself stays ok (isError=false) either way.
            ("batch.noops", "batch", {}, True),
            ("batch.ops-object", "batch", {"operations": {"method": "state"}}, True),
            ("batch.nested", "batch", {"operations": [{"method": "batch"}]}, False),
            ("batch.unknown", "batch", {"operations": [{"method": "nope"}]}, False),
            ("batch.positional", "batch", {"operations": [{"method": "enter", "arguments": ["Face", eye]}]}, False),
            ("batch.unknown-arg", "batch", {"operations": [{"method": "enter", "arguments": {"section": "Face", "category": eye, "bogus": 1}}]}, False),
            ("batch.camera-unknown-arg", "batch", {"operations": [{"method": "camera", "arguments": {"action": "reset", "bogus": 1}}]}, False),
            ("batch.screenshot-unknown-arg", "batch", {"operations": [{"method": "screenshot", "arguments": {"mode": "inline", "bogus": 1}}]}, False),
            ("batch.preview-unknown-arg", "batch", {"operations": [{"method": "preset_preview_range", "arguments": {"section": "Face", "category": eye, "bogus": 1}}]}, False),
            ("batch.missing-required", "batch", {"operations": [{"method": "enter", "arguments": {"section": "Face"}}]}, False),
            # read-only tools: extra/odd arguments must be tolerated, not error
            ("state.extra", "state", {"x": 1}, False),
            ("sections.extra", "sections", {"x": 1}, False),
            ("status.extra", "status", {"x": 1}, False),
            ("help.unknown-topic", "help", {"topic": "nope"}, False),
        ]
        alive_fail = []
        for name, tool, args, want in cases:
            self._misuse_case(name, tool, args, want)
            ok, detail = self._alive(model_expected=True)
            if not ok:
                alive_fail.append(f"{name}: {detail}")
        self.check("misuse.alive-after-each-case", not alive_fail, "; ".join(alive_fail[:3]))
        # batch reports per-op failures element-wise (the tool call itself is ok) with an actionable message
        for nm, ops, sub in (
                ("batch.nested", [{"method": "batch"}], "cannot nest batch"),
                ("batch.unknown", [{"method": "nope"}], "unknown method"),
                ("batch.positional", [{"method": "enter", "arguments": ["Face", eye]}], "positional args are not supported"),
                ("batch.unknown-arg", [{"method": "enter", "arguments": {"section": "Face", "category": eye, "bogus": 1}}], "unknown argument"),
                ("batch.camera-unknown-arg", [{"method": "camera", "arguments": {"action": "reset", "bogus": 1}}], "unknown argument"),
                ("batch.screenshot-unknown-arg", [{"method": "screenshot", "arguments": {"mode": "inline", "bogus": 1}}], "unknown argument"),
                ("batch.preview-unknown-arg", [{"method": "preset_preview_range", "arguments": {"section": "Face", "category": eye, "bogus": 1}}], "unknown argument"),
                ("batch.missing-required", [{"method": "enter", "arguments": {"section": "Face"}}], "missing required argument")):
            try:
                err, text = self.tool_text("batch", {"operations": ops})
                self.check(f"misuse.{nm}.element", (not err) and sub in (text or ""), (text or "")[:110])
            except Exception as e:
                self.check(f"misuse.{nm}.element", False, repr(e)[:100])
        # the new named-argument form works in a batch (category passed by name, not position)
        err, text = self.tool_text("batch", {"operations": [
            {"method": "enter", "arguments": {"section": "Face", "category": eye, "view": "keep"}}]})
        self.check("misuse.batch.named-ok", (not err) and '"ok":true' in (text or "").replace(" ", ""), (text or "")[:110])
        self.tcp_line("main_menu true")

    def suite_textures(self):
        print("[textures] layer inventory, roundtrip, undo/redo, skin prepare, batch params")
        if not self.model:
            self.info("skipped (pass --model)")
            return
        self.ensure_model_select()
        self.tool_ok("open", {"path": self.model})

        # group inventory is non-empty and carries the skin types
        groups = json.loads(self.tool_ok("texture_groups"))
        self.check("groups.non-empty", len(groups) > 10, f"{len(groups)} groups")
        types = {g["type"].split(".")[-1] for g in groups}
        self.check("groups.skin-present", "FaceSkin" in types and "BodySkin" in types)

        # pick the first clothing group with an active item
        clothing = None
        for g in groups:
            if g["type"].split(".")[-1] not in ("Tops", "Onepiece", "Bottoms", "InnerTop"):
                continue
            layers = json.loads(self.tool_ok("texture_layers", {"group": g["id"]}))
            if any(t.get("transferable") for t in layers):
                clothing = (g, layers)
                break
        if clothing is None:
            raise Fail("no clothing group with an active item in this model")
        cgroup, layers0 = clothing
        leaf = cgroup["type"].split(".")[-1]

        # preset clothing starts uneditable; begin_edit converts it (undoable editor flow)
        images0 = sum(len(t.get("images", [])) for t in layers0)
        self.check("clothing.preset-unprepared", images0 == 0, f"{leaf}: {images0} images before conversion")

        # operations against the unprepared group error cleanly instead of mutating state:
        # no editable image exists yet, so export/recolor/set_layer must fail, and the group
        # must remain exactly as asset-backed as before.
        tr0 = layers0[0]["transferable"]
        bogus = {"transferable": tr0, "image": "no-such-image", "node": "no-such-node"}
        err, text = self.tool_text("texture_export", dict(bogus, path=os.path.join(tempfile.gettempdir(), "vroid-unprepared-probe.png")))
        self.check("unprepared.export-errors", err, text[:160])
        err, text = self.tool_text("texture_recolor", dict(bogus, r=1, g=0, b=0))
        self.check("unprepared.recolor-errors", err, text[:160])
        err, text = self.tool_text("texture_set_layer", dict(bogus, key="visibility", value="false"))
        self.check("unprepared.setlayer-errors", err, text[:160])
        still = sum(len(t.get("images", [])) for t in json.loads(self.tool_ok("texture_layers", {"group": cgroup["id"]})))
        self.check("unprepared.state-intact", still == 0, f"{still} images after rejected operations")
        r = json.loads(self.tool_ok("texture_begin_edit", {"group": cgroup["id"]}, timeout=max(self.timeout, 90)))
        self.check("clothing.begin-edit-ok", r.get("ok") is True, r)
        layers = json.loads(self.tool_ok("texture_layers", {"group": cgroup["id"]}))
        entry = next((t for t in layers if t.get("images")), None)
        self.check("clothing.editable-after", entry is not None, f"{len(layers)} transferables")
        tr = entry["transferable"]
        img = entry["images"][0]["image"]
        node = entry["images"][0]["layers"][0]["node"]
        count0 = len(entry["images"][0]["layers"])

        tmp = tempfile.mkdtemp(prefix="vroidtex-")
        try:
            # export writes a valid PNG plus a self-describing sidecar, and refuses overwrite
            out = os.path.join(tmp, "layer.png")
            r = json.loads(self.tool_ok("texture_export", {
                "transferable": tr, "image": img, "node": node, "path": out, "meta": True}))
            self.check("export.dims", r.get("width") == 1024 and r.get("height") in (1024, 2048), r)
            self.check("export.sidecar", os.path.exists(out + ".json"), r.get("meta_path"))
            meta = json.loads(open(out + ".json", encoding="utf-8").read())
            self.check("export.sidecar-keys", meta.get("node") == node and meta.get("width") == r.get("width"))
            err, text = self.tool_text("texture_export", {"transferable": tr, "image": img, "node": node, "path": out})
            self.check("export.overwrite-refused", err and "overwrite" in text, text)
            err, text = self.tool_text("texture_export", {"transferable": tr, "image": img, "node": node, "path": out + ".bmp"})
            self.check("export.png-only", err and ".png" in text, text)
            r = json.loads(self.tool_ok("texture_export", {
                "transferable": tr, "image": img, "node": node, "path": out, "overwrite": True}))
            self.check("export.overwrite-ok", r.get("ok") is True, r)
            err, text = self.tool_text("texture_begin_edit", {"group": "nonexistent-group-id"})
            self.check("begin-edit.bad-group", err, text)

            # a re-export of the unmodified layer is bit-identical (data-level roundtrip stability)
            out2 = os.path.join(tmp, "layer2.png")
            self.tool_ok("texture_export", {"transferable": tr, "image": img, "node": node, "path": out2})
            same = open(out, "rb").read() == open(out2, "rb").read()
            self.check("export.bit-identical", same)

            # import a visibly modified copy; the preview must change
            w, h, rgba = decode_png_rgba_pixels(open(out, "rb").read())
            for y in range(h // 4, h // 4 + min(64, h // 8)):
                for x in range(w // 4, w // 4 + min(64, w // 8)):
                    i = (y * w + x) * 4
                    rgba[i] = 255 - rgba[i]
                    rgba[i + 3] = 255
            mod = os.path.join(tmp, "layer-mod.png")
            open(mod, "wb").write(encode_png_rgba(w, h, rgba))
            self.tool_ok("camera", {"action": "frame", "region": "upper"})
            png_orig = self.stable_png()
            before = hashlib.sha256(png_orig).hexdigest() if png_orig else None
            r = json.loads(self.tool_ok("texture_import", {
                "transferable": tr, "image": img, "node": node, "path": mod}, timeout=max(self.timeout, 90)))
            self.check("import.ok", r.get("ok") is True and r.get("width") == w, r)
            after = self.stable_sha()
            self.check("import.visual-change", before != after, f"{str(before)[:8]} vs {str(after)[:8]}")

            # wrong dimensions are rejected on replace; nothing applied
            small = os.path.join(tmp, "small.png")
            open(small, "wb").write(encode_png_rgba(16, 16, bytearray(16 * 16 * 4)))
            err, text = self.tool_text("texture_import", {"transferable": tr, "image": img, "node": node, "path": small})
            self.check("import.dim-mismatch", err and "differs from layer" in text, text)

            # a bad node error is actionable
            err, text = self.tool_text("texture_import", {"transferable": tr, "image": img, "node": "deadbeef", "path": mod})
            self.check("import.bad-node-actionable", err and "texture_layers" in text, text)

            # import as a new layer increments the layer count
            r = json.loads(self.tool_ok("texture_import", {
                "transferable": tr, "image": img, "as_new_layer": True, "path": mod}, timeout=max(self.timeout, 90)))
            self.check("import-newlayer.ok", r.get("ok") is True and r.get("as_new_layer") is True, r)
            layers = json.loads(self.tool_ok("texture_layers", {"group": cgroup["id"]}))
            entry = next(t for t in layers if t.get("images"))
            self.check("import-newlayer.count", len(entry["images"][0]["layers"]) == count0 + 1,
                       f"{len(entry['images'][0]['layers'])} vs {count0 + 1}")

            # undo reverses the newest change first; redo re-applies it
            self.tool_ok("undo")
            layers = json.loads(self.tool_ok("texture_layers", {"group": cgroup["id"]}))
            entry = next(t for t in layers if t.get("images"))
            self.check("undo.newlayer-removed", len(entry["images"][0]["layers"]) == count0)
            self.tool_ok("undo")
            png_undone = self.stable_png()
            diff = png_difference(png_undone, png_orig, threshold=8)
            self.check("undo.visual-restore", not diff["size_changed"] and diff["fraction"] < 0.0001,
                       f"undone vs original differ in {diff['fraction']:.5f} of pixels")
            self.tool_ok("redo")
            self.tool_ok("redo")
            layers = json.loads(self.tool_ok("texture_layers", {"group": cgroup["id"]}))
            entry = next(t for t in layers if t.get("images"))
            self.check("redo.newlayer-back", len(entry["images"][0]["layers"]) == count0 + 1)
            st = self.tcp_state()
            self.check("state.undo-flags", st.get("can_undo") is True, {k: st.get(k) for k in ("can_undo", "can_redo")})

            # recolor reports real pixel counts; set_layer visibility changes the preview
            top_node = entry["images"][0]["layers"][-1]["node"]
            r = json.loads(self.tool_ok("texture_recolor", {
                "transferable": tr, "image": img, "node": top_node, "r": 0.5, "g": 0.5, "b": 0.5}, timeout=max(self.timeout, 90)))
            self.check("recolor.pixels", r.get("ok") is True and r.get("opaque_pixels", 0) > 1000, r)
            pre = self.stable_sha()
            self.tool_ok("texture_set_layer", {"transferable": tr, "image": img, "node": top_node, "key": "visibility", "value": "false"})
            post = self.stable_sha()
            self.check("set-layer.visual-toggle", pre != post)
            self.tool_ok("texture_set_layer", {"transferable": tr, "image": img, "node": top_node, "key": "visibility", "value": "true"})
            r = json.loads(self.tool_ok("texture_set_layer", {
                "transferable": tr, "image": img, "node": top_node, "key": "name", "value": "harness layer"}))
            self.check("set-layer.name", r.get("ok") is True, r)
            layers = json.loads(self.tool_ok("texture_layers", {"group": cgroup["id"]}))
            entry = next(t for t in layers if t.get("images"))
            top = entry["images"][0]["layers"][-1]
            self.check("set-layer.name-readback", top.get("name") == "harness layer", top.get("name"))
            r = json.loads(self.tool_ok("texture_set_layer", {
                "transferable": tr, "image": img, "node": top_node, "key": "opacity", "value": "0.5"}))
            self.check("set-layer.opacity", r.get("ok") is True, r)
            layers = json.loads(self.tool_ok("texture_layers", {"group": cgroup["id"]}))
            entry = next(t for t in layers if t.get("images"))
            op = entry["images"][0]["layers"][-1].get("opacity")
            self.check("set-layer.opacity-readback", op is not None and abs(float(op) - 0.5) < 0.01, op)
            r = json.loads(self.tool_ok("texture_set_layer", {
                "transferable": tr, "image": img, "node": top_node, "key": "opacity", "value": "0.5"}))
            self.check("set-layer.nochange-reported", r.get("changed") is False, r)
            self.tool_ok("texture_set_layer", {"transferable": tr, "image": img, "node": top_node, "key": "opacity", "value": "1"})
            # leave the history position clean for the skin half of the suite
            for _ in range(8):
                r = json.loads(self.tool_ok("undo"))
                if not r.get("ok"):
                    break
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        # skin: unprepared inventory is empty, prepare adds exactly the 'Original skin' layer,
        # and undoing the prepare returns the skin to its asset-backed state
        face = next(g for g in groups if g["type"].endswith(".FaceSkin"))
        layers = json.loads(self.tool_ok("texture_layers", {"group": face["id"]}))
        before_imgs = sum(len(t.get("images", [])) for t in layers)
        r = json.loads(self.tool_ok("texture_begin_edit", {"group": face["id"]}, timeout=max(self.timeout, 90)))
        self.check("skin.prepare-ok", r.get("ok") is True and r.get("target") == "face", r)
        self.check("skin.prepare-report", r.get("already_prepared") is (before_imgs > 0), r)
        layers = json.loads(self.tool_ok("texture_layers", {"group": face["id"]}))
        imgs = [im for t in layers for im in t.get("images", [])]
        self.check("skin.one-image", len(imgs) == 1, f"{len(imgs)} images")
        if imgs:
            names = [l.get("name") for l in imgs[0].get("layers", [])]
            self.check("skin.original-layer", "Original skin" in names, names)
        self.tool_ok("undo")
        layers = json.loads(self.tool_ok("texture_layers", {"group": face["id"]}))
        after_imgs = sum(len(t.get("images", [])) for t in layers)
        self.check("skin.undo-unprepares", after_imgs == before_imgs, f"{after_imgs} vs {before_imgs}")
        self.tool_ok("redo")

        # body skin takes the same prepare path
        body = next(g for g in groups if g["type"].endswith(".BodySkin"))
        r = json.loads(self.tool_ok("texture_begin_edit", {"group": body["id"]}, timeout=max(self.timeout, 90)))
        self.check("skin.body-prepare", r.get("ok") is True and r.get("target") == "body", r)
        layers = json.loads(self.tool_ok("texture_layers", {"group": body["id"]}))
        imgs = [im for t in layers for im in t.get("images", [])]
        self.check("skin.body-one-image", len(imgs) == 1, f"{len(imgs)} images")
        # a repeated prepare is a true no-op: reports already_prepared and adds no history entry,
        # so exactly one undo returns the skin to its asset-backed state
        r = json.loads(self.tool_ok("texture_begin_edit", {"group": body["id"]}, timeout=max(self.timeout, 90)))
        self.check("skin.body-reprepare", r.get("already_prepared") is True, r)
        self.tool_ok("undo")
        layers = json.loads(self.tool_ok("texture_layers", {"group": body["id"]}))
        after_imgs = sum(len(t.get("images", [])) for t in layers)
        self.check("skin.body-undo-unprepares", after_imgs == 0, f"{after_imgs} images")

        # body_height reads the editor's own view model
        r = json.loads(self.tool_ok("body_height"))
        self.check("height.value", 100 < float(r.get("value", 0)) < 250, r)
        self.check("height.label", str(r.get("label", "")).endswith("cm"), r.get("label"))

        # set_params: validate-first batching. A bad selector anywhere rejects the whole batch;
        # duplicates are rejected; a valid batch applies and reads back.
        self.tool_ok("enter", {"section": "Face", "category": "Face Sets", "view": "keep"})
        err, text = self.tool_text("set_params", {"section": "Face", "category": "Face Sets", "changes": json.dumps([
            {"selector": "Eye Size X", "value": 0.4},
            {"selector": "No Such Parameter XYZ", "value": 0.1}])})
        self.check("batch.validate-first", err and "no parameter setters called" in text, text)
        err, text = self.tool_text("set_params", {"section": "Face", "category": "Face Sets", "changes": json.dumps([
            {"selector": "Eye Size X", "value": 0.4},
            {"selector": "Face/Face Sets/Eye Size X", "value": 0.5}])})
        self.check("batch.duplicate-rejected", err and "duplicate" in text, text)
        r = json.loads(self.tool_ok("set_params", {"section": "Face", "category": "Face Sets", "changes": json.dumps([
            {"selector": "Eye Size X", "value": 0.35},
            {"selector": "Eye Size Y", "value": -0.25}])}, timeout=max(self.timeout, 90)))
        self.check("batch.applies", r.get("count") == 2 and "native_rebuilds_suppressed" in r, r)
        rb = json.loads(self.tool_ok("enter", {"section": "Face", "category": "Face Sets", "view": "keep"}))
        vals = {p["label"]: p["value"] for p in rb["parameters"]}
        ok = abs(float(vals.get("Eye Size X", 99)) - 0.35) < 1e-3 and abs(float(vals.get("Eye Size Y", 99)) + 0.25) < 1e-3
        self.check("batch.readback", ok, {k: vals.get(k) for k in ("Eye Size X", "Eye Size Y")})

    SUITES = {
        "protocol": "suite_protocol",
        "security": "suite_security",
        "tcp": "suite_tcp",
        "queue": "suite_queue",
        "guards": "suite_guards",
        "fileops": "suite_fileops",
        "render": "suite_render",
        "textures": "suite_textures",
        "stress": "suite_stress",
        "misuse": "suite_misuse",
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tcp", default=DEFAULT_TCP)
    ap.add_argument("--mcp", default=DEFAULT_MCP)
    ap.add_argument("--model", default=None, help=".vroid path for model-dependent suites (required; '' to skip them)")
    ap.add_argument("--suite", action="append", choices=list(Harness.SUITES), help="run only these suites (repeatable)")
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--token", default=os.environ.get("VROID_MCP_TOKEN"), help="bearer token (or VROID_MCP_TOKEN)")
    ap.add_argument("--list", action="store_true", help="list suites and exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    if args.list:
        for s in Harness.SUITES:
            print(s)
        return 0

    if args.model is None:
        print("--model is required (a .vroid path; pass '' to skip model-dependent suites)", file=sys.stderr)
        return 2
    token = args.token or load_machine_token()
    if not token:
        print("--token or VROID_MCP_TOKEN is required when the hardened server uses its default authentication", file=sys.stderr)
        return 2

    h = Harness(args.tcp, args.mcp, args.model, args.timeout, args.verbose, bearer=token)

    # fail fast if the endpoints are not up
    try:
        h.tcp_line("ping", timeout=5)
    except Exception as e:
        print(f"TCP {args.tcp} not reachable: {e}", file=sys.stderr)
        return 2
    try:
        st, doc = h.mcp_rpc("ping", {})
        if st != 200:
            raise Fail(f"HTTP {st}")
    except Exception as e:
        print(f"MCP {args.mcp} not reachable: {e}", file=sys.stderr)
        return 2

    suites = args.suite or list(Harness.SUITES)
    for s in suites:
        try:
            getattr(h, Harness.SUITES[s])()
        except Fail as e:
            h.failed += 1
            print(f"  FAIL {s}: {e}")
        except Exception as e:
            h.failed += 1
            print(f"  ERROR {s}: {type(e).__name__}: {e}")

    print(f"\n{h.passed} passed, {h.failed} failed")
    return 1 if h.failed else 0


if __name__ == "__main__":
    sys.exit(main())
