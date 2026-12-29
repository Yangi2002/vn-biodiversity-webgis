# STAC_BOT

STAC_BOT answers questions about Vietnamese biodiversity using scientific
records in PostgreSQL and source evidence selected by Evidence Reader v2.

## Current local release

The serving scripts require Evidence Reader `3cfce01fbb3f`, native checkpoint
`d4548e0a1a98`, and the matching tokenizer. The native training input is stored
in `artifacts/releases/stac-native-sft-v1-local`.

To build the local serving release from the Kaggle result and start it, run
these PowerShell commands from this directory:

```powershell
.\.venv\Scripts\python.exe .\scripts\package_native_release.py --evidence-reader-result "$env:USERPROFILE\Downloads\STAC_BOT-evidence-reader-nearby-result.zip" --execute
.\scripts\start_native.ps1
```

The release is stored at `artifacts/releases/stac-evidence-reader-v2-environment-local`
with a ZIP beside it. [Local health endpoint](http://127.0.0.1:8002/health)

## Data and training

The runtime and training commands live in `src/stac_bot`. Run
`python -m stac_bot --help` with `src` on `PYTHONPATH`. Use the scripts and
notebooks in [kaggle](kaggle/) to package inputs and run training and evaluation
on Kaggle. The [IR-GEE workflow](IR-GEE/README.md) handles environmental data
collection and import.

Model weights, release archives, dataset outputs, and local environment files
are excluded from Git. The repository tracks the code, configurations, and tests.
