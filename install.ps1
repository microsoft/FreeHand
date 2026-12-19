# Install Freehand with uv, which also provides the Python it runs on; nothing else needs to be installed first.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/microsoft/FreeHand/main/install.ps1 | iex"
#
# Freehand is built from its source on GitHub; it is not published on PyPI yet. FREEHAND_INSTALL_SPEC picks
# something else to install, for example a local checkout. Run it again, or `freehand update`, to upgrade.
[CmdletBinding()]
param([string]$Spec = $env:FREEHAND_INSTALL_SPEC)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
if (-not $Spec) { $Spec = "git+https://github.com/microsoft/FreeHand" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (https://docs.astral.sh/uv/), which manages Freehand's Python environment..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

uv tool install --upgrade --python 3.12 $Spec
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$binDir = (uv tool dir --bin)
Write-Host ""
Write-Host "Freehand is installed. Next:"
if (($env:Path -split ";") -notcontains $binDir) {
    Write-Host "  Open a new terminal (or add $binDir to PATH): this shell does not see it yet."
}
Write-Host "  freehand login      # Continue with ChatGPT (or an API key: freehand login openai | anthropic)"
Write-Host "  cd your\project; freehand"
