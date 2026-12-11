# Build the Self-Improve sandbox image (fork). Run from the repo root:
#   powershell -ExecutionPolicy Bypass -File .\scripts\selfimprove_build_sandbox.ps1
# Then set ODYSSEUS_SELFIMPROVE_SANDBOX=docker in .env and restart Odysseus.
#
# Exit codes are checked by hand: in Windows PowerShell 5.1, "Stop" plus a
# redirected native stderr turns docker's progress output into errors.
param(
    [string]$Image = ""
)
if (-not $Image) {
    $Image = if ($env:ODYSSEUS_SELFIMPROVE_SANDBOX_IMAGE) { $env:ODYSSEUS_SELFIMPROVE_SANDBOX_IMAGE } else { "odysseus-selfimprove-sandbox:latest" }
}

function Fail([string]$Message) {
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

$root = Split-Path -Parent $PSScriptRoot
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail "docker was not found. Install Docker Desktop (WSL2 backend) and start it first."
}
docker info 1>$null 2>$null
if ($LASTEXITCODE -ne 0) { Fail "Docker is installed but not running. Start Docker Desktop and try again." }

Write-Host "Building $Image from docker/selfimprove-sandbox/Dockerfile ..."
docker build -t $Image -f (Join-Path $root "docker/selfimprove-sandbox/Dockerfile") $root
if ($LASTEXITCODE -ne 0) { Fail "docker build failed (see the output above)." }

Write-Host "Checking the sandbox: no network, read-only, non-root ..."
$check = "import socket, os, pytest, mcp`nprint('uid', os.getuid())`ntry:`n    socket.create_connection(('1.1.1.1', 80), timeout=3)`n    raise SystemExit('network is reachable: the sandbox is not isolated')`nexcept OSError:`n    print('network blocked')"
docker run --rm --network none --read-only --user 65534:65534 --entrypoint python $Image -c $check
if ($LASTEXITCODE -ne 0) { Fail "The sandbox check failed." }

Write-Host ""
Write-Host "Done. Add this line to .env and restart Odysseus:"
Write-Host "  ODYSSEUS_SELFIMPROVE_SANDBOX=docker"
