param(
    [Parameter(Mandatory = $true)][string]$ResearchArchive,
    [int]$MaxSteps = 600,
    [int]$ValueGroups = 64,
    [switch]$ReviewOnly,
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe" }
$Arguments = @((Join-Path $PSScriptRoot "prepare_evidence_curriculum_revision.py"),
    "--project-root", $ProjectRoot, "--research-archive", $ResearchArchive,
    "--max-steps", $MaxSteps, "--value-focused", "--value-groups", $ValueGroups)
if ($ReviewOnly) { $Arguments += "--review-only" }
& $Python @Arguments
if ($LASTEXITCODE -ne 0) { throw "Value-focused SFT preparation failed (exit $LASTEXITCODE)." }
