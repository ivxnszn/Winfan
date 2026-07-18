param(
    [switch]$Check
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location -LiteralPath $Root

function Show-LaunchError([string]$Message) {
    try {
        Add-Type -AssemblyName PresentationFramework
        [System.Windows.MessageBox]::Show(
            $Message,
            "WinFan could not start",
            [System.Windows.MessageBoxButton]::OK,
            [System.Windows.MessageBoxImage]::Error
        ) | Out-Null
    } catch {
        Write-Error $Message
    }
}

function Test-IsAdministrator {
    $Identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $Principal = [Security.Principal.WindowsPrincipal]::new($Identity)
    return $Principal.IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator
    )
}

function Test-CompatiblePython([string]$Executable) {
    & $Executable -c (
        "import sys; " +
        "raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
    ) 2>$null
    return $LASTEXITCODE -eq 0
}

function Find-BasePython {
    $command = Get-Command python -ErrorAction SilentlyContinue
    if ($command -and (Test-CompatiblePython $command.Source)) {
        return $command.Source
    }

    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) {
        $resolved = & $launcher.Source -3 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $resolved) {
            $candidate = ($resolved | Select-Object -First 1)
            if (Test-CompatiblePython $candidate) {
                return $candidate
            }
        }
    }
    return $null
}

try {
    if (Test-IsAdministrator) {
        Show-LaunchError (
            "WinFan refuses to run elevated because its project-local code and " +
            "dependencies are user-writable. Close this administrator window " +
            "and double-click WinFan.bat normally."
        )
        exit 3
    }

    $VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        $BasePython = Find-BasePython
        if (-not $BasePython) {
            Show-LaunchError (
                "WinFan needs Python 3.10 or newer for its one-time setup. " +
                "Install Python from python.org with 'Add Python to PATH' enabled, " +
                "then run WinFan.bat again."
            )
            exit 2
        }
        & $BasePython -m venv (Join-Path $Root ".venv")
        if ($LASTEXITCODE -ne 0) { throw "The local Python environment could not be created." }
    }

    if (-not (Test-CompatiblePython $VenvPython)) {
        Show-LaunchError (
            "WinFan's project-local environment needs Python 3.10 or newer. " +
            "Remove the .venv folder, install a current Python release, and " +
            "run WinFan.bat again so it can rebuild the environment."
        )
        exit 2
    }

    & $VenvPython -c "import PySide6, psutil, clr" 2>$null
    if ($LASTEXITCODE -ne 0) {
        & $VenvPython -m pip install --disable-pip-version-check -r (Join-Path $Root "requirements.txt")
        if ($LASTEXITCODE -ne 0) { throw "WinFan dependencies could not be installed." }
    }

    if ($Check) {
        Write-Output "WinFan launch preflight passed."
        exit 0
    }

    $env:PYTHONUTF8 = "1"
    & $VenvPython -m winfan
    exit $LASTEXITCODE
} catch {
    Show-LaunchError $_.Exception.Message
    exit 1
}
