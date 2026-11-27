param(
    [Parameter(Mandatory = $true)][string]$ResearchArchive,
    [int]$TrainGroups = 128,
    [int]$DevelopmentGroups = 24,
    [int]$AssessmentGroups = 24,
    [int]$MaxSteps = 1200,
    [switch]$ReviewOnly,
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe" }
$Arguments = @((Join-Path $PSScriptRoot "prepare_evidence_curriculum.py"),
    "--project-root", $ProjectRoot, "--research-archive", $ResearchArchive,
    "--train-groups", $TrainGroups, "--development-groups", $DevelopmentGroups,
    "--assessment-groups", $AssessmentGroups, "--max-steps", $MaxSteps)
if ($ReviewOnly) { $Arguments += "--review-only" }
& $Python @Arguments
if ($LASTEXITCODE -ne 0) { throw "Curriculum preparation failed (exit $LASTEXITCODE)." }
