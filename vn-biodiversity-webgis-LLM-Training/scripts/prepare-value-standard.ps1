param(
    [Parameter(Mandatory = $true)][string]$FrozenBundle,
    [string]$ReferenceArchive = "",
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe' }
foreach ($RequiredPath in @($Python)) {
    if (-not (Test-Path -LiteralPath $RequiredPath -PathType Leaf)) { throw "File not found: $RequiredPath" }
}
if (-not (Test-Path -LiteralPath $FrozenBundle -PathType Container)) { throw "Frozen v2 input directory not found: $FrozenBundle" }
$PrepareArguments = @((Join-Path $PSScriptRoot 'prepare_value_standard.py'), '--frozen-bundle', $FrozenBundle)
if ($ReferenceArchive) {
    if (-not (Test-Path -LiteralPath $ReferenceArchive -PathType Leaf)) { throw "Reference archive not found: $ReferenceArchive" }
    $PrepareArguments += @('--reference-archive', $ReferenceArchive)
}
& $Python @PrepareArguments
if ($LASTEXITCODE -ne 0) { throw "Value standard preparation failed (exit $LASTEXITCODE)." }
