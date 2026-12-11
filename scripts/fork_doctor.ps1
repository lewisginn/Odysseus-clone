#Requires -Version 5.1
<#
  Odysseus fork - setup doctor (read-only).

  Checks what the fork needs on this machine and says how to fix each problem.
  It changes nothing: no installs, no settings, no files.

  Usage (from the repo folder):
    powershell -ExecutionPolicy Bypass -File .\scripts\fork_doctor.ps1
    powershell -ExecutionPolicy Bypass -File .\scripts\fork_doctor.ps1 -OllamaUrl http://127.0.0.1:11434
    powershell -ExecutionPolicy Bypass -File .\scripts\fork_doctor.ps1 -Json

  Exit code 1 if any check FAILs (the app will not work as set up), else 0.
  WARN means it works but something is off: read the fix line.
#>
param(
    [string]$RepoRoot = "",
    [string]$OllamaUrl = "",
    [int]$TimeoutSec = 4,
    [switch]$Json
)

$ErrorActionPreference = "Continue"
if (-not $RepoRoot) { $RepoRoot = Split-Path -Parent $PSScriptRoot }
$RepoRoot = (Resolve-Path $RepoRoot).Path
$OnWindows = $env:OS -eq "Windows_NT"

$results = New-Object System.Collections.Generic.List[object]
function Add-Result([string]$Status, [string]$Name, [string]$Detail, [string]$Fix = "") {
    $results.Add([pscustomobject]@{ status = $Status; name = $Name; detail = $Detail; fix = $Fix })
}

# --- settings: process env wins over .env, as python-dotenv does -------------
$dotenv = @{}
$envFile = Join-Path $RepoRoot ".env"
if (Test-Path $envFile) {
    foreach ($line in [System.IO.File]::ReadAllLines($envFile)) {
        $t = $line.Trim().TrimStart([char]0xFEFF)
        if (-not $t -or $t.StartsWith("#") -or -not $t.Contains("=")) { continue }
        if ($t.StartsWith("export ")) { $t = $t.Substring(7).Trim() }
        $i = $t.IndexOf("=")
        $k = $t.Substring(0, $i).Trim()
        $v = $t.Substring($i + 1).Trim()
        if ($v.Length -ge 2 -and (($v.StartsWith('"') -and $v.EndsWith('"')) -or ($v.StartsWith("'") -and $v.EndsWith("'")))) {
            $v = $v.Substring(1, $v.Length - 2)
        } elseif ($v.Contains(" #")) {
            $v = $v.Substring(0, $v.IndexOf(" #")).Trim()
        }
        $dotenv[$k] = $v
    }
}
function Get-Setting([string]$Name, [string]$Default = "") {
    $p = [Environment]::GetEnvironmentVariable($Name)
    if ($p) { return $p }
    if ($dotenv.ContainsKey($Name) -and $dotenv[$Name] -ne "") { return $dotenv[$Name] }
    return $Default
}
function Get-UserEnv([string]$Name) {
    # Ollama reads its own variables; on Windows they are usually set per user with setx.
    $v = [Environment]::GetEnvironmentVariable($Name)
    if (-not $v -and $OnWindows) { $v = [Environment]::GetEnvironmentVariable($Name, "User") }
    if (-not $v -and $OnWindows) { $v = [Environment]::GetEnvironmentVariable($Name, "Machine") }
    return $v
}
function Get-Json([string]$Url) {
    try { return Invoke-RestMethod -Uri $Url -TimeoutSec $TimeoutSec -ErrorAction Stop }
    catch { return $null }
}
function As-Int([string]$s) {
    $n = 0
    if ([int]::TryParse(($s -as [string]), [ref]$n)) { return $n }
    return -1
}

# --- git ----------------------------------------------------------------------
$git = Get-Command git -ErrorAction SilentlyContinue
if (-not $git) {
    Add-Result "FAIL" "git" "git is not installed" "Install Git for Windows: winget install Git.Git"
} else {
    $inside = (& git -C $RepoRoot rev-parse --is-inside-work-tree 2>$null)
    if ($inside -ne "true") {
        Add-Result "FAIL" "git checkout" "$RepoRoot is not a git checkout; the queue needs one" "Clone the repo with git instead of downloading a zip"
    } else {
        $branch = (& git -C $RepoRoot symbolic-ref --quiet --short HEAD 2>$null)
        if (-not $branch) { $branch = "(detached)" }
        Add-Result "OK" "git checkout" "on branch $branch"
        $target = Get-Setting "ODYSSEUS_SELFIMPROVE_TARGET_BRANCH" "selfimprove/integration"
        if ($branch -eq $target) {
            Add-Result "FAIL" "integration branch" "$target is checked out; the queue only merges into a branch nobody has checked out" "git switch <your branch> (or set ODYSSEUS_SELFIMPROVE_TARGET_BRANCH)"
        }
        $longpaths = (& git -C $RepoRoot config --get core.longpaths 2>$null)
        if ($OnWindows -and $longpaths -ne "true") {
            Add-Result "WARN" "git long paths" "core.longpaths is not on; queue worktrees nest deeply" "git config core.longpaths true"
        } elseif ($OnWindows) {
            Add-Result "OK" "git long paths" "core.longpaths=true"
        }
    }
}

# --- python venv ----------------------------------------------------------------
if ($OnWindows) { $venvPy = Join-Path $RepoRoot "venv\Scripts\python.exe" } else { $venvPy = Join-Path $RepoRoot "venv/bin/python" }
if (-not (Test-Path $venvPy)) {
    Add-Result "WARN" "python venv" "no venv yet" "Run .\launch-windows.ps1 once; it creates the venv and installs requirements"
} else {
    $ver = (& $venvPy -c "import sys; print('%d.%d.%d' % sys.version_info[:3])" 2>$null)
    $parts = ("$ver").Split(".")
    if ($parts.Count -ge 2 -and ((As-Int $parts[0]) -gt 3 -or ((As-Int $parts[0]) -eq 3 -and (As-Int $parts[1]) -ge 11))) {
        Add-Result "OK" "python venv" "Python $ver"
    } else {
        Add-Result "FAIL" "python venv" "venv Python is '$ver'; Odysseus needs 3.11+" "Delete the venv folder, install Python 3.11+, run .\launch-windows.ps1"
    }
}

# --- .env and security ------------------------------------------------------------
if (-not (Test-Path $envFile)) {
    Add-Result "WARN" ".env" "no .env file; every setting below is at its default" "Copy-Item .env.example .env, then edit it (launch-windows.ps1 also creates one on first run)"
} else {
    Add-Result "OK" ".env" "found"
}
if ((Get-Setting "AUTH_ENABLED" "true").ToLower() -eq "false") {
    Add-Result "WARN" "auth" "AUTH_ENABLED=false: anyone who can reach the port controls the app, including the self-improve queue" "Set AUTH_ENABLED=true in .env unless the app only ever listens on 127.0.0.1"
} else {
    Add-Result "OK" "auth" "AUTH_ENABLED is on"
}
if ((Get-Setting "LOCALHOST_BYPASS" "false").ToLower() -eq "true") {
    Add-Result "WARN" "localhost bypass" "LOCALHOST_BYPASS=true skips login for local requests, including anything else running on this PC" "Set LOCALHOST_BYPASS=false in .env"
}

# --- timeouts and context --------------------------------------------------------
$floor = As-Int (Get-Setting "ODYSSEUS_LOCAL_LLM_MIN_TIMEOUT" "0")
if ($floor -lt 120) {
    Add-Result "WARN" "local timeout floor" "ODYSSEUS_LOCAL_LLM_MIN_TIMEOUT is $floor; a cold 14B load can outlast upstream's 30-60 s timeouts" "Set ODYSSEUS_LOCAL_LLM_MIN_TIMEOUT=180 in .env"
} else {
    Add-Result "OK" "local timeout floor" "$floor s"
}
$numCtx = As-Int (Get-Setting "ODYSSEUS_OLLAMA_NUM_CTX" "0")
$ollamaCtx = As-Int (Get-UserEnv "OLLAMA_CONTEXT_LENGTH")
if ($numCtx -le 0 -and $ollamaCtx -le 0) {
    Add-Result "WARN" "context length" "neither ODYSSEUS_OLLAMA_NUM_CTX nor OLLAMA_CONTEXT_LENGTH is set; Ollama's default window is too small for instructions plus tools" "setx OLLAMA_CONTEXT_LENGTH 16384, restart Ollama, and set ODYSSEUS_OLLAMA_NUM_CTX=16384 in .env"
} elseif ($numCtx -le 0) {
    Add-Result "WARN" "context length" "OLLAMA_CONTEXT_LENGTH=$ollamaCtx but ODYSSEUS_OLLAMA_NUM_CTX is unset, so Odysseus may budget prompts for a bigger window than Ollama serves" "Set ODYSSEUS_OLLAMA_NUM_CTX=$ollamaCtx in .env"
} elseif ($ollamaCtx -gt 0 -and $ollamaCtx -ne $numCtx) {
    Add-Result "WARN" "context length" "ODYSSEUS_OLLAMA_NUM_CTX=$numCtx but OLLAMA_CONTEXT_LENGTH=$ollamaCtx" "Make them equal (prompts over Ollama's window are cut silently on its /v1 API)"
} elseif ($ollamaCtx -le 0) {
    Add-Result "WARN" "context length" "ODYSSEUS_OLLAMA_NUM_CTX=$numCtx but OLLAMA_CONTEXT_LENGTH is not set for Ollama" "setx OLLAMA_CONTEXT_LENGTH $numCtx, then restart Ollama"
} else {
    Add-Result "OK" "context length" "$numCtx tokens on both sides"
}

# --- Ollama -------------------------------------------------------------------------
if (-not $OllamaUrl) {
    $OllamaUrl = Get-UserEnv "OLLAMA_HOST"
    if (-not $OllamaUrl -or $OllamaUrl -match "^0\.0\.0\.0") { $OllamaUrl = "http://127.0.0.1:11434" }
    if ($OllamaUrl -notmatch "^https?://") { $OllamaUrl = "http://" + $OllamaUrl }
}
$OllamaUrl = $OllamaUrl.TrimEnd("/")
$ver = Get-Json "$OllamaUrl/api/version"
if (-not $ver) {
    Add-Result "FAIL" "ollama" "no answer from $OllamaUrl" "Start Ollama (it runs in the tray), or pass -OllamaUrl if it listens elsewhere"
} else {
    Add-Result "OK" "ollama" ("version " + $ver.version + " at $OllamaUrl")
    $tags = Get-Json "$OllamaUrl/api/tags"
    $models = @()
    if ($tags -and $tags.models) { $models = @($tags.models | ForEach-Object { $_.name }) }
    if ($models.Count -eq 0) {
        Add-Result "WARN" "ollama models" "Ollama has no models" "ollama pull <a model you like>, then add it in Odysseus under Settings -> Endpoints"
    } else {
        Add-Result "OK" "ollama models" ($models -join ", ")
    }
    $ps = Get-Json "$OllamaUrl/api/ps"
    if ($ps -and $ps.models) {
        foreach ($m in @($ps.models)) {
            $detail = $m.name
            if ($m.context_length) { $detail += ", context " + $m.context_length }
            if ($m.size -and $m.size_vram -ne $null -and [double]$m.size -gt 0) {
                $pct = [math]::Round(100.0 * [double]$m.size_vram / [double]$m.size)
                $detail += ", $pct% on GPU"
                if ($pct -lt 100) {
                    Add-Result "WARN" "loaded model" "$detail; the rest runs on CPU and is much slower" "Use a smaller quant or a smaller OLLAMA_CONTEXT_LENGTH"
                    continue
                }
            }
            Add-Result "OK" "loaded model" $detail
        }
    }
}

# --- background model (optional second machine) ------------------------------------
$bgUrl = Get-Setting "ODYSSEUS_BG_ENDPOINT"
$bgModel = Get-Setting "ODYSSEUS_BG_MODEL"
if ($bgUrl -or $bgModel) {
    if (-not ($bgUrl -and $bgModel)) {
        Add-Result "WARN" "background model" "set both ODYSSEUS_BG_ENDPOINT and ODYSSEUS_BG_MODEL, or neither" "Or choose it in Self-Improve -> Settings -> Background model"
    } else {
        Add-Result "OK" "background model" "$bgModel at $bgUrl (Settings in the app override this)"
    }
}

# --- research search -----------------------------------------------------------------
$searx = (Get-Setting "SEARXNG_INSTANCE" "http://localhost:8080").TrimEnd("/")
$reach = $false
try {
    $r = Invoke-WebRequest -Uri "$searx/healthz" -TimeoutSec $TimeoutSec -UseBasicParsing -ErrorAction Stop
    $reach = $r.StatusCode -lt 500
} catch {
    if ($_.Exception.Response) { $reach = $true }   # it answered, just not on /healthz
}
if ($reach) {
    Add-Result "OK" "searxng" "answering at $searx"
} else {
    Add-Result "WARN" "searxng" "no search engine at $searx; Research now will find nothing" "Run SearXNG (docker compose up -d searxng) or set SEARXNG_INSTANCE"
}

# --- sandbox -------------------------------------------------------------------------
$sandbox = (Get-Setting "ODYSSEUS_SELFIMPROVE_SANDBOX" "none").ToLower()
$docker = Get-Command docker -ErrorAction SilentlyContinue
$image = Get-Setting "ODYSSEUS_SELFIMPROVE_SANDBOX_IMAGE" "odysseus-selfimprove-sandbox:latest"
if ($sandbox -eq "docker") {
    if (-not $docker) {
        Add-Result "FAIL" "sandbox" "ODYSSEUS_SELFIMPROVE_SANDBOX=docker but docker is not installed; every queue item will fail" "Install Docker Desktop, or set ODYSSEUS_SELFIMPROVE_SANDBOX=none"
    } else {
        & docker image inspect $image *> $null
        if ($LASTEXITCODE -ne 0) {
            Add-Result "FAIL" "sandbox" "image $image is not built (or Docker Desktop is not running)" "Start Docker Desktop, then .\scripts\selfimprove_build_sandbox.ps1"
        } else {
            Add-Result "OK" "sandbox" "docker, image $image"
        }
    }
} elseif ($sandbox -ne "none") {
    Add-Result "FAIL" "sandbox" "ODYSSEUS_SELFIMPROVE_SANDBOX=$sandbox; it must be none or docker" "Fix the value in .env (the app refuses to start otherwise)"
} else {
    $fix = "Install Docker Desktop, build the image, set ODYSSEUS_SELFIMPROVE_SANDBOX=docker"
    if ($docker) { $fix = "Build the image (.\scripts\selfimprove_build_sandbox.ps1) and set ODYSSEUS_SELFIMPROVE_SANDBOX=docker" }
    Add-Result "WARN" "sandbox" "none: queue gates run model-written code as you" $fix
}

# --- GPU -------------------------------------------------------------------------------
$smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if ($smi) {
    $q = (& nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
    if ($q) {
        $f = $q.Split(",") | ForEach-Object { $_.Trim() }
        Add-Result "OK" "gpu" ("{0}, {1} MiB used of {2} MiB" -f $f[0], $f[2], $f[1])
    }
}

# --- worktree path length (Windows MAX_PATH) -----------------------------------------
$wt = Get-Setting "ODYSSEUS_SELFIMPROVE_WORKTREE_DIR"
if (-not $wt) {
    $data = Get-Setting "ODYSSEUS_DATA_DIR" (Join-Path $RepoRoot "data")
    $wt = Join-Path (Join-Path $data "selfimprove") "wt"
}
if ($OnWindows -and $wt.Length -gt 80) {
    Add-Result "WARN" "worktree path" "$wt is $($wt.Length) characters; deep test paths under it can pass Windows' 260 limit" "Set ODYSSEUS_SELFIMPROVE_WORKTREE_DIR=C:\si-wt"
}

# --- report ------------------------------------------------------------------------------
$fails = @($results | Where-Object { $_.status -eq "FAIL" }).Count
$warns = @($results | Where-Object { $_.status -eq "WARN" }).Count
if ($Json) {
    [pscustomobject]@{ fails = $fails; warns = $warns; results = $results } | ConvertTo-Json -Depth 4
} else {
    foreach ($r in $results) {
        $color = "Green"
        if ($r.status -eq "WARN") { $color = "Yellow" } elseif ($r.status -eq "FAIL") { $color = "Red" }
        Write-Host ("[{0,-4}] {1}: {2}" -f $r.status, $r.name, $r.detail) -ForegroundColor $color
        if ($r.fix) { Write-Host ("       fix: " + $r.fix) }
    }
    Write-Host ""
    Write-Host ("{0} problem(s), {1} warning(s)." -f $fails, $warns)
}
if ($fails -gt 0) { exit 1 } else { exit 0 }
