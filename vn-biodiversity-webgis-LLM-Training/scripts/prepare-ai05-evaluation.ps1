param(
    [Parameter(Mandatory = $true)][string]$CandidateArchive,
    [string]$BaselineArchive = "",
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe" }
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw "Python not found: $Python. Pass -Python with the existing virtual-environment python.exe."
}
foreach ($ArchivePath in @($CandidateArchive, $BaselineArchive) | Where-Object { $_ }) {
    if (-not (Test-Path -LiteralPath $ArchivePath -PathType Leaf)) {
        throw "Research ZIP not found: $ArchivePath. Select its current location."
    }
}
$Arguments = @((Join-Path $PSScriptRoot "prepare_ai05_evaluation.py"), "--project-root", $ProjectRoot, "--candidate-archive", $CandidateArchive)
if ($BaselineArchive) { $Arguments += @("--baseline-archive", $BaselineArchive) }
& $Python @Arguments
if ($LASTEXITCODE -ne 0) { throw "AI05 evaluation preparation failed (exit $LASTEXITCODE)." }
