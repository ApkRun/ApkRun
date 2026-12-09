#!/bin/bash
# Adds ApkRun to your app menu and makes it the handler for .apk files.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
chmod +x "$DIR/apkrun.py" "$DIR/apkrun-helper"
mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps
install -m 644 "$DIR/icons/hicolor/scalable/apps/dev.apkrun.ApkRun.svg" \
    ~/.local/share/icons/hicolor/scalable/apps/dev.apkrun.ApkRun.svg
ln -sf "$DIR/apkrun.py" ~/.local/bin/apkrun
cat > ~/.local/share/applications/dev.apkrun.ApkRun.desktop <<DESK
[Desktop Entry]
Name=ApkRun
Comment=Run Android APKs in their own window
Exec=$DIR/apkrun.py %F
Icon=dev.apkrun.ApkRun
StartupWMClass=dev.apkrun.ApkRun
Terminal=false
Type=Application
Categories=Utility;Emulator;
MimeType=application/vnd.android.package-archive;
DESK
update-desktop-database ~/.local/share/applications 2>/dev/null || true
gtk-update-icon-cache -q -t ~/.local/share/icons/hicolor 2>/dev/null || true
xdg-mime default dev.apkrun.ApkRun.desktop application/vnd.android.package-archive 2>/dev/null || true
echo "ApkRun installed. Launch it from your app menu or run: apkrun"
