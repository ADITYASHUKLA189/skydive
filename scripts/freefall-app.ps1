param(
    [switch]$Onboarding
)

$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root ".venv\Scripts\python.exe"
$PyW = Join-Path $Root ".venv\Scripts\pythonw.exe"

if (-not (Test-Path $Py)) {
    Write-Error "Virtual environment not found at $Py. Run: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e '.[dev,gui]'"
    exit 1
}

$Runner = if (Test-Path $PyW) { $PyW } else { $Py }
$ArgsList = @("-m", "freefall.win_app")
if ($Onboarding) {
    $ArgsList += "--onboarding"
}

Start-Process -FilePath $Runner -ArgumentList $ArgsList -WorkingDirectory $Root
