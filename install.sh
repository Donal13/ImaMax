#!/usr/bin/env bash
# Install, update or remove ImaMax for the current user. No root needed.
#
#   ./install.sh               install, or update an existing install
#   ./install.sh --venv        use a private copy of PyQt6 and Pillow, even if
#                              the system provides them
#   ./install.sh --uninstall   remove it (your settings are kept)
#
# Set PYTHON=/path/to/python3 to choose the interpreter.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
DEST="$DATA/imamax"
LAUNCHER="$HOME/.local/bin/imamax"
DESKTOP="$DATA/applications/ImaMax.desktop"
ICON="$DATA/icons/hicolor/scalable/apps/imamax.svg"

say()  { printf '%s\n' "$*"; }
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

refresh_menus() {
    if command -v update-desktop-database >/dev/null; then
        update-desktop-database "$DATA/applications" >/dev/null 2>&1 || true
    fi
    if command -v gtk-update-icon-cache >/dev/null; then
        gtk-update-icon-cache -f -t "$DATA/icons/hicolor" >/dev/null 2>&1 || true
    fi
    local tool
    for tool in kbuildsycoca6 kbuildsycoca5; do
        if command -v "$tool" >/dev/null; then
            "$tool" >/dev/null 2>&1 || true
            break
        fi
    done
}

# Does this interpreter have everything ImaMax needs?
has_requirements() {
    "$1" - >/dev/null 2>&1 <<'PY'
import sys
from PyQt6.QtCore import PYQT_VERSION
import PyQt6.QtSvg, PyQt6.QtWidgets
import PIL
pillow = tuple(int(n) for n in PIL.__version__.split(".")[:2])
sys.exit(not (PYQT_VERSION >= 0x060400 and pillow >= (9, 1)))
PY
}

FORCE_VENV=0
case "${1:-}" in
    "") ;;
    --venv) FORCE_VENV=1 ;;
    --uninstall)
        rm -rf "$DEST"
        rm -f "$LAUNCHER" "$DESKTOP" "$ICON"
        refresh_menus
        say "ImaMax has been removed. Settings remain in ~/.config/ImaMax."
        exit 0 ;;
    -h|--help) sed -n '2,/^set /{/^set /d;s/^# \{0,1\}//;p;}' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) fail "unknown option: $1 (try --help)" ;;
esac

[ "$(id -u)" -ne 0 ] || fail "run this as your normal user, not with sudo."
[ -f "$SRC/imamax/main.py" ] || fail "run this from the ImaMax folder."

# Prefer the system Python: an active venv or conda could vanish later
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
    if [ -x /usr/bin/python3 ]; then PY=/usr/bin/python3; else PY="$(command -v python3 || true)"; fi
fi
[ -n "$PY" ] || fail "Python 3 is not installed."
PY="$(command -v "$PY")" || fail "PYTHON doesn't point to an interpreter."
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 9))' || fail "ImaMax needs Python 3.9 or newer."

mkdir -p "$DEST"

if [ "$FORCE_VENV" -eq 0 ] && has_requirements "$PY"; then
    say "Using the PyQt6 and Pillow already on this system."
    RUN_PY="$PY"
else
    RUN_PY="$DEST/venv/bin/python"
    if ! has_requirements "$RUN_PY"; then
        say "Downloading PyQt6 and Pillow into a private environment (a few minutes at most)…"
        rm -rf "$DEST/venv"
        if ! "$PY" -m venv "$DEST/venv"; then
            rm -rf "$DEST/venv"
            fail "couldn't create a Python environment. On Kubuntu, Ubuntu or Debian, either
  sudo apt install python3-pyqt6 python3-pyqt6.qtsvg python3-pil qt6-image-formats-plugins   (recommended)
  sudo apt install python3-venv
and run this again."
        fi
        "$RUN_PY" -m pip install --quiet --disable-pip-version-check -r "$SRC/requirements.txt" \
            || fail "couldn't download PyQt6 and Pillow. Check your connection and run this again."
    fi
    if command -v ldconfig >/dev/null && ! ldconfig -p | grep 'libxcb-cursor\.so' >/dev/null; then
        say "Note: on an X11 session this also needs:  sudo apt install libxcb-cursor0"
    fi
fi

# Copy beside the old version, check it starts, then swap
rm -rf "$DEST/app.new"
mkdir -p "$DEST/app.new/imamax"
cp "$SRC/image_viewer.py" "$SRC/LICENSE" "$DEST/app.new/"
cp "$SRC"/imamax/*.py "$SRC"/imamax/*.svg "$DEST/app.new/imamax/"
if ! VERSION="$("$RUN_PY" "$DEST/app.new/image_viewer.py" --version 2>&1)"; then
    rm -rf "$DEST/app.new"
    say "$VERSION" >&2
    fail "ImaMax couldn't start (see above). If a library is missing, try:
  sudo apt install libegl1 libgl1 libxkbcommon0 libdbus-1-3 libfontconfig1"
fi
rm -rf "$DEST/app"
mv "$DEST/app.new" "$DEST/app"

mkdir -p "$(dirname "$LAUNCHER")" "$(dirname "$DESKTOP")" "$(dirname "$ICON")"
# shellcheck disable=SC2016  # $@ belongs to the launcher
printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$RUN_PY" "$DEST/app/image_viewer.py" > "$LAUNCHER"
chmod +x "$LAUNCHER"
if [ "$RUN_PY" = "$PY" ]; then
    rm -rf "$DEST/venv"  # left from an earlier install; nothing uses it now
fi
cp "$SRC/imamax/imamax.svg" "$ICON"
# An absolute path works even if ~/.local/bin isn't on the desktop's PATH
while IFS= read -r line; do
    case "$line" in Exec=*) line="Exec=\"$LAUNCHER\" %f" ;; esac
    printf '%s\n' "$line"
done < "$SRC/ImaMax.desktop" > "$DESKTOP"
refresh_menus

say "$VERSION is installed. Open it from the application menu, or right-click an image ▸ Open With."
case ":$PATH:" in
    *":$HOME/.local/bin:"*) say "In a terminal: imamax [image or folder]" ;;
    *) say "In a terminal, after logging out and back in: imamax [image or folder]" ;;
esac
