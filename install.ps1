# Install Freehand with uv, which also provides the Python it runs on; nothing else needs to be installed first.
#
# From a checkout:   .\install.ps1
# From the internet: powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/microsoft/FreeHand/main/install.ps1 | iex"
#
# Freehand is built from its source on GitHub; it is not published on PyPI yet. FREEHAND_INSTALL_SPEC picks
# something else to install, for example a local checkout. Run it again, or `freehand update`, to upgrade.
[CmdletBinding()]
param([string]$Spec = $env:FREEHAND_INSTALL_SPEC)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$callerPath = $env:Path     # the PATH of the shell that ran this, which is where `freehand` is typed next

# Run from a checkout (pyproject.toml beside this script) to build and install that checkout.
$local = $PSScriptRoot -and (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'pyproject.toml'))
if ($local) { $Spec = $PSScriptRoot }
elseif (-not $Spec) { $Spec = "git+https://github.com/microsoft/FreeHand" }

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    if ($local) {
        # throw, not exit: pasted into an open PowerShell window, exit would close the window with the message in it
        throw ("Git for Windows is required. Install it (winget install --id Git.Git -e, or " +
            "https://git-scm.com/download/win), open a new terminal and run this again.")
    }
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    if ($local) {
        throw 'Install uv (https://docs.astral.sh/uv/), reopen PowerShell and run .\install.ps1 again.'
    }
    Write-Host "Installing uv (https://docs.astral.sh/uv/), which manages Freehand's Python environment..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

if ($local) {
    uv tool install --reinstall --python 3.12 $Spec     # warns, with the fix, if the command directory is not on PATH
} else {
    uv tool install --upgrade --python 3.12 $Spec
}
if ($LASTEXITCODE -ne 0) { throw "uv could not install Freehand (exit code $LASTEXITCODE)." }

$binDir = uv tool dir --bin 2>$null
if (-not $binDir) { $binDir = "$env:USERPROFILE\.local\bin" }
# uv can return a mixed-slash path when a tool directory is set via the environment.
$binDir = $binDir.Replace('/', '\')
# Only change the current process. The user decides whether to persist the directory with update-shell.
if (($env:Path -split ";" | ForEach-Object { $_.TrimEnd("\") }) -notcontains $binDir.TrimEnd("\")) {
    $env:Path = "$binDir;$env:Path"
}
Write-Host ""
if ($local) {
    Write-Host "Freehand is installed and ready in this terminal. Next:"
    if (($callerPath -split ";" | ForEach-Object { $_.TrimEnd("\") }) -notcontains $binDir.TrimEnd("\")) {
        Write-Host "  uv tool update-shell   # optional: add $binDir for future terminals"
    }
    Write-Host "  freehand doctor     # check Git Bash and the environment without a model call"
} else {
    Write-Host "Freehand is installed. Next:"
    if (($callerPath -split ";" | ForEach-Object { $_.TrimEnd("\") }) -notcontains $binDir.TrimEnd("\")) {
        Write-Host "  Open a new terminal (or add $binDir to PATH): this shell does not see it yet."
    }
}
Write-Host "  freehand login      # Continue with ChatGPT (or an API key: freehand login openai | anthropic)"
Write-Host "  cd your\project; freehand"
