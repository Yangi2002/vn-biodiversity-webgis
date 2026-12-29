param(
    [int]$Port = 8002,
    [ValidateSet('cpu','cuda')][string]$Device = 'cpu',
    [string]$ReleasePath
)
$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
$release = if ($ReleasePath) { (Resolve-Path -LiteralPath $ReleasePath).Path } else {
    Join-Path $project 'artifacts/releases/stac-evidence-reader-v2-environment-local'
}
$python = Join-Path $project '.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath (Join-Path $release 'release.json') -PathType Leaf)) {
    throw 'Missing the current Evidence Reader release. Run scripts/package_native_release.py first.'
}
& $python (Join-Path $PSScriptRoot 'package_native_release.py') --verify $release
if ($LASTEXITCODE -ne 0) { throw 'Release integrity check failed.' }
$manifest = Get-Content -Raw (Join-Path $release 'release.json') | ConvertFrom-Json
$env:PYTHONPATH = Join-Path $release 'src'
$env:STAC_CHECKPOINT = Join-Path $release 'model.pt'
$env:STAC_TOKENIZER = Join-Path $release 'tokenizer.json'
$env:STAC_DEVICE = $Device
$env:STAC_ENV_FILE = Join-Path (Split-Path $project -Parent) 'vn-biodiversity-webgis-API/.env'
$env:STAC_SCOPED_EVIDENCE = '1'
$env:STAC_SOURCE_SELECTOR = $null
$env:STAC_EVIDENCE_READER = Join-Path $release 'evidence-reader.pt'
$env:STAC_EXPECTED_READER_SHA256 = $manifest.evidence_reader_sha256
& $python -m uvicorn stac_bot.service:app --host 127.0.0.1 --port $Port
exit $LASTEXITCODE
