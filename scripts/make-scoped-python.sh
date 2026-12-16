#!/usr/bin/env bash
# Build .venv/Tutai.app — a TCC-scoped interpreter bundle for the
# Tutai LaunchAgents.
#
# Why a bundle, not just a re-signed binary copy (the history matters —
# each simpler variant failed for a concrete reason):
#
#   1. Granting TCC permissions (mic, Accessibility) to the venv python
#      symlink grants them to the GLOBAL framework python — every script
#      that interpreter runs. Not scoped.
#   2. A plain copy of `bin/python3.13` has the same cdhash → same TCC
#      identity as the original. Still not scoped.
#   3. Re-signed copy of `bin/python3.13` with a custom identifier: has
#      its own identity, BUT that file is a framework STUB which exec()s
#      Resources/Python.app at startup — the running process is the
#      global Python.app again. Not scoped.
#   4. Re-signed copy of the final Python.app image: correct identity,
#      but a bare binary has no Info.plist → no
#      NSMicrophoneUsageDescription → the mic permission prompt never
#      appears and the wake listener records silence.
#
# Hence: a minimal .app bundle whose executable IS the final interpreter
# image, with an Info.plist that carries the usage descriptions and the
# com.tutai.agent identity. Both LaunchAgents run it, so the
# Microphone and Accessibility lists show a single, well-scoped
# "Tutai" entry.
#
# venv discovery inside the bundle: python looks for pyvenv.cfg next to
# the executable and one directory up — we place a copy at
# Contents/pyvenv.cfg, making Contents/ the venv prefix, and symlink
# Contents/lib → ../../lib so site-packages resolves into the real venv.
#
# Idempotent; re-run after `brew upgrade python` (the copy pins the old
# Cellar path). Re-signing → new cdhash → macOS drops recorded trust:
# re-enable the toggles in Privacy & Security after an upgrade. That is
# the scoping working as intended.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VENV="$PROJECT_ROOT/.venv"
APP="$VENV/Tutai.app"
EXE="$APP/Contents/MacOS/Tutai"

REAL="$(readlink -f "$VENV/bin/python")"
if [ ! -x "$REAL" ]; then
    echo "ERROR: cannot resolve $VENV/bin/python" >&2
    exit 1
fi
# Framework builds: bin/python3.x is a stub; the final image lives in
# Resources/Python.app (see header, variant 3). Non-framework builds
# have no such app — REAL already is the final image.
VER_DIR="$(dirname "$(dirname "$REAL")")"
APP_BIN="$VER_DIR/Resources/Python.app/Contents/MacOS/Python"
if [ -x "$APP_BIN" ]; then
    REAL="$APP_BIN"
fi

if [ -x "$EXE" ] && [ "$EXE" -nt "$REAL" ] && [ "$EXE" -nt "${BASH_SOURCE[0]}" ]; then
    echo "✓ $APP is up to date (source: $REAL)"
    exit 0
fi

mkdir -p "$APP/Contents/MacOS"

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key>
    <string>com.tutai.agent</string>
    <key>CFBundleName</key>
    <string>Tutai</string>
    <key>CFBundleExecutable</key>
    <string>Tutai</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>0.1.0</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSMicrophoneUsageDescription</key>
    <string>Tutai listens for the wake word and voice commands.</string>
    <key>NSAppleEventsUsageDescription</key>
    <string>Tutai dispatches actions (notes, notifications, app control) via AppleScript.</string>
</dict>
</plist>
EOF

cp -f "$VENV/pyvenv.cfg" "$APP/Contents/pyvenv.cfg"
ln -sfn "../../lib" "$APP/Contents/lib"
# Sign the executable OUTSIDE the bundle, then move it in. Signing a
# path inside Contents/MacOS makes codesign try to seal the whole
# bundle, which rejects the pyvenv.cfg/lib entries in Contents/. The
# signature lives in the Mach-O itself, so it survives the move — and
# TCC keys off the main executable's signature (custom identifier ⇒
# unique cdhash ⇒ own identity); the bundle seal isn't needed.
TMP_BIN="$(mktemp -d)/Tutai"
cp -f "$REAL" "$TMP_BIN"
codesign --force --sign - --identifier com.tutai.agent "$TMP_BIN"
mv -f "$TMP_BIN" "$EXE"

# Smoke test: venv site-packages must resolve through the bundle prefix
# (tutai importable) and the process must keep the bundle executable
# as its image (no re-exec back to the global Python.app).
"$EXE" - <<'PY'
import os
import sys
import tutai  # noqa: F401
exe = os.path.realpath(sys.executable)
assert exe.endswith("Tutai.app/Contents/MacOS/Tutai"), f"re-exec'd: {exe}"
print(f"✓ scoped interpreter ok: prefix={sys.prefix}")
PY

echo "✓ built $APP (identifier com.tutai.agent)"
