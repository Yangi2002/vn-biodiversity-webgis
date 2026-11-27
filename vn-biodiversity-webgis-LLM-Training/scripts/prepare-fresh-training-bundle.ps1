param(
    [int]$PretrainSteps = 4000,
    [int]$Epochs = 3,
    [int]$BatchSize = 4,
    [switch]$ApproveCorpus,
    [switch]$ReviewOnly,
    [string]$ResearchArchive = "",
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) {
    $Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $Python)) { $Python = "python" }
}
$Arguments = @(
    (Join-Path $PSScriptRoot "prepare_fresh_training_bundle.py"),
    "--project-root", $ProjectRoot,
    "--steps", $PretrainSteps, "--epochs", $Epochs, "--batch-size", $BatchSize
)
if ($ApproveCorpus) { $Arguments += "--approve-corpus" }
if ($ReviewOnly) { $Arguments += "--review-only" }
if ($ResearchArchive) { $Arguments += @("--research-archive", $ResearchArchive) }
& $Python @Arguments
if ($LASTEXITCODE -ne 0) { throw "Bundle preparation failed (exit $LASTEXITCODE)." }
