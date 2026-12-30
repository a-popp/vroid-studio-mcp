#!/usr/bin/env python3
"""Explicit local setup helper for vroid-studio-mcp on Windows.

Nothing here runs as part of the normal build. Every mutation is controlled by an explicit flag.
The helper never prints bearer tokens or token-bearing client configuration.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile
from secrets import token_hex

EXPECTED_BEPINEX_SHA256 = "f4cc496bd098a0df4164b81e3737297707f13a47c2478dba2f60eefab784817a"
SERVER_NAME = "vroid-studio-mcp"
MCP_URL = "http://127.0.0.1:17891/mcp/"
CONFIG_NAME = "com.kokokoshka.vroidstudiomcp.servers.json"


def fail(message):
    print(f"local_setup: error: {message}", file=sys.stderr)
    return 2


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path, default):
    try:
        if path.exists():
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else default
    except Exception:
        pass
    return default.copy()


def plugin_config_path(game_dir):
    return game_dir / "BepInEx" / "config" / CONFIG_NAME


def ensure_local_credential(game_dir, rotate=False):
    path = plugin_config_path(game_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    config = load_json(path, {})
    existing = config.get("auth_token")
    created = False
    if rotate or not isinstance(existing, str) or not existing.strip():
        config["auth_token"] = token_hex(32)
        created = True
    config["require_auth"] = True
    config.setdefault("allowed_origins", [])
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return config, created, rotate


def write_devin_config(project_root, config):
    root = Path(project_root).expanduser().resolve()
    devin_dir = root / ".devin"
    devin_dir.mkdir(parents=True, exist_ok=True)
    path = devin_dir / "mcp_config.local.json"
    existing = load_json(path, {"mcpServers": {}})
    servers = existing.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f"{path}: mcpServers is not an object")
    servers[SERVER_NAME] = {
        "url": MCP_URL,
        "transport": "http",
        "headers": {"Authorization": "Bearer " + config["auth_token"]},
    }
    path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    return path


def install_bepinex(archive, game_dir, expected_hash, force=False):
    if not archive.is_file():
        raise FileNotFoundError(f"BepInEx archive not found: {archive}")
    actual = sha256(archive)
    if actual.lower() != expected_hash.lower():
        raise ValueError(f"BepInEx archive SHA256 mismatch: expected {expected_hash}, got {actual}")
    if (game_dir / "BepInEx").exists() and not force:
        print("BepInEx already present; skipping extraction (use --force-bepinex to replace files)")
        return 0
    if not game_dir.is_dir() or not (game_dir / "VRoidStudio.exe").is_file():
        raise FileNotFoundError(f"VRoidStudio.exe not found in {game_dir}")
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(game_dir)
        count = len(zf.infolist())
    print(f"BepInEx extracted ({count} archive entries)")
    return count


def build_plugin(repo, game_dir):
    project = repo / "plugin" / "VroidStudioMcp" / "VroidStudioMcp.csproj"
    cmd = ["dotnet", "build", str(project), "-c", "Release", f"-p:GameDir={game_dir}"]
    subprocess.run(cmd, cwd=repo, check=True)


def deploy_plugin(repo, game_dir):
    dll = repo / "plugin" / "VroidStudioMcp" / "bin" / "Release" / "VroidStudioMcp.dll"
    if not dll.is_file():
        raise FileNotFoundError(f"plugin build output not found: {dll}")
    plugins = game_dir / "BepInEx" / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    shutil.copy2(dll, plugins / "VroidStudioMcp.dll")
    for name in ("i18n", "labels"):
        target = game_dir / name
        target.mkdir(parents=True, exist_ok=True)
        for item in (repo / "data" / name).glob("*.json"):
            shutil.copy2(item, target / item.name)
    print("plugin DLL and data overlays deployed")


def start_app(game_dir):
    exe = game_dir / "VRoidStudio.exe"
    if not exe.is_file():
        raise FileNotFoundError(f"VRoidStudio.exe not found: {exe}")
    subprocess.Popen([str(exe)], cwd=game_dir)
    print("VRoid Studio launch requested")


def main():
    default_game = os.environ.get("VROID_STUDIO_DIR") or r"C:\Program Files (x86)\Steam\steamapps\common\VRoid Studio"
    default_archive = os.environ.get("BEPINEX_788_ZIP") or str(Path(os.environ.get("TEMP", ".")) / "bepinex-788.zip")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--game-dir", default=default_game, help="VRoid Studio directory (or VROID_STUDIO_DIR)")
    ap.add_argument("--bepinex-archive", default=default_archive, help="BepInEx 6.0.0-be.788 archive path")
    ap.add_argument("--bepinex-sha256", default=EXPECTED_BEPINEX_SHA256)
    ap.add_argument("--install-bepinex", action="store_true", help="verify and extract the BepInEx archive")
    ap.add_argument("--force-bepinex", action="store_true", help="allow extraction over an existing BepInEx directory")
    ap.add_argument("--build", action="store_true", help="build the plugin against --game-dir")
    ap.add_argument("--deploy", action="store_true", help="copy the plugin DLL and data overlays into --game-dir")
    ap.add_argument("--ensure-auth", action="store_true", help="create the machine-local bearer credential if absent")
    ap.add_argument("--rotate-auth", action="store_true", help="replace the machine-local bearer credential")
    ap.add_argument("--write-devin-config", action="append", default=[], metavar="PROJECT_ROOT",
                    help="write an ignored .devin/mcp_config.local.json in this project; repeatable")
    ap.add_argument("--start", action="store_true", help="launch VRoid Studio manually")
    args = ap.parse_args()

    repo = Path(__file__).resolve().parents[1]
    game_dir = Path(args.game_dir).expanduser().resolve()
    archive = Path(args.bepinex_archive).expanduser().resolve()
    actions = (args.install_bepinex, args.build, args.deploy, args.ensure_auth,
               args.rotate_auth, bool(args.write_devin_config), args.start)
    if not any(actions):
        ap.print_help()
        return 0

    try:
        if args.install_bepinex:
            install_bepinex(archive, game_dir, args.bepinex_sha256, force=args.force_bepinex)
        if args.build:
            build_plugin(repo, game_dir)
        if args.deploy:
            deploy_plugin(repo, game_dir)
        config = None
        if args.ensure_auth or args.rotate_auth or args.write_devin_config:
            config, created, rotated = ensure_local_credential(game_dir, rotate=args.rotate_auth)
            if rotated:
                print("machine-local bearer credential rotated")
            elif created:
                print("machine-local bearer credential generated")
            else:
                print("machine-local bearer credential already present")
        for project in args.write_devin_config:
            path = write_devin_config(project, config)
            print(f"Devin local MCP config written: {path}")
        if args.start:
            start_app(game_dir)
    except (OSError, ValueError, subprocess.CalledProcessError, zipfile.BadZipFile) as e:
        return fail(str(e))
    return 0


if __name__ == "__main__":
    sys.exit(main())
