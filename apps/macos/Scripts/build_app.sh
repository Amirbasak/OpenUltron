#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$ROOT"

APP="$ROOT/build/Ultron.app"
BIN_DIR="$ROOT/build"
MODULE_CACHE="$ROOT/.build/app-module-cache"
mkdir -p "$BIN_DIR" "$MODULE_CACHE"

# 1. Build the React HUD into src/ultron/server/static.
(cd "$ROOT/frontend" && npm run build)

# 2. Compile the native macOS shell.
SDK="$(xcrun --show-sdk-path)"
SOURCES="$(find "$ROOT/apps/macos/UltronApp/Sources" -name '*.swift' | sort)"
swiftc \
    -O \
    -swift-version 5 \
    -parse-as-library \
    -target arm64-apple-macosx14.0 \
    -sdk "$SDK" \
    -module-cache-path "$MODULE_CACHE" \
    -framework SwiftUI \
    -framework AppKit \
    -framework WebKit \
    -o "$BIN_DIR/UltronApp" \
    $SOURCES

# 3. Assemble the app bundle.
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/Helpers"
cp "$BIN_DIR/UltronApp" "$APP/Contents/MacOS/UltronApp"
cp "$ROOT/apps/macos/UltronApp/Resources/Info.plist" "$APP/Contents/Info.plist"
cp "$ROOT/frontend/src-tauri/icons/icon.icns" "$APP/Contents/Resources/AppIcon.icns"

# 4. Bundle the Python backend (source + virtualenv).
rsync -a --delete \
    --exclude '__pycache__' \
    --exclude '*.pyc' \
    "$ROOT/src" "$APP/Contents/Resources/backend/"
rsync -a --delete "$ROOT/.venv" "$APP/Contents/Resources/backend/"

# The bundled venv must not point back at the Desktop workspace: another app
# on the machine may not have Desktop access, and an editable .pth path can
# stall the first import behind a TCC prompt. The bundled src is on PYTHONPATH.
rm -f "$APP/Contents/Resources/backend/.venv/lib/python3.13/site-packages/_editable_impl_openjarvis.pth"
rm -f "$APP/Contents/Resources/backend/.venv/lib/python3.13/site-packages/__editable___openjarvis"*

# 5. Bundle initial configuration.
cp "$ROOT/../.ultron-home/config.toml" "$APP/Contents/Resources/config.toml"
if [ -f "$ROOT/../.ultron-home/ultron-look.json" ]; then
    cp "$ROOT/../.ultron-home/ultron-look.json" "$APP/Contents/Resources/look.json"
fi
cp "$ROOT/LICENSE" "$APP/Contents/Resources/LICENSE"
cp "$ROOT/NOTICE" "$APP/Contents/Resources/NOTICE"

# 6. Bundle the native vision/mouse helper.
rsync -a --delete "$ROOT/../HandMouse/build/HandMouse.app" "$APP/Contents/Resources/Helpers/"

# 7. Sign the outer app. The nested helper keeps its existing signature so its
# camera/accessibility grants are not invalidated.
codesign --force --sign - "$APP"

echo "Built: $APP"
