#!/usr/bin/env bash
# Assemble a vroid-studio-mcp release archive.
#
#   tools/package-release.sh [version]
#
# With no argument the version is read from [BepInPlugin] in plugin/VroidStudioMcp/Plugin.cs.
# Output: dist/vroid-studio-mcp-<version>.zip
#
# The archive ships only the plugin and our own data/docs; the app and BepInEx are prerequisites
# and are never bundled. See README.md ("Installation" / "Release contents").
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"

version="${1:-}"
if [[ -z "$version" ]]; then
    version="$(sed -n 's/.*Version = "\([0-9][0-9.]*\)";.*/\1/p' plugin/VroidStudioMcp/Runtime/BuildInfo.cs | head -n 1)"
fi
if [[ -z "$version" ]]; then
    echo "could not determine version (pass it as an argument)" >&2
    exit 1
fi

config="${GAME_DIR:-run/game}"
case "$config" in
    /*|[A-Za-z]:\\*|[A-Za-z]:/*) game_dir="$config" ;;
    *) game_dir="$repo/$config" ;;
esac
echo "building VroidStudioMcp $version (GameDir=$game_dir)"
dotnet build plugin/VroidStudioMcp/VroidStudioMcp.csproj -c Release -p:GameDir="$game_dir"

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT

mkdir -p "$stage/BepInEx/plugins" "$stage/BepInEx/config" "$stage/i18n" "$stage/labels"
cp plugin/VroidStudioMcp/bin/Release/VroidStudioMcp.dll "$stage/BepInEx/plugins/"
cp config/BepInEx.cfg "$stage/BepInEx/config/"
cp data/i18n/*.json "$stage/i18n/"
cp data/labels/*.json "$stage/labels/"
cp README.md SECURITY.md LICENSE "$stage/"

mkdir -p dist
out="$repo/dist/vroid-studio-mcp-$version.zip"
rm -f "$out"
STAGE_DIR="$stage" OUT_ZIP="$out" python - <<'PYZIP'
import os
from pathlib import Path
import zipfile
stage = Path(os.environ["STAGE_DIR"])
out = Path(os.environ["OUT_ZIP"])
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
    for path in sorted(stage.rglob("*")):
        if path.is_file():
            zf.write(path, path.relative_to(stage).as_posix())
PYZIP
echo "wrote ${out#"$repo/"}"
