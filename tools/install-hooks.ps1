<#
.SYNOPSIS
  Installs the repository git hooks from tools/hooks/ into .git/hooks/.
.DESCRIPTION
  Copies pre-commit and pre-push hook scripts so that the hygiene gate and
  build sanity check run automatically. Hooks are plain POSIX shell scripts
  executed by git's bundled sh on Windows. Re-running is idempotent.
#>
param(
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$hooksSource = Join-Path $repoRoot 'tools\hooks'
$hooksTarget = Join-Path $repoRoot '.git\hooks'

if (-not (Test-Path $hooksTarget)) {
    Write-Error "Not a git repository: $repoRoot (.git\hooks missing)"
    exit 1
}

$hooks = @('pre-commit', 'pre-push')

foreach ($hook in $hooks) {
    $src = Join-Path $hooksSource $hook
    $dst = Join-Path $hooksTarget $hook
    if ($Uninstall) {
        if (Test-Path $dst) {
            Remove-Item $dst -Force
            Write-Host "removed $hook"
        } else {
            Write-Host "$hook not installed"
        }
        continue
    }
    if (Test-Path $dst) {
        $existing = Get-Content -Raw $dst
        $incoming = Get-Content -Raw $src
        if ($existing -ne $incoming) {
            Copy-Item $src $dst -Force
            Write-Host "updated $hook"
        } else {
            Write-Host "$hook already up to date"
        }
    } else {
        Copy-Item $src $dst
        Write-Host "installed $hook"
    }
}

if (-not $Uninstall) {
    Write-Host ""
    Write-Host "Hooks active. Test with: git hook run pre-commit"
    Write-Host "Bypass in an emergency with: git commit --no-verify / git push --no-verify"
}
