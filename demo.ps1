# Demo driver for screen recording.
#
#   .\demo.ps1 -Warm     # run FIRST, off-camera: caches the model + store
#   .\demo.ps1           # the actual take
#
# Keeps output clean (no HF warnings / download bars) and paces the three acts:
# ingest -> diagnose -> prove.

param(
    [switch]$Warm,
    [double]$Pause = 2.5
)

Set-Location $PSScriptRoot

# Model is cached after -Warm, so go offline: faster, and no "unauthenticated
# request to HF Hub" warning leaking into the recording.
$env:HF_HUB_DISABLE_PROGRESS_BARS = "1"
$env:HF_HUB_DISABLE_TELEMETRY     = "1"
$env:TRANSFORMERS_VERBOSITY       = "error"
$env:TOKENIZERS_PARALLELISM       = "false"
if (-not $Warm) { $env:HF_HUB_OFFLINE = "1" }

$py = ".\.venv\Scripts\python.exe"

function Say($text) {
    Write-Host ""
    Write-Host "# $text" -ForegroundColor DarkGray
}

function Run([string[]]$LogrcaArgs, [string]$Display) {
    Write-Host ""
    Write-Host "$ python -m logrca $Display" -ForegroundColor Green
    Start-Sleep -Milliseconds 400
    & $py -m logrca @LogrcaArgs 2>$null
    Start-Sleep -Seconds $Pause
}

if ($Warm) {
    Write-Host "warming model + store (off camera)..." -ForegroundColor Yellow
    & $py -m logrca index --sample data/eval_logs.json 2>$null | Out-Null
    & $py -m logrca search "warmup" -k 1 2>$null | Out-Null
    Write-Host "ready. clear the screen, then run:  .\demo.ps1" -ForegroundColor Yellow
    exit 0
}

$Q = "cache layer cannot obtain a connection, redis clients are blocked waiting"

# --- Act 1: ingest -------------------------------------------------------
Say "1. Ingest CloudWatch logs -> normalize volatile fields -> group into incidents"
Run @('index', '--sample', 'data/eval_logs.json') 'index --sample data/eval_logs.json'

# --- Act 2: diagnose -----------------------------------------------------
Say "2. A new error arrives, in the operator's own words - no keywords copied from the logs."
Say "   Two past incidents both say 'connection pool exhausted'. Pick the right one."
Run @('rca', $Q, '-k', '3') "rca `"$Q`" -k 3"

# --- Act 3: prove --------------------------------------------------------
Say "3. Prove it beats keyword search on a labeled benchmark"
Run @('evaluate', '--baseline') 'evaluate --baseline'

Write-Host ""
Write-Host "# Exposed to any agent via MCP: query_logs, index_logs, search_similar_incidents, draft_rca" -ForegroundColor DarkGray
Write-Host ""
