#!/bin/sh
# ApkRun single-file release @VERSION@
# Run Android apps (APK, XAPK, APKM, APKS) in their own windows through Waydroid.
#
# This one file is the whole app: run it to start ApkRun. Other uses:
#   ./ApkRun-@VERSION@.run --install      add ApkRun to the app menu and open .apk files with it
#   ./ApkRun-@VERSION@.run --uninstall    take that out again (your apps and backups are kept)
#   ./ApkRun-@VERSION@.run --extract DIR  unpack the source files into DIR to read them
#   ./ApkRun-@VERSION@.run --version
#
# Needs Waydroid, python3 (3.11+) with PyGObject, GTK 4 and libadwaita 1.6 or newer.
# Below the script is a base64 tar.gz of apkrun.py, apkrun-helper, the icon and the GPL-3.0 LICENSE.
set -eu

VERSION=@VERSION@
PAYLOAD_SHA256=@PAYLOAD_SHA256@
PAYLOAD_ID=$(printf '%s' "$PAYLOAD_SHA256" | cut -c1-12)

SELF=$(readlink -f -- "$0")
DATA=${XDG_DATA_HOME:-$HOME/.local/share}
APPS=$DATA/apkrun/app
APPDIR=$APPS/$VERSION-$PAYLOAD_ID
BIN=$HOME/.local/bin/apkrun
DESKTOP=$DATA/applications/dev.apkrun.ApkRun.desktop
ICON=$DATA/icons/hicolor/scalable/apps/dev.apkrun.ApkRun.svg
MARKER="# ApkRun single-file release"

say() { printf '%s\n' "$*"; }

# Show an error in the terminal, or as a dialog when started from the app menu / file manager.
fail() {
    msg=$1
    say "ApkRun: $msg" >&2
    if [ ! -t 2 ]; then
        if command -v kdialog >/dev/null 2>&1; then kdialog --title ApkRun --error "$msg" || true
        elif command -v zenity >/dev/null 2>&1; then zenity --error --title=ApkRun --text="$msg" || true
        elif command -v notify-send >/dev/null 2>&1; then notify-send -i dialog-error ApkRun "$msg" || true
        fi
    fi
    exit 1
}

payload() { sed '1,/^__ARCHIVE_BELOW__$/d' "$SELF" | base64 -d; }

# Unpack once per release into ~/.local/share/apkrun/app/<version>-<id>. The root helper is
# run from there through pkexec, so it has to live in a real folder (root can't read FUSE
# mounts, which is why this isn't an AppImage).
unpack() {
    [ -f "$APPDIR/.complete" ] && return 0
    sum=$(payload 2>/dev/null | sha256sum | cut -d' ' -f1)
    [ "$sum" = "$PAYLOAD_SHA256" ] || fail "This file is damaged or only partly downloaded. Download ApkRun-$VERSION.run again."
    mkdir -p "$APPS"
    tmp=$(mktemp -d "$APPS/.unpack.XXXXXX")
    if ! payload | tar -xz -C "$tmp"; then
        rm -rf "$tmp"
        fail "Couldn't unpack ApkRun into $APPS."
    fi
    touch "$tmp/.complete"
    rm -rf "$APPDIR"
    mv -T "$tmp" "$APPDIR" 2>/dev/null || rm -rf "$tmp"   # another launch got there first
    for old in "$APPS"/*; do
        [ "$old" = "$APPDIR" ] || rm -rf "$old"
    done
}

install_hint() {
    ids=$( (. /etc/os-release && printf '%s %s' "${ID:-}" "${ID_LIKE:-}") 2>/dev/null || true)
    case " $ids " in
        *" arch "*) say "sudo pacman -S --needed python-gobject gtk4 libadwaita" ;;
        *" debian "* | *" ubuntu "*) say "sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1" ;;
        *" fedora "* | *" rhel "*) say "sudo dnf install python3-gobject gtk4 libadwaita" ;;
        *" suse "* | *" opensuse "*) say "sudo zypper install python3-gobject typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1" ;;
    esac
}

check_deps() {
    command -v python3 >/dev/null 2>&1 || problem="python3 isn't installed."
    if [ -z "${problem:-}" ]; then
        problem=$(python3 - 2>&1 <<'PY'
import sys
if sys.version_info < (3, 11):
    sys.exit(f"ApkRun needs Python 3.11 or newer; this system has {sys.version.split()[0]}.")
try:
    import gi
except ImportError:
    sys.exit("PyGObject (Python's GTK bindings) isn't installed.")
try:
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw
except (ImportError, ValueError):
    sys.exit("GTK 4 or libadwaita isn't installed.")
if (Adw.get_major_version(), Adw.get_minor_version()) < (1, 6):
    sys.exit(f"ApkRun needs libadwaita 1.6 or newer; this system has "
             f"{Adw.get_major_version()}.{Adw.get_minor_version()}.")
PY
        ) && return 0
    fi
    hint=$(install_hint)
    [ -n "$hint" ] && problem="$problem

Install what's missing with:
  $hint"
    fail "$problem"
}

refresh_desktop() {
    update-desktop-database "$DATA/applications" 2>/dev/null || true
    gtk-update-icon-cache -q -t "$DATA/icons/hicolor" 2>/dev/null || true
}

install_app() {
    unpack
    mkdir -p "$(dirname "$BIN")" "$(dirname "$DESKTOP")" "$(dirname "$ICON")"
    if [ "$SELF" != "$BIN" ]; then
        cp -- "$SELF" "$BIN.new"
        chmod 755 "$BIN.new"
        mv -f -- "$BIN.new" "$BIN"   # also replaces a symlink left by a source install
    fi
    install -m 644 "$APPDIR/icons/hicolor/scalable/apps/dev.apkrun.ApkRun.svg" "$ICON"
    cat > "$DESKTOP" <<DESK
[Desktop Entry]
Name=ApkRun
Comment=Run Android APKs in their own window
Exec="$BIN" %F
Icon=dev.apkrun.ApkRun
StartupWMClass=dev.apkrun.ApkRun
Terminal=false
Type=Application
Categories=System;Emulator;
MimeType=application/vnd.android.package-archive;
DESK
    refresh_desktop
    mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}"
    xdg-mime default dev.apkrun.ApkRun.desktop application/vnd.android.package-archive 2>/dev/null || true
    say "ApkRun $VERSION installed to $BIN."
    say "Start it from your app menu, by opening an .apk file, or by running: apkrun"
    case ":$PATH:" in
        *":$(dirname "$BIN"):"*) ;;
        *) say "(Note: $(dirname "$BIN") isn't on your PATH, so the 'apkrun' command needs its full path.)" ;;
    esac
    check_deps
}

uninstall_app() {
    systemctl --user stop apkrun-webcam 2>/dev/null || true
    rm -f -- "$DESKTOP" "$ICON"
    if [ -f "$BIN" ] && [ ! -L "$BIN" ] && head -n 2 "$BIN" | grep -qF "$MARKER"; then
        rm -f -- "$BIN"
    fi
    rm -rf -- "$APPS"
    refresh_desktop
    say "ApkRun removed from the app menu."
    say "Your apps' APKs, backups and settings are still in $DATA/apkrun; delete that folder to remove them too."
    say "Waydroid fixes switched on in ApkRun (CPU cache fix, webcam, ARM layer) stay until you switch them off there."
}

case "${1:-}" in
    --install) install_app; exit 0 ;;
    --uninstall) uninstall_app; exit 0 ;;
    --extract)
        [ -n "${2:-}" ] || fail "Usage: $0 --extract DIR"
        mkdir -p -- "$2"
        payload | tar -xz -C "$2"
        say "Source unpacked into $2"
        exit 0 ;;
    --version) say "ApkRun $VERSION ($PAYLOAD_ID)"; exit 0 ;;
    -h | --help) sed -n '2,12p' "$SELF" | sed 's/^# \{0,1\}//'; exit 0 ;;
esac

check_deps
unpack
exec python3 "$APPDIR/apkrun.py" "$@"
exit 0
__ARCHIVE_BELOW__
