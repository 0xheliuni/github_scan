$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath .\.venv\Scripts\python.exe)) {
    python -m venv .venv
    if ($LASTEXITCODE) { throw "Python 3.12 is required" }
}
& .\.venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements.txt
if ($LASTEXITCODE) { throw "Dependency installation failed" }
& .\.venv\Scripts\python.exe -m pip install --disable-pip-version-check -q --only-binary=:all: -r requirements-translation.txt
if ($LASTEXITCODE) { throw "Translation dependency installation failed" }
& .\.venv\Scripts\python.exe install_translation.py
if ($LASTEXITCODE) { throw "Translation model installation failed" }
& .\.venv\Scripts\python.exe run.py --demo
