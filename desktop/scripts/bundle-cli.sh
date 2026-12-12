#!/bin/sh
# Build on each target OS/architecture. Never copy a developer's home, settings or credentials into the bundle.
set -eu
cd "$(dirname "$0")/../.."
# The app's users cannot pip install an extra, so Entra ID's library goes into the bundle
uv run --extra entra --with pyinstaller pyinstaller --noconfirm --clean --onedir --name freehand \
  --distpath desktop/runtime --workpath desktop/.pyinstaller --specpath desktop/.pyinstaller \
  --collect-all freehand --collect-all anthropic --collect-all prompt_toolkit --collect-all rich --collect-all azure.identity \
  --hidden-import freehand.terminal_child --hidden-import freehand.__main__ desktop/bundle_entry.py
FREEHAND_HOME="$(mktemp -d)" desktop/runtime/freehand/freehand --version
# PyInstaller only warns about a library it cannot find; this login makes no request and needs Entra ID's
FREEHAND_HOME="$(mktemp -d)" desktop/runtime/freehand/freehand login entra --resource x --deployment y >/dev/null
