#Requires -Version 5.1
<#
.SYNOPSIS
    One-command local verification for vroid-studio-mcp.

.DESCRIPTION
    Runs the complete local validation gate in order:

      1. hygiene scan (secrets, Cyrillic, machine paths, JSON, large files)
      2. plugin build (needs a prepared game directory with BepInEx interop assemblies)
      3. VLM labeler build
      4. when the app is reachable on the loopback TCP endpoint: in-plugin smoke tests
         (argparsetest, colortest, selftest) and the FULL external harness against the live
         editor. The harness mutates the open model in memory - use a scratch model, nothing
         is saved unless a test explicitly saves.

    The bearer token is read from the machine-local plugin configuration and never printed.

.PARAMETER GameDir
    Prepared VRoid Studio/BepInEx directory. Defaults to GAME_DIR env var, then run/game,
    then the standard Steam installation path when present.

.PARAMETER Model
    Scratch .vroid model for the harness. Defaults to run/test-model.vroid when present.

.PARAMETER SkipHarness
    Only run steps 1-3 (no live-editor tests).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools/verify_local.ps1
#>
param(
    [string]$GameDir = '',
    [string]$Model = '',
    [switch]$SkipHarness
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$repo = Resolve-Path (Join-Path $PSScriptRoot '..')
Push-Location $repo
$script:failed = $false
function Step($name, [scriptblock]$body) {
    Write-Host "`n== $name" -ForegroundColor Cyan
    try {
        & $body
        if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne $null) { throw "exit code $LASTEXITCODE" }
        Write-Host "-- ok: $name" -ForegroundColor Green
    } catch {
        Write-Host "-- FAILED: $name - $_" -ForegroundColor Red
        $script:failed = $true
    }
}

try {
    Step 'hygiene gate' {
        python tools/check_hygiene.py --verbose
        if ($LASTEXITCODE -ne 0) { throw 'hygiene findings' }
        python tools/check_hygiene_selftest.py
        if ($LASTEXITCODE -ne 0) { throw 'hygiene self-test failed' }
    }

    if (-not $GameDir) { $GameDir = $env:GAME_DIR }
    if (-not $GameDir -and (Test-Path 'run/game/BepInEx/interop')) { $GameDir = 'run/game' }
    if (-not $GameDir -and (Test-Path 'E:\Steam\steamapps\common\VRoid Studio\BepInEx\interop')) {
        $GameDir = 'E:\Steam\steamapps\common\VRoid Studio'
    }
    Step 'plugin build' {
        if (-not $GameDir) { throw 'no prepared game directory; pass -GameDir or run tools/local_setup.py' }
        dotnet build plugin/VroidStudioMcp/VroidStudioMcp.csproj -c Release -p:GameDir="$GameDir" --nologo -v q
        if ($LASTEXITCODE -ne 0) { throw 'build failed' }
    }

    Step 'vlm-labeler build' {
        dotnet build tools/vlm-labeler/VroidVlmLabeler.csproj -c Release --nologo -v q
        if ($LASTEXITCODE -ne 0) { throw 'build failed' }
    }

    if (-not $SkipHarness) {
        $tcpUp = $false
        try {
            $client = New-Object System.Net.Sockets.TcpClient
            $conn = $client.BeginConnect('127.0.0.1', 17890, $null, $null)
            $tcpUp = $conn.AsyncWaitHandle.WaitOne(1500) -and $client.Connected
            $client.Close()
        } catch { $tcpUp = $false }

        if (-not $tcpUp) {
            Write-Host "`n== live tests skipped: no app on 127.0.0.1:17890" -ForegroundColor Yellow
        } else {
            if (-not $Model -and (Test-Path 'run/test-model.vroid')) {
                $Model = (Resolve-Path 'run/test-model.vroid').Path
            }
            Step 'in-plugin smoke tests' {
                foreach ($t in 'argparsetest', 'colortest', 'selftest') {
                    $out = python tools/tcp_cmd.py "test $t" 2>&1
                    if ($LASTEXITCODE -ne 0) { throw "$t failed: $out" }
                }
            }
            Step 'external harness (all suites)' {
                if (-not $Model) { throw 'no scratch model; pass -Model <path.vroid>' }
                python tools/api-tests/api_tests.py --model $Model --timeout 60
                if ($LASTEXITCODE -ne 0) { throw 'harness failures' }
            }
        }
    }

    Write-Host ''
    if ($script:failed) {
        Write-Host 'VERIFY FAILED' -ForegroundColor Red
        exit 1
    }
    Write-Host 'VERIFY PASSED' -ForegroundColor Green
} finally {
    Pop-Location
}
