# Install Freehand with uv, which also provides the Python it runs on; nothing else needs to be installed first.
#
#   irm https://raw.githubusercontent.com/microsoft/FreeHand/main/install.ps1 | iex
#
# FREEHAND_INSTALL_SPEC picks something else to install, for example a local checkout.
# Run it again, or `freehand update`, to upgrade.
$ErrorActionPreference = "Stop"

$spec = if ($env:FREEHAND_INSTALL_SPEC) { $env:FREEHAND_INSTALL_SPEC } else { "git+https://github.com/microsoft/FreeHand" }
$callerPath = $env:PATH

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (https://docs.astral.sh/uv/), which manages Freehand's Python environment..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $extra = @(
        (Join-Path $HOME ".local\bin"),
        (Join-Path $HOME ".cargo\bin")
    ) | Where-Object { Test-Path $_ }
    if ($extra) {
        $env:PATH = ($extra -join ";") + ";" + $env:PATH
    }
}

& uv tool install --upgrade --python 3.12 $spec
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$binDir = (& uv tool dir --bin 2>$null)
if (-not $binDir) {
    $binDir = Join-Path $HOME ".local\bin"
}

Write-Host ""
Write-Host "Freehand is installed. Next:"
$pathParts = ($callerPath -split ";") | ForEach-Object { $_.TrimEnd("\").ToLowerInvariant() }
if ($pathParts -notcontains $binDir.TrimEnd("\").ToLowerInvariant()) {
    Write-Host "  uv tool update-shell   # then open a new terminal: $binDir is not on PATH yet"
}
Write-Host "  freehand login      # Continue with ChatGPT (or an API key: freehand login openai | anthropic)"
Write-Host "  cd your\project; freehand"
