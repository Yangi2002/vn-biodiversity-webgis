param(
    [Parameter(Mandatory = $true)][string]$ResearchArchive,
    [ValidateSet("Diagnostic", "Train")][string]$Mode = "Diagnostic",
    [ValidateRange(1, 5)][int]$Epochs = 2,
    [string]$Feedback = "",
    [string]$ReferenceReview = "",
    [string]$EvaluationLock = "",
    [string]$DiagnosticArchive = "",
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe" }
foreach ($RequiredPath in @($Python, $ResearchArchive)) {
    if (-not (Test-Path -LiteralPath $RequiredPath -PathType Leaf)) { throw "File not found: $RequiredPath" }
}
$Arguments = @((Join-Path $PSScriptRoot "prepare_source_repair.py"), "--project-root", $ProjectRoot,
               "--research-archive", $ResearchArchive, "--mode", $Mode.ToLowerInvariant(), "--epochs", $Epochs)
if ($Feedback) { $Arguments += @("--feedback", $Feedback) }
if ($ReferenceReview) { $Arguments += @("--reference-review", $ReferenceReview) }
if ($EvaluationLock) { $Arguments += @("--evaluation-lock", $EvaluationLock) }
if ($DiagnosticArchive) { $Arguments += @("--diagnostic-archive", $DiagnosticArchive) }
& $Python @Arguments
if ($LASTEXITCODE -ne 0) { throw "Source repair preparation failed (exit $LASTEXITCODE)." }
