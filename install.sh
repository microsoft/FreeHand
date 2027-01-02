#!/bin/sh
# Install Freehand with uv, which also provides the Python it runs on; nothing else needs to be installed first.
#
#   curl -LsSf https://raw.githubusercontent.com/microsoft/FreeHand/main/install.sh | sh
#
# A new default install gets a private uv tool directory per build. Custom sources and pre-existing uv tools
# stay under uv's control; never silently enroll them in automatic updates.
set -eu

if [ -n "${FREEHAND_INSTALL_SPEC:-}" ]; then
    set -- "$FREEHAND_INSTALL_SPEC"
else
    set -- --prerelease disallow freehand-ai
fi
caller_path="$PATH"     # the PATH of the shell that ran this, which is where `freehand` is typed next

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv (https://docs.astral.sh/uv/), which manages Freehand's Python environment..."
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | sh
    else
        echo "error: neither curl nor wget is available to download uv" >&2
        exit 1
    fi
    PATH="${XDG_BIN_HOME:-$HOME/.local/bin}:$HOME/.cargo/bin:$PATH"
    export PATH
fi

bin_dir="$(uv tool dir --bin 2>/dev/null || echo "$HOME/.local/bin")"
launcher="$bin_dir/freehand"
versions="$bin_dir/.freehand-versions"
current="$(readlink "$launcher" 2>/dev/null || true)"
# On macOS the launcher may use the physical path even when the bin directory is reached via a symlink.
physical="$(cd -P "$versions" 2>/dev/null && pwd || true)"
case "$current" in
    "$versions"/build.*/tools/freehand-ai/bin/freehand|"${physical:-$versions}"/build.*/tools/freehand-ai/bin/freehand)
        if [ -n "${FREEHAND_INSTALL_SPEC:-}" ]; then
            echo "A managed Freehand already exists. Choose a separate UV_TOOL_BIN_DIR for a custom source." >&2
            exit 1
        fi
        exec "$launcher" update ;;
esac
if [ -n "${FREEHAND_INSTALL_SPEC:-}" ] || [ -e "$launcher" ] || [ -L "$launcher" ]; then
    uv tool install --upgrade --python 3.12 "$@"
else
    mkdir -p "$versions"
    build="$(mktemp -d "$versions/build.XXXXXXXX")"
    # Remember the installing uv, not one on a future project's PATH.
    uv_path="$(command -v uv)"
    case "$uv_path" in /*) ;; *) uv_path="$PWD/$uv_path" ;; esac
    ln -s "$uv_path" "$build/uv"
    UV_TOOL_DIR="$build/tools" UV_TOOL_BIN_DIR="$bin_dir" uv tool install --upgrade --python 3.12 "$@"
    echo 'Automatic updates default to on. Set "auto_update": false in ~/.freehand/config.json for notices only.'
fi
echo
echo "Freehand is installed. Next:"
case ":$caller_path:" in
    *":$bin_dir:"*) ;;
    *)
        # uv's own installer adds the directory to the shell's startup files, which only new shells read
        if [ -f "$bin_dir/env" ]; then
            echo "  . \"$bin_dir/env\"     # or open a new terminal: $bin_dir is not on this shell's PATH yet"
        else
            echo "  uv tool update-shell   # then open a new terminal: $bin_dir is not on PATH yet"
        fi ;;
esac
echo "  freehand login      # Continue with ChatGPT (or an API key: freehand login openai | anthropic)"
echo "  cd your/project && freehand"
