param(
    [Parameter(Mandatory = $true)][string]$ResearchArchive,
    [int]$MaxSteps = 400,
    [int]$EvaluateEvery = 50,
    [switch]$ReviewOnly,
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe" }
$Arguments = @((Join-Path $PSScriptRoot "prepare_small_learning_bundle.py"),
    "--project-root", $ProjectRoot, "--research-archive", $ResearchArchive,
    "--max-steps", $MaxSteps, "--evaluate-every", $EvaluateEvery)
if ($ReviewOnly) { $Arguments += "--review-only" }
& $Python @Arguments
if ($LASTEXITCODE -ne 0) { throw "Small-learning bundle preparation failed (exit $LASTEXITCODE)." }
