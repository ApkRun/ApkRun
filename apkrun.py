#!/usr/bin/env python3
"""ApkRun - open an APK, run it in its own window via Waydroid, keep its data."""

import contextlib
import copy
import fcntl
import os
import json
import mimetypes
import platform
import re
import shlex
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import zipfile
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

APP_ID = "dev.apkrun.ApkRun"
HERE = Path(__file__).resolve().parent
HELPER = HERE / "apkrun-helper"
DATA_DIR = Path(GLib.get_user_data_dir()) / "apkrun"
APK_DIR = DATA_DIR / "apks"
BACKUP_DIR = DATA_DIR / "backups"
REGISTRY = DATA_DIR / "library.json"
TMP_DIR = DATA_DIR / "tmp"
SETTINGS_FILE = DATA_DIR / "settings.json"
LOG_DIR = DATA_DIR / "logs"
SHOT_DIR = DATA_DIR / "screenshots"
DEBUG_CMDS = {"on": False}  # print every external command to the terminal
WAYDROID_DATA = Path(GLib.get_user_data_dir()) / "waydroid" / "data"
PACKAGE_EXTS = (".apk", ".xapk", ".apkm", ".apks")
VERSION = "1.3"


# --------------------------------------------------------------------------
# Settings and themes
# --------------------------------------------------------------------------

DEFAULT_SETTINGS = {
    "color_scheme": "system",       # system | light | dark
    "accent": "default",            # key of ACCENTS
    "prefer_abi": "auto",           # auto | x86 | arm (which builds of split bundles to pick)
    "arm_layer": "auto",            # auto | libndk | libhoudini (ARM translation on x86 hosts)
    "multi_window": True,           # each Android app in its own desktop window
    "fake_touch": True,             # mouse clicks act as touches
    "stop_on_quit": False,          # stop Android when ApkRun closes
    "launch_after_install": True,
    "auto_backup": True,            # back up app data before restore / uninstall / reinstall
    "keep_backups": 5,              # per app and per kind; 0 keeps everything
    "show_log": False,
    "allow_blocked": False,         # install apps Play Protect / Android's old-app block would refuse
    "window_width": 720,
    "window_height": 620,
    # ---- developer options (shown when dev_mode is on) ----
    "dev_mode": False,
    "dev_install_downgrade": False,  # adb install -d
    "dev_install_grant": False,      # adb install -g
    "dev_install_test": False,       # adb install -t
    "dev_watch": False,              # reinstall when the source APK file changes
    "dev_watch_skip_backup": True,   # ...without a safety backup each time
    "dev_show_touches": False,
    "dev_pointer_location": False,
    "dev_no_animations": False,
    "dev_dont_keep": False,          # destroy activities as soon as the user leaves them
    "dev_density": 0,                # Android screen density in dpi, 0 = leave alone
    "dev_debug_cmds": False,
    "props": {},                     # persist.waydroid.<name> overrides; "" means unset
    "props_applied": {},             # what was last written to Waydroid
    "adb_applied": {},               # last applied value of each ADB_TOGGLES entry
    "density_applied": 0,
    "webcam": "off",                 # host camera fed to Android, or "off"
    "webcam_auto": True,             # automatic contrast and color for the webcam picture
}

# Waydroid properties documented at https://docs.waydro.id/usage/waydroid-prop-options
# (name: (title, subtitle)). All are booleans; "Default" unsets the property.
BOOL_PROPS = {
    "suspend": ("Let Android sleep when idle", "Freezes the container when no app is open"),
    "uevent": ("Direct hotplug device access", "Lets Android see hotplugged devices directly"),
    "reverse_scrolling": ("Reverse scrolling", "Inverts the scroll direction"),
    "invert_colors": ("Swap RGBA and BGRA", "Try this if colors look wrong (red and blue swapped)"),
    "cursor_on_subsurface": ("Cursor on a subsurface", "Fixes a missing or misplaced cursor on some compositors"),
    "cursor_force_shm": ("Cursor always uses shared memory", "Another cursor rendering workaround"),
    "no_background_subsurface": ("No black background surface", "Stops submitting the black backdrop"),
    "use_subsurface": ("Submit overlays as subsurfaces", "Instead of letting Android compose the stack"),
    "no_presentation": ("Disable wp_presentation", "Workaround for compositor timing problems"),
}
INT_PROPS = {
    "width": "Android screen width",
    "height": "Android screen height",
    "width_padding": "Width padding",
    "height_padding": "Height padding",
}
PROP_NAME_RE = re.compile(r"^[a-z0-9_.]{1,60}$")
PROP_VALUE_RE = re.compile(r"^[A-Za-z0-9_.,:*/-]{0,91}$")

# adb "settings put" toggles: key: (title, subtitle, [(namespace, name)], on value, off value)
ADB_TOGGLES = {
    "dev_show_touches": ("Show touches", "Draws a dot where the pointer touches the screen",
                         [("system", "show_touches")], "1", "0"),
    "dev_pointer_location": ("Pointer location overlay", "Shows coordinates at the top of the screen",
                             [("system", "pointer_location")], "1", "0"),
    "dev_no_animations": ("Turn off animations", "Window, transition and animator scales set to 0",
                          [("global", "window_animation_scale"),
                           ("global", "transition_animation_scale"),
                           ("global", "animator_duration_scale")], "0", "1"),
    "dev_dont_keep": ("Don't keep activities", "Destroys each screen as soon as you leave it",
                      [("global", "always_finish_activities")], "1", "0"),
}

# Not shown on the developer page; has its own switch under Preferences > Android.
# Turns off the package verifier (Play Protect's scan of side-loaded apps).
BLOCKED_TOGGLE = {
    "allow_blocked": ("Allow blocked apps", "",
                      [("global", "verifier_verify_adb_installs"), ("global", "package_verifier_enable")],
                      "0", "1"),
}
ALL_ADB_TOGGLES = {**ADB_TOGGLES, **BLOCKED_TOGGLE}

# key: (label, accent background, accent text in dark mode, text on accent)
ACCENTS = {
    "default": ("System default", None, None, None),
    "blue": ("Blue", "#3584e4", "#78aeed", "#ffffff"),
    "teal": ("Teal", "#2190a4", "#5bc8d8", "#ffffff"),
    "green": ("Green", "#3a944a", "#6fd183", "#ffffff"),
    "yellow": ("Yellow", "#e5a50a", "#f5c211", "#241f31"),
    "orange": ("Orange", "#ed5b00", "#ff9a4d", "#ffffff"),
    "red": ("Red", "#e62d42", "#ff7b83", "#ffffff"),
    "pink": ("Pink", "#d56199", "#f08bbb", "#ffffff"),
    "purple": ("Purple", "#9141ac", "#c595dc", "#ffffff"),
    "slate": ("Slate", "#6f8396", "#a3b5c4", "#ffffff"),
}


class Settings:
    """Small JSON-backed settings store; unknown or wrongly typed values are ignored."""

    def __init__(self):
        self.values = copy.deepcopy(DEFAULT_SETTINGS)
        try:
            data = json.loads(SETTINGS_FILE.read_text())
        except (OSError, json.JSONDecodeError):
            data = {}
        if isinstance(data, dict):
            for key, val in data.items():
                if key in DEFAULT_SETTINGS and type(val) is type(DEFAULT_SETTINGS[key]):
                    self.values[key] = val

    def __getitem__(self, key):
        return self.values[key]

    def set(self, key, val):
        self.values[key] = val
        self.save()

    def save(self):
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = SETTINGS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.values, indent=2))
            tmp.replace(SETTINGS_FILE)
        except OSError:
            pass


class Theme:
    """Applies the color scheme and accent color to the whole application."""
    provider = None
    settings = None

    @staticmethod
    def swatch_css():
        rules = [".accent-swatch { min-width: 26px; min-height: 26px; padding: 0; "
                 "border-radius: 99px; border: none; }",
                 ".accent-swatch:checked { box-shadow: 0 0 0 3px alpha(currentColor, 0.55); }",
                 ".swatch-default { background: #9a9996; }"]
        for key, (_label, bg, _dark, _fg) in ACCENTS.items():
            if bg:
                rules.append(f".swatch-{key} {{ background: {bg}; }}")
        return "\n".join(rules)

    @classmethod
    def css(cls):
        css = cls.swatch_css()
        _label, bg, dark_text, fg = ACCENTS.get(cls.settings["accent"], ACCENTS["default"])
        if bg:
            text = dark_text if Adw.StyleManager.get_default().get_dark() else bg
            css += (f"\n@define-color accent_bg_color {bg};\n"
                    f"@define-color accent_color {text};\n"
                    f"@define-color accent_fg_color {fg};\n"
                    f":root {{ --accent-bg-color: {bg}; --accent-color: {text}; "
                    f"--accent-fg-color: {fg}; }}\n")
        return css

    @classmethod
    def apply(cls, settings):
        cls.settings = settings
        style = Adw.StyleManager.get_default()
        style.set_color_scheme({
            "light": Adw.ColorScheme.FORCE_LIGHT,
            "dark": Adw.ColorScheme.FORCE_DARK,
        }.get(settings["color_scheme"], Adw.ColorScheme.DEFAULT))
        if cls.provider is None:
            cls.provider = Gtk.CssProvider()
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), cls.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            # The accent text color differs between light and dark, so follow the scheme.
            style.connect("notify::dark", lambda *_: cls.provider.load_from_string(cls.css()))
        cls.provider.load_from_string(cls.css())


# --------------------------------------------------------------------------
# APK inspection: read the package name from the binary AndroidManifest.xml
# --------------------------------------------------------------------------

def _read_string_pool(buf, off):
    _, header_size, _ = struct.unpack_from("<HHI", buf, off)
    count, _, flags, strings_start, _ = struct.unpack_from("<IIIII", buf, off + 8)
    utf8 = bool(flags & 0x100)
    offsets = struct.unpack_from(f"<{count}I", buf, off + header_size)
    base = off + strings_start
    out = []
    for o in offsets:
        p = base + o
        if utf8:
            # utf-16 length, then utf-8 byte length (each 1 or 2 bytes)
            p += 2 if buf[p] & 0x80 else 1
            n = buf[p]
            if n & 0x80:
                n = ((n & 0x7F) << 8) | buf[p + 1]
                p += 2
            else:
                p += 1
            out.append(buf[p:p + n].decode("utf-8", "replace"))
        else:
            n = struct.unpack_from("<H", buf, p)[0]
            p += 2
            if n & 0x8000:
                n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", buf, p)[0]
                p += 2
            out.append(buf[p:p + n * 2].decode("utf-16-le", "replace"))
    return out


def apk_package_name(apk_path):
    """Return the package name of an APK, or None if it can't be read."""
    try:
        with zipfile.ZipFile(apk_path) as z:
            buf = z.read("AndroidManifest.xml")
        strings = []
        off = 8
        while off < len(buf):
            ctype, _, csize = struct.unpack_from("<HHI", buf, off)
            if ctype == 0x0001:  # string pool
                strings = _read_string_pool(buf, off)
            elif ctype == 0x0102:  # start element
                name_idx = struct.unpack_from("<I", buf, off + 20)[0]
                attr_start, attr_size, attr_count = struct.unpack_from("<HHH", buf, off + 24)
                if strings[name_idx] == "manifest":
                    a = off + 16 + attr_start
                    for i in range(attr_count):
                        _, aname, raw = struct.unpack_from("<III", buf, a + i * attr_size)
                        if strings[aname] == "package" and raw != 0xFFFFFFFF:
                            return strings[raw]
                    return None
            if csize == 0:
                break
            off += csize
    except (zipfile.BadZipFile, KeyError, struct.error, IndexError, OSError):
        pass
    return None


class BundleError(Exception):
    pass


ABI_SPLITS = ("arm64_v8a", "armeabi_v7a", "armeabi", "x86_64", "x86", "mips", "mips64")


def _split_abi(name):
    """'config.arm64_v8a.apk' -> 'arm64_v8a'; None if the split isn't ABI-specific."""
    stem = name.removesuffix(".apk").lower()
    for abi in ABI_SPLITS:
        if stem.endswith("." + abi) or stem.endswith("_" + abi) or stem == abi:
            return abi
    return None


def order_abis(device_abis, prefer):
    """Reorder the device's ABIs so the preferred family comes first (stable otherwise)."""
    if prefer == "arm":
        return sorted(device_abis, key=lambda a: "arm" not in a)
    if prefer == "x86":
        return sorted(device_abis, key=lambda a: "x86" not in a)
    return list(device_abis)


def pick_splits(apks, device_abis):
    """Keep every non-ABI split, plus the ABI splits for the best ABI the device supports."""
    by_abi = {}
    common = []
    for a in apks:
        abi = _split_abi(a.name)
        (by_abi.setdefault(abi, []) if abi else common).append(a)
    for abi in device_abis:
        if abi.replace("-", "_") in by_abi:
            return common + by_abi[abi.replace("-", "_")]
    return common + [a for group in by_abi.values() for a in group]


def unpack_package(path, dest):
    """Unpack an .apk/.xapk/.apkm/.apks into dest.

    Returns (package_name, [apk files], obb_dir or None).
    """
    if path.suffix.lower() == ".apk":
        return apk_package_name(path), [path], None
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise BundleError("This file isn't a readable bundle. Newer APKMirror .apkm files are "
                          "encrypted and only open in APKMirror's own installer.")
    with z:
        infos = z.infolist()
        if any(i.flag_bits & 0x1 for i in infos):
            raise BundleError("This bundle is encrypted, so it can't be installed here.")

        meta = {}
        for name in ("manifest.json", "info.json", "meta.sai_v2.json"):
            if name in z.namelist():
                try:
                    meta = json.loads(z.read(name))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    pass
                break
        pkg = meta.get("package_name") or meta.get("pname") or meta.get("package")

        apks, obb_dir = [], None
        dest.mkdir(parents=True, exist_ok=True)
        for info in infos:
            if info.is_dir():
                continue
            # Only take basenames so a crafted bundle can't write outside dest.
            base = Path(info.filename).name
            if not base or base.startswith("."):
                continue
            if base.lower().endswith(".apk"):
                out = dest / base
                apks.append(out)
            elif base.lower().endswith(".obb") and info.filename.lower().startswith("android/obb/"):
                obb_dir = dest / "obb"
                obb_dir.mkdir(exist_ok=True)
                out = obb_dir / base
            else:
                continue
            with z.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)

    if not apks:
        raise BundleError("No APK files were found inside this bundle.")
    # Put the base APK first (split names start with "config." or "split_").
    def is_split(a):
        n = a.name.lower()
        return n.startswith(("config.", "split_", "split.")) or _split_abi(n) is not None
    apks.sort(key=lambda a: (is_split(a), a.name))
    if not pkg:
        for a in apks:
            if (pkg := apk_package_name(a)):
                break
    return pkg, apks, obb_dir


# --------------------------------------------------------------------------
# Waydroid wrapper
# --------------------------------------------------------------------------

def run(cmd, timeout=120):
    if DEBUG_CMDS["on"]:
        print("+", " ".join(map(str, cmd)), file=sys.stderr)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


class Waydroid:
    @staticmethod
    def installed():
        return shutil.which("waydroid") is not None

    @staticmethod
    def initialized():
        # waydroid.cfg is written even when `waydroid init` fails, so look for the image itself.
        images = "/var/lib/waydroid/images"
        try:
            for line in Path("/var/lib/waydroid/waydroid.cfg").read_text().splitlines():
                if line.startswith("images_path"):
                    images = line.split("=", 1)[1].strip()
        except OSError:
            return False
        return Path(images, "system.img").exists()

    @staticmethod
    def status():
        try:
            out = run(["waydroid", "status"], timeout=15).stdout
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return {}
        info = {}
        for line in out.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                info[k.strip().lower()] = v.strip()
        return info

    @classmethod
    def session_running(cls):
        return cls.status().get("session") == "RUNNING"

    @staticmethod
    def has_google_play():
        try:
            return Path("/etc/waydroid-extra/images/.apkrun-variant").read_text().strip() == "GAPPS"
        except OSError:
            pass
        try:
            return "GAPPS" in Path("/var/lib/waydroid/waydroid.cfg").read_text()
        except OSError:
            return False

    @classmethod
    def no_network(cls):
        """True when the session runs but the container never got an IP from the host."""
        st = cls.status()
        return st.get("session") == "RUNNING" and st.get("ip address") in ("UNKNOWN", "")

    @staticmethod
    def container_running():
        try:
            r = run(["systemctl", "is-active", "waydroid-container.service"], timeout=10)
            return r.stdout.strip() == "active"
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return False

    @classmethod
    def start_session(cls, log):
        if cls.session_running():
            return True
        log("Starting Android session…")
        subprocess.Popen(
            ["waydroid", "session", "start"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(90):
            time.sleep(1)
            if cls.session_running():
                # Give Android a moment to finish booting its package manager.
                cls.wait_boot(log)
                return True
        log("Android session did not start within 90 seconds.")
        return False

    @staticmethod
    def wait_boot(log):
        for _ in range(60):
            try:
                r = run(["waydroid", "prop", "get", "sys.boot_completed"], timeout=10)
                if r.stdout.strip() == "1":
                    return
            except subprocess.TimeoutExpired:
                pass
            time.sleep(1)
        log("Android is taking a long time to boot; continuing anyway.")

    @classmethod
    def ensure_multiwindow(cls, log, want=True):
        """Each app gets its own desktop window instead of one big Android screen."""
        r = run(["waydroid", "prop", "get", "persist.waydroid.multi_windows"], timeout=15)
        if (r.stdout.strip() == "true") == want:
            return
        log(("Enabling" if want else "Disabling") + " per-app windows (restarting Android once)…")
        run(["waydroid", "prop", "set", "persist.waydroid.multi_windows",
             "true" if want else "false"], timeout=15)
        cls.stop_session()
        time.sleep(2)
        cls.start_session(log)

    @staticmethod
    def image_arch():
        """CPU architecture of the Android image: x86_64, x86, arm64 or arm."""
        try:
            for line in Path("/var/lib/waydroid/waydroid.cfg").read_text().splitlines():
                if line.startswith("arch"):
                    return line.split("=", 1)[1].strip()
        except OSError:
            pass
        return {"x86_64": "x86_64", "aarch64": "arm64", "arm64": "arm64"}.get(
            platform.machine(), platform.machine())

    @classmethod
    def host_is_x86(cls):
        return cls.image_arch().startswith("x86")

    @staticmethod
    def cpu_translation_default():
        """libndk suits AMD CPUs, libhoudini suits Intel ones; libndk is the safer guess."""
        try:
            info = Path("/proc/cpuinfo").read_text()
        except OSError:
            return "libndk"
        return "libhoudini" if "GenuineIntel" in info else "libndk"

    @staticmethod
    def arm_translation_installed():
        """Name of the ARM translation layer Android uses, or None.

        Files of a removed layer can stay in the overlay after switching, so the active
        native-bridge property decides; the file scan is only a fallback."""
        bridges = {"libndk_translation.so": "libndk", "libhoudini.so": "libhoudini"}
        for prop_file in ("/var/lib/waydroid/waydroid.cfg", "/var/lib/waydroid/waydroid_base.prop"):
            try:
                text = Path(prop_file).read_text()
            except OSError:
                continue
            m = re.search(r"^ro\.dalvik\.vm\.native\.bridge\s*=\s*(\S*)", text, re.M)
            if m:
                return bridges.get(m.group(1))
        root = Path("/var/lib/waydroid/overlay")
        for layer, lib in (("libndk", "libndk_translation.so"), ("libhoudini", "libhoudini.so")):
            try:
                if next(root.rglob(lib), None):
                    return layer
            except OSError:
                pass
        return None

    CACHE_FIX_FILES = ("/var/lib/waydroid/overlay/system/etc/init/apkrun-hide-cpu-cache.rc",
                       "/var/lib/waydroid/overlay/system/etc/init/hide-cpu-cache.rc")

    @classmethod
    def cpu_cache_fix_installed(cls):
        """Whether Android hides the host CPU's cache info from apps (see apkrun-helper)."""
        return any(Path(f).exists() for f in cls.CACHE_FIX_FILES)

    @staticmethod
    def stop_session():
        run(["waydroid", "session", "stop"], timeout=60)

    @staticmethod
    def display_crashed(serial):
        """True when SurfaceFlinger died and came back on its own after system_server started.
        Android then keeps talking to the dead one: apps "open" with no window and Settings
        pages fail with DEAD_OBJECT until Android restarts. In a healthy boot SurfaceFlinger
        starts before system_server, so a younger SurfaceFlinger means it was restarted."""
        try:
            r = run(["adb", "-s", serial, "shell",
                     'cut -d" " -f22 /proc/$(pidof surfaceflinger)/stat '
                     '/proc/$(pidof system_server)/stat'], timeout=15)
        except subprocess.TimeoutExpired:
            return False
        ticks = r.stdout.split()
        if len(ticks) != 2 or not all(t.isdigit() for t in ticks):
            return False
        return int(ticks[0]) > int(ticks[1])

    @staticmethod
    def install(apk):
        return run(["waydroid", "app", "install", str(apk)], timeout=600)

    @classmethod
    def ensure_fake_touch(cls, pkg, log):
        """Make mouse clicks arrive as touches; many apps ignore real mouse clicks."""
        r = run(["waydroid", "prop", "get", "persist.waydroid.fake_touch"], timeout=15)
        pkgs = [p for p in r.stdout.strip().split(",") if p]
        if pkg in pkgs or "*" in pkgs:
            return
        pkgs.append(pkg)
        run(["waydroid", "prop", "set", "persist.waydroid.fake_touch", ",".join(pkgs)], timeout=15)
        log("Mouse clicks will act as touches in this app (restarting Android once)…")
        cls.stop_session()
        time.sleep(2)
        cls.start_session(log)

    @staticmethod
    def device_abis():
        r = run(["waydroid", "prop", "get", "ro.product.cpu.abilist"], timeout=15)
        fallback = ["arm64-v8a", "armeabi-v7a"] if not Waydroid.host_is_x86() else ["x86_64", "x86"]
        return [a for a in r.stdout.strip().split(",") if a] or fallback

    @staticmethod
    def unfreeze():
        """Waydroid freezes Android when no app window is open, which hangs adb and installs."""
        try:
            run(["gdbus", "call", "--system", "--dest", "id.waydro.Container",
                 "--object-path", "/ContainerManager",
                 "--method", "id.waydro.ContainerManager.Unfreeze"], timeout=20)
        except (subprocess.TimeoutExpired, FileNotFoundError):
            pass

    @classmethod
    @contextlib.contextmanager
    def kept_awake(cls):
        """Keep Android unfrozen for the duration of a long operation."""
        stop = threading.Event()

        def loop():
            while not stop.wait(5):
                cls.unfreeze()
        cls.unfreeze()
        t = threading.Thread(target=loop, daemon=True)
        t.start()
        try:
            yield
        finally:
            stop.set()

    adb_problem = ""  # why the last adb_serial() call failed, in words the user can act on

    @classmethod
    def adb_serial(cls):
        """Connect adb to the Waydroid container; return its serial or None.

        When it returns None, adb_problem says why."""
        cls.adb_problem = ""
        if not shutil.which("adb"):
            cls.adb_problem = ("adb isn't installed or isn't on ApkRun's PATH "
                               "(Arch: sudo pacman -S android-tools).")
            return None
        cls.unfreeze()
        st = cls.status()
        if st.get("session") != "RUNNING":
            cls.adb_problem = "Android isn't running. Launch an app first, then try again."
            return None
        ip = st.get("ip address", "")
        if not ip or ip == "UNKNOWN":
            cls.adb_problem = ("Android has no network address, so adb can't reach it. A firewall "
                               "(ufw) is the usual cause; use the Fix button at the top of the window.")
            return None
        serial = f"{ip}:5555"
        state, said = "", ""
        try:
            for _ in range(3):  # right after connecting, a device can show as offline for a moment
                c = run(["adb", "connect", serial], timeout=20)
                said = (c.stdout + c.stderr).strip()
                r = run(["adb", "-s", serial, "get-state"], timeout=10)
                state = (r.stdout + r.stderr).strip()
                if r.stdout.strip() == "device" or "unauthorized" in state:
                    break
                time.sleep(1.5)
        except subprocess.TimeoutExpired:
            cls.adb_problem = "adb timed out while talking to Android."
            return None
        if state.strip() == "device":
            return serial
        if "unauthorized" in state:
            cls.adb_problem = ("Android is waiting for you to allow this computer for USB debugging. "
                               "Open \"Show full Android screen\" from the menu, tap Allow (tick "
                               "\"Always allow\"), then try again.")
        else:
            cls.adb_problem = f"adb couldn't connect to {serial}: {state or said or 'no answer'}"
        return None

    @staticmethod
    def adb_install(serial, apk, flags=()):
        return run(["adb", "-s", serial, "install", "-r", *flags, str(apk)], timeout=900)

    @staticmethod
    def adb_install_multiple(serial, apks, flags=()):
        return run(["adb", "-s", serial, "install-multiple", "-r", *flags, *map(str, apks)],
                   timeout=900)

    @staticmethod
    def sdk_version(serial=None):
        """Android API level of the running image (34 is Android 14), 0 if unknown."""
        try:
            if serial:
                out = run(["adb", "-s", serial, "shell", "getprop", "ro.build.version.sdk"],
                          timeout=15).stdout
            else:
                out = run(["waydroid", "prop", "get", "ro.build.version.sdk"], timeout=15).stdout
            return int(out.strip())
        except (ValueError, subprocess.TimeoutExpired):
            return 0

    @staticmethod
    def set_prop(name, value):
        return run(["waydroid", "prop", "set", name, value], timeout=15)

    @staticmethod
    def adb_ip():
        return Waydroid.status().get("ip address", "")

    @staticmethod
    def adb_push_obb(serial, pkg, obb_dir):
        target = f"/sdcard/Android/obb/{pkg}"
        run(["adb", "-s", serial, "shell", "mkdir", "-p", target], timeout=20)
        for f in sorted(obb_dir.iterdir()):
            r = run(["adb", "-s", serial, "push", str(f), f"{target}/{f.name}"], timeout=1800)
            if r.returncode != 0:
                return r
        return r

    @staticmethod
    def adb_list_dir(serial, folder):
        """Names in a folder of Android's shared storage, creating it if needed."""
        r = run(["adb", "-s", serial, "shell", f"mkdir -p '{folder}' && ls -1A '{folder}'"],
                timeout=30)
        return set(r.stdout.splitlines()) if r.returncode == 0 else set()

    @staticmethod
    def adb_push(serial, local, remote):
        return run(["adb", "-s", serial, "push", str(local), remote], timeout=3600)

    @staticmethod
    def adb_scan(serial, remote):
        """Have Android's media service index a file that adb copied into shared storage.
        Until then it stays "pending", which hides it from the gallery and file pickers."""
        path = "/storage/emulated/0/" + remote.removeprefix("/sdcard/")
        r = run(["adb", "-s", serial, "shell", "content call --uri content://media/external/file "
                 "--method scan_file --arg " + shlex.quote(path)], timeout=120)
        if r.returncode != 0 or re.search(r"Exception|Error", r.stdout + r.stderr):
            # Older way; asynchronous, but works where the call above doesn't.
            r = run(["adb", "-s", serial, "shell", "am broadcast -a "
                     "android.intent.action.MEDIA_SCANNER_SCAN_FILE -d "
                     + shlex.quote("file://" + urllib.parse.quote(path))], timeout=60)
        return r

    @staticmethod
    def remove(pkg):
        return run(["waydroid", "app", "remove", pkg], timeout=120)

    @staticmethod
    def launch(pkg):
        return run(["waydroid", "app", "launch", pkg], timeout=60)

    @staticmethod
    def show_full_ui():
        subprocess.Popen(["waydroid", "show-full-ui"], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)

    @staticmethod
    def list_apps():
        """Return {package: label} for apps installed inside Waydroid."""
        out = run(["waydroid", "app", "list"], timeout=60).stdout
        apps, name = {}, None
        for line in out.splitlines():
            if line.startswith("Name:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("packageName:"):
                apps[line.split(":", 1)[1].strip()] = name
        return apps


# Android's own Settings pages, for the "Android settings" menu. Each opens in its own window.
ANDROID_SETTINGS = [
    (None, [("All settings", "android.settings.SETTINGS")]),
    ("Network", [
        ("Network & internet", "android.settings.WIRELESS_SETTINGS"),
        ("Wi-Fi", "android.settings.WIFI_SETTINGS"),
        ("VPN", "android.settings.VPN_SETTINGS"),
        ("Data usage", "android.settings.DATA_USAGE_SETTINGS"),
        ("Connected devices", "android.settings.BLUETOOTH_SETTINGS"),
    ]),
    ("Apps", [
        ("Apps", "android.settings.APPLICATION_SETTINGS"),
        ("Default apps", "android.settings.MANAGE_DEFAULT_APPS_SETTINGS"),
        ("Notifications", "android.settings.NOTIFICATION_SETTINGS"),
        ("App notifications", "android.settings.ALL_APPS_NOTIFICATION_SETTINGS"),
        ("Permission manager", "android.intent.action.MANAGE_PERMISSIONS"),
        ("Usage access", "android.settings.USAGE_ACCESS_SETTINGS"),
    ]),
    ("Device", [
        ("Display", "android.settings.DISPLAY_SETTINGS"),
        ("Dark theme", "android.settings.DARK_THEME_SETTINGS"),
        ("Night Light", "android.settings.NIGHT_DISPLAY_SETTINGS"),
        ("Sound & vibration", "android.settings.SOUND_SETTINGS"),
        ("Do Not Disturb", "android.settings.ZEN_MODE_SETTINGS"),
        ("Battery", "android.intent.action.POWER_USAGE_SUMMARY"),
        ("Storage", "android.settings.INTERNAL_STORAGE_SETTINGS"),
    ]),
    ("Privacy & security", [
        ("Security", "android.settings.SECURITY_SETTINGS"),
        ("Privacy", "android.settings.PRIVACY_SETTINGS"),
        ("Location", "android.settings.LOCATION_SOURCE_SETTINGS"),
        ("Accounts", "android.settings.SYNC_SETTINGS"),
    ]),
    ("System", [
        ("Languages", "android.settings.LOCALE_SETTINGS"),
        ("Keyboards", "android.settings.INPUT_METHOD_SETTINGS"),
        ("Date & time", "android.settings.DATE_SETTINGS"),
        ("Accessibility", "android.settings.ACCESSIBILITY_SETTINGS"),
        ("Users", "android.settings.USER_SETTINGS"),
        ("Developer options", "android.settings.APPLICATION_DEVELOPMENT_SETTINGS"),
        ("About Android", "android.settings.DEVICE_INFO_SETTINGS"),
    ]),
]

# --------------------------------------------------------------------------
# Webcam: feed a host camera to Android through a v4l2loopback device
# --------------------------------------------------------------------------

class Webcam:
    """Android's camera HAL in Waydroid (the AOSP external/USB one) only takes MJPEG
    cameras and only sees devices that are ready when Android boots. So ApkRun runs
    ffmpeg as a user service that converts the chosen webcam to MJPEG and writes it into
    a v4l2loopback device, which Waydroid passes into Android, and starts it before
    Android. The HAL also needs `apkrun-helper camera-fix` once (see there)."""

    UNIT = "apkrun-webcam"
    QUERYCAP, ENUM_FMT, ENUM_FRAMESIZES = 0x80685600, 0xC0405602, 0xC02C564A
    CAP_VIDEO_CAPTURE, CAP_META_CAPTURE = 0x1, 0x00800000
    PREFERRED = {b"MJPG": "mjpeg", b"YUYV": "yuyv422"}   # input formats, best first
    MAX_SIZE = (1280, 720)
    FIX_FILES = ("/var/lib/waydroid/overlay/vendor/lib/camera.device@3.4-external-impl.so",
                 "/var/lib/waydroid/overlay/vendor/etc/external_camera_config.xml")

    @classmethod
    def _ioctl(cls, path, req, buf):
        fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd, req, buf)
            return buf
        finally:
            os.close(fd)

    @classmethod
    def info(cls, path):
        """(driver, card, device_caps) for a V4L2 node, or None."""
        try:
            b = cls._ioctl(path, cls.QUERYCAP, bytearray(104))
        except OSError:
            return None
        text = lambda raw: raw.split(b"\0", 1)[0].decode(errors="replace")
        caps, dev_caps = struct.unpack_from("<II", b, 84)
        return text(b[0:16]), text(b[16:48]), dev_caps or caps

    @classmethod
    def formats(cls, path, buf_type=1):
        out = []
        for i in range(32):
            b = bytearray(struct.pack("<III", i, buf_type, 0) + bytes(52))
            try:
                cls._ioctl(path, cls.ENUM_FMT, b)
            except OSError:
                break
            out.append(bytes(b[44:48]))
        return out

    @classmethod
    def sizes(cls, path, fourcc):
        out = []
        for i in range(64):
            b = bytearray(struct.pack("<II", i, struct.unpack("<I", fourcc)[0]) + bytes(36))
            try:
                cls._ioctl(path, cls.ENUM_FRAMESIZES, b)
            except OSError:
                break
            kind = struct.unpack_from("<I", b, 8)[0]
            if kind == 1:                         # discrete
                out.append(struct.unpack_from("<II", b, 12))
            else:                                 # stepwise/continuous: min_w,max_w,_,min_h,max_h
                _mw, max_w, _sw, _mh, max_h = struct.unpack_from("<5I", b, 12)
                out.append((min(max_w, cls.MAX_SIZE[0]), min(max_h, cls.MAX_SIZE[1])))
                break
        return out

    @staticmethod
    def _nodes():
        return sorted(Path("/dev").glob("video[0-9]*"), key=lambda p: int(p.name[5:]))

    @classmethod
    def cameras(cls):
        """[(stable path, label)] of real capture devices, loopbacks excluded."""
        by_id = {}
        for link in Path("/dev/v4l/by-id").glob("*"):
            with contextlib.suppress(OSError):
                by_id.setdefault(str(link.resolve()), str(link))
        out = []
        for node in cls._nodes():
            meta = cls.info(str(node))
            if not meta or meta[0] == "v4l2 loopback":
                continue
            driver, card, caps = meta
            if not caps & cls.CAP_VIDEO_CAPTURE or caps & cls.CAP_META_CAPTURE:
                continue
            out.append((by_id.get(str(node), str(node)), f"{card} ({node.name})"))
        return out

    @classmethod
    def loopback(cls):
        for node in cls._nodes():
            meta = cls.info(str(node))
            if meta and meta[0] == "v4l2 loopback":
                return str(node)
        return None

    @classmethod
    def fix_installed(cls):
        return all(Path(f).exists() for f in cls.FIX_FILES)

    # Picture adjustment: histeq spreads the brightness over the full range for each frame
    # (dark rooms get brighter, flat scenes get contrast) and vibrance lifts dull colors.
    # Both are always in the chain and switched with their timeline "enable" option, so
    # set_auto() can turn them on and off live without restarting the feed.
    AUTO_FILTERS = ("histeq@auto", "vibrance@autocolor")

    @classmethod
    def ffmpeg_cmd(cls, src, loop, auto=True):
        """Webcam -> MJPEG -> loopback. Re-encoding keeps it standard JPEG (some webcams'
        own MJPEG has no Huffman tables, which Android can't decode)."""
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-f", "v4l2"]
        have = cls.formats(src)
        fourcc = next((f for f in cls.PREFERRED if f in have), None)
        if fourcc:
            cmd += ["-input_format", cls.PREFERRED[fourcc]]
            fits = [s for s in cls.sizes(src, fourcc)
                    if s[0] <= cls.MAX_SIZE[0] and s[1] <= cls.MAX_SIZE[1]]
            if fits:
                w, h = max(fits, key=lambda s: s[0] * s[1])
                cmd += ["-video_size", f"{w}x{h}"]
        on = int(bool(auto))
        vf = (f"format=rgb24,histeq@auto=strength=0.25:antibanding=weak:enable={on},"
              f"format=gbrp,vibrance@autocolor=intensity=0.5:enable={on},format=yuvj420p")
        cmd += ["-framerate", "30", "-i", src, "-vf", vf,
                "-c:v", "mjpeg", "-q:v", "4", "-f", "v4l2", loop]
        return cmd

    @staticmethod
    def auto_wanted():
        """The "Auto adjust picture" setting, read from disk (the feed runs as its own process)."""
        try:
            return json.loads(SETTINGS_FILE.read_text()).get("webcam_auto", True) is not False
        except (OSError, ValueError, AttributeError):
            return True

    @classmethod
    def set_auto(cls, proc, on):
        """Switch the adjustment of a running feed through ffmpeg's command prompt on stdin
        ("C<filter> -1 enable 1" sends a command to that filter right away)."""
        with contextlib.suppress(OSError, ValueError):
            for name in cls.AUTO_FILTERS:
                proc.stdin.write(f"C{name} -1 enable {int(on)}\n")
            proc.stdin.flush()

    @classmethod
    def running(cls):
        try:
            r = run(["systemctl", "--user", "is-active", cls.UNIT], timeout=10)
            return r.stdout.strip() in ("active", "activating")
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return False

    @classmethod
    def start(cls, src, log):
        """Start the feed service. Returns True once the loopback offers MJPEG."""
        loop = cls.loopback()
        if not loop:
            log("Webcam: no v4l2loopback device. Install v4l2loopback and load it "
                "(for example: modprobe v4l2loopback exclusive_caps=1).")
            return False
        if not shutil.which("ffmpeg"):
            log("Webcam: ffmpeg is needed; install the ffmpeg package.")
            return False
        if not Path(src).exists():
            log(f"Webcam: {src} isn't connected.")
            return False
        if not cls.running():
            cmd = [sys.executable, str(Path(__file__).resolve()), "--webcam-feed", src, loop]
            log(f"Webcam: feeding {src} to Android through {loop}")
            if shutil.which("systemd-run"):
                run(["systemctl", "--user", "reset-failed", cls.UNIT], timeout=10)
                r = run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={cls.UNIT}",
                         *cmd], timeout=20)
                if r.returncode != 0:
                    log("Webcam: " + (r.stderr or r.stdout).strip())
                    return False
            else:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        for _ in range(40):
            if b"MJPG" in cls.formats(loop):
                return True
            time.sleep(0.25)
        log(f"Webcam: {loop} didn't start; see: journalctl --user -u {cls.UNIT}")
        return False

    @classmethod
    def stop(cls):
        with contextlib.suppress(subprocess.TimeoutExpired, FileNotFoundError):
            run(["systemctl", "--user", "stop", cls.UNIT], timeout=15)

    @staticmethod
    def feed_main(src, loop):
        """`apkrun.py --webcam-feed SRC LOOP`: run ffmpeg while Android runs. Exits when
        Android has been stopped for ~20 s (restarts are quicker than that), or never
        started within 3 minutes, so the webcam light doesn't stay on for nothing. Checks
        the auto adjust setting every second and switches it live."""
        auto = Webcam.auto_wanted()
        proc = subprocess.Popen(Webcam.ffmpeg_cmd(src, loop, auto), stdin=subprocess.PIPE,
                                text=True)
        started, seen, down, tick = time.time(), False, 0, 0
        try:
            while proc.poll() is None:
                time.sleep(1)
                tick += 1
                want = Webcam.auto_wanted()
                if want != auto:
                    auto = want
                    Webcam.set_auto(proc, auto)
                if tick % 5:
                    continue
                if Waydroid.session_running():
                    seen, down = True, 0
                else:
                    down += 1
                    if (seen and down >= 4) or (not seen and time.time() - started > 180):
                        break
        except KeyboardInterrupt:
            pass
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        return 0


# --------------------------------------------------------------------------
# Importing files: copy photos, videos and anything else into Android's storage
# --------------------------------------------------------------------------

# kind -> folder on Android's shared storage. Android's media service indexes files copied
# there right away, so photos and videos show up in the gallery's camera roll at once.
IMPORT_FOLDERS = {"photo": "DCIM/Camera", "video": "DCIM/Camera",
                  "audio": "Music", "file": "Download"}
# Image types Android's gallery can show; other images (SVG, PSD, ...) go to Download.
GALLERY_IMAGES = {"image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp",
                  "image/heic", "image/heif", "image/avif", "image/x-adobe-dng"}
GALLERY_APPS = ("org.lineageos.glimpse", "com.android.gallery3d",
                "com.google.android.apps.photos")


def import_kind(path):
    mime = mimetypes.guess_type(path.name)[0] or ""
    if mime in GALLERY_IMAGES or path.suffix.lower() == ".dng":
        return "photo"
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("audio/"):
        return "audio"
    return "file"


def import_paths(paths):
    """The files to import: the given files, plus everything inside given folders."""
    out = []
    for p in paths:
        if p.is_dir():
            out += sorted(f for f in p.rglob("*")
                          if f.is_file() and not any(part.startswith(".")
                                                     for part in f.relative_to(p).parts))
        elif p.is_file():
            out.append(p)
    return out


def android_name(name, taken):
    """A file name that is safe on Android's storage and not already used in the folder,
    so an import never overwrites anything: photo.jpg, photo (1).jpg, photo (2).jpg..."""
    name = re.sub(r'[\x00-\x1f"*:<>?\\|]', "_", name).strip() or "file"
    stem, ext = Path(name).stem, Path(name).suffix
    candidate, n = name, 1
    while candidate in taken:
        candidate, n = f"{stem} ({n}){ext}", n + 1
    return candidate


def import_summary(counts):
    """'2 photos and 1 video to the camera roll, 1 file to Downloads'."""
    def many(n, word):
        return f"{n} {word}{'' if n == 1 else 's'}"
    parts = []
    media = [many(counts[k], k) for k in ("photo", "video") if counts[k]]
    if media:
        parts.append(" and ".join(media) + " to the camera roll")
    if counts["audio"]:
        parts.append(many(counts["audio"], "song") + " to Music")
    if counts["file"]:
        parts.append(many(counts["file"], "file") + " to Downloads")
    return ", ".join(parts)


# --------------------------------------------------------------------------
# Library: which apps ApkRun manages, plus their APKs and data backups
# --------------------------------------------------------------------------

class Library:
    def __init__(self):
        for d in (APK_DIR, BACKUP_DIR, TMP_DIR):
            d.mkdir(parents=True, exist_ok=True)
        try:
            self.apps = json.loads(REGISTRY.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            self.apps = {}

    def save(self):
        tmp = REGISTRY.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.apps, indent=2))
        tmp.replace(REGISTRY)

    def add(self, pkg, label, apk_copy, source=None):
        entry = self.apps.setdefault(pkg, {"added": time.time()})
        entry.update(label=label or pkg, apk=str(apk_copy), updated=time.time())
        if source:
            entry["source"] = str(source)  # where the file came from, for dev auto-reinstall
        self.save()

    def remove(self, pkg):
        self.apps.pop(pkg, None)
        self.save()

    def backups(self, pkg, automatic=False):
        """Backups for pkg, newest first. Automatic ones live in their own subfolder so
        'restore latest' never picks a safety snapshot by accident."""
        d = BACKUP_DIR / pkg / ("auto" if automatic else "")
        return sorted(d.glob("*.tar.gz"), reverse=True) if d.exists() else []

    def prune(self, pkg, keep):
        """Delete all but the newest `keep` backups of each kind (0 keeps everything)."""
        if keep <= 0:
            return
        for automatic in (False, True):
            for old in self.backups(pkg, automatic)[keep:]:
                try:
                    old.unlink()
                except OSError:
                    pass


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------

class AppRow(Adw.ActionRow):
    def __init__(self, win, pkg, entry):
        super().__init__(title=GLib.markup_escape_text(entry.get("label", pkg)), subtitle=pkg)
        self.pkg = pkg
        self.add_prefix(Gtk.Image(icon_name="application-x-executable-symbolic", pixel_size=32))

        launch = Gtk.Button(icon_name="media-playback-start-symbolic", valign=Gtk.Align.CENTER,
                            tooltip_text="Launch")
        launch.add_css_class("suggested-action")
        launch.add_css_class("circular")
        launch.connect("clicked", lambda *_: win.launch(pkg))
        self.add_suffix(launch)

        menu = Gio.Menu()
        menu.append("Back up data", f"win.backup::{pkg}")
        menu.append("Restore latest backup", f"win.restore::{pkg}")
        menu.append("Open backups folder", f"win.backups-folder::{pkg}")
        menu.append("Reinstall from stored APK", f"win.reinstall::{pkg}")
        menu.append("Uninstall", f"win.uninstall::{pkg}")
        if win.settings["dev_mode"]:
            dev = Gio.Menu()
            dev.append("Force stop", f"win.force-stop::{pkg}")
            dev.append("Clear app data…", f"win.clear-data::{pkg}")
            dev.append("Save app log", f"win.app-log::{pkg}")
            menu.append_section("Developer", dev)
        more = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu,
                              valign=Gtk.Align.CENTER, tooltip_text="More")
        more.add_css_class("flat")
        self.add_suffix(more)

        self.set_activatable_widget(launch)


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, win):
        super().__init__(title="Preferences")
        self.win = win
        self.s = win.settings
        self.add(self._general_page())
        self.add(self._android_page())
        self.add(self._backups_page())
        self.dev_page = None
        if self.s["dev_mode"]:
            self._show_dev_page(True)

    # ---- small row builders --------------------------------------------

    def _set(self, key, val):
        self.s.set(key, val)
        if key in ("window_width", "window_height"):
            self.win.size_locked = True  # don't overwrite a size typed in here when ApkRun closes
        if key in ("color_scheme", "accent"):
            Theme.apply(self.s)
        elif key == "show_log":
            self.win.expander.set_expanded(val)
        elif key == "dev_debug_cmds":
            DEBUG_CMDS["on"] = val
        elif key == "dev_mode":
            self._show_dev_page(val)
            self.win.refresh_list()
            self.win.update_dev_menu()

    def _show_dev_page(self, show):
        if show and self.dev_page is None:
            self.dev_page = self._developer_page()
            self.add(self.dev_page)
        elif not show and self.dev_page is not None:
            self.remove(self.dev_page)
            self.dev_page = None

    def _set_prop(self, name, value):
        props = dict(self.s["props"])
        props[name] = value
        self.s.set("props", props)

    def _spin(self, title, subtitle, key, lower, upper, step=1):
        row = Adw.SpinRow(title=title, subtitle=subtitle,
                          adjustment=Gtk.Adjustment(value=self.s[key], lower=lower, upper=upper,
                                                    step_increment=step, page_increment=step * 10))
        row.connect("notify::value", lambda r, _p: self._set(key, int(r.get_value())))
        return row

    def _combo(self, title, subtitle, labels, keys, key):
        row = Adw.ComboRow(title=title, subtitle=subtitle, model=Gtk.StringList.new(labels))
        current = self.s[key]
        row.set_selected(keys.index(current) if current in keys else 0)
        row.connect("notify::selected", lambda r, _p: self._set(key, keys[r.get_selected()]))
        return row

    def _switch(self, title, subtitle, key):
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=self.s[key])
        row.connect("notify::active", lambda r, _p: self._set(key, r.get_active()))
        return row

    def _accent_row(self):
        row = Adw.ActionRow(title="Accent color", subtitle="Buttons and highlights")
        box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        first = None
        for key, (label, *_rest) in ACCENTS.items():
            btn = Gtk.ToggleButton(tooltip_text=label)
            btn.add_css_class("accent-swatch")
            btn.add_css_class(f"swatch-{key}")
            if first is None:
                first = btn
            else:
                btn.set_group(first)
            btn.set_active(key == self.s["accent"])
            btn.connect("toggled", lambda b, k=key: b.get_active() and self._set("accent", k))
            box.append(btn)
        row.add_suffix(box)
        return row

    # ---- pages ---------------------------------------------------------

    def _general_page(self):
        page = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")
        look = Adw.PreferencesGroup(title="Appearance")
        look.add(self._combo("Theme", "Follow the system or force a style",
                             ["Follow system", "Light", "Dark"],
                             ["system", "light", "dark"], "color_scheme"))
        look.add(self._accent_row())
        page.add(look)

        behavior = Adw.PreferencesGroup(title="Behavior")
        behavior.add(self._switch("Launch app after installing", None, "launch_after_install"))
        behavior.add(self._switch("Show the log by default", "Expands the log panel in the main window",
                                  "show_log"))
        behavior.add(self._switch("Stop Android when ApkRun closes",
                                  "Frees memory, but the next app launch starts Android again",
                                  "stop_on_quit"))
        behavior.add(self._switch("Developer mode",
                                  "Adds a Developer page here and extra tools in the menus",
                                  "dev_mode"))
        page.add(behavior)
        return page

    # ---- developer page ------------------------------------------------

    def _developer_page(self):
        page = Adw.PreferencesPage(title="Developer", icon_name="utilities-terminal-symbolic")

        # adb status
        adb = Adw.PreferencesGroup(
            title="Android Debug Bridge",
            description="Most developer tools talk to Android over adb. On Arch and CachyOS the "
                        "package is android-tools.")
        self.adb_row = Adw.ActionRow(title="Connection", subtitle="Checking…")
        self.adb_row.add_css_class("property")
        copy_btn = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER,
                              tooltip_text="Copy adb connect command")
        copy_btn.add_css_class("flat")
        copy_btn.connect("clicked", lambda *_: self.win.copy_adb_connect())
        self.adb_row.add_suffix(copy_btn)
        adb.add(self.adb_row)
        page.add(adb)

        def probe():
            if not shutil.which("adb"):
                text = "adb is not installed"
            elif not Waydroid.session_running():
                text = "Android isn't running; start an app first"
            else:
                serial = Waydroid.adb_serial()
                text = (f"Connected to {serial}" if serial
                        else GLib.markup_escape_text(Waydroid.adb_problem))
            GLib.idle_add(self.adb_row.set_subtitle, text)
        threading.Thread(target=probe, daemon=True).start()

        # installing
        inst = Adw.PreferencesGroup(title="Installing",
                                    description="These use adb, so they need it to be connected.")
        inst.add(self._switch("Allow downgrades", "adb install -d: install an older version over a newer one",
                              "dev_install_downgrade"))
        inst.add(self._switch("Grant all permissions", "adb install -g: no permission prompts to click through",
                              "dev_install_grant"))
        inst.add(self._switch("Allow test-only builds", "adb install -t: needed for debug builds marked testOnly",
                              "dev_install_test"))
        inst.add(self._switch("Reinstall when the APK file changes",
                              "Watches the file you opened and reinstalls and relaunches the app "
                              "after every rebuild", "dev_watch"))
        inst.add(self._switch("Skip the safety backup when reinstalling this way",
                              "Keeps rebuild loops fast", "dev_watch_skip_backup"))
        page.add(inst)

        # display and input
        disp = Adw.PreferencesGroup(title="Display and input (inside Android)",
                                    description="Applied over adb the next time an app launches.")
        for key, (title, sub, *_rest) in ADB_TOGGLES.items():
            disp.add(self._switch(title, sub, key))
        disp.add(self._spin("Screen density (dpi)", "0 leaves Android's default; try 160 to 320",
                            "dev_density", 0, 800, 10))
        page.add(disp)

        # window sizes
        size = Adw.PreferencesGroup(
            title="Window sizes",
            description="0 means default. The Android size and padding are used by the full "
                        "Android screen and need an Android restart.")
        size.add(self._spin("ApkRun window width", "Used the next time ApkRun opens",
                            "window_width", 360, 4000, 10))
        size.add(self._spin("ApkRun window height", "Used the next time ApkRun opens",
                            "window_height", 300, 4000, 10))
        for name, title in INT_PROPS.items():
            try:
                current = int(self.s["props"].get(name) or 0)
            except ValueError:
                current = 0
            row = Adw.SpinRow(title=title, subtitle=f"persist.waydroid.{name}",
                              adjustment=Gtk.Adjustment(value=current, lower=0, upper=9999,
                                                        step_increment=10, page_increment=100))
            row.connect("notify::value", lambda r, _p, n=name:
                        self._set_prop(n, str(int(r.get_value())) if int(r.get_value()) else ""))
            size.add(row)
        page.add(size)

        # waydroid flags
        flags = Adw.PreferencesGroup(
            title="Waydroid properties",
            description="Documented persist.waydroid.* options. Changing one restarts Android once. "
                        "Default leaves the property unset.")
        expander = Adw.ExpanderRow(title="Rendering, input and power flags")
        keys = ["", "true", "false"]
        for name, (title, sub) in BOOL_PROPS.items():
            row = Adw.ComboRow(title=title, subtitle=sub,
                               model=Gtk.StringList.new(["Default", "On", "Off"]))
            cur = self.s["props"].get(name, "")
            row.set_selected(keys.index(cur) if cur in keys else 0)
            row.connect("notify::selected", lambda r, _p, n=name:
                        self._set_prop(n, keys[r.get_selected()]))
            expander.add_row(row)
        flags.add(expander)
        wifi = Adw.EntryRow(title="Pretend these apps are on Wi-Fi (package names, comma separated)")
        wifi.set_text(self.s["props"].get("fake_wifi", ""))

        def on_wifi(entry):
            text = entry.get_text().strip()
            if PROP_VALUE_RE.match(text):
                entry.remove_css_class("error")
                self._set_prop("fake_wifi", text)
            else:
                entry.add_css_class("error")
        wifi.connect("changed", on_wifi)
        flags.add(wifi)
        page.add(flags)

        # custom properties
        self.custom_group = Adw.PreferencesGroup(
            title="Custom properties",
            description="Any other persist.waydroid.* property. Values: letters, digits and _ . , : * / - "
                        "(91 characters at most).")
        self.custom_rows = []
        page.add(self.custom_group)
        self._refresh_custom()
        add_name = Adw.EntryRow(title="Name after persist.waydroid.")
        add_value = Adw.EntryRow(title="Value")
        add_btn = Gtk.Button(label="Add", valign=Gtk.Align.CENTER)
        add_btn.add_css_class("suggested-action")
        add_value.add_suffix(add_btn)

        def add_custom(*_):
            name, value = add_name.get_text().strip(), add_value.get_text().strip()
            known = set(BOOL_PROPS) | set(INT_PROPS) | {"fake_wifi", "multi_windows", "fake_touch"}
            if not PROP_NAME_RE.match(name) or not PROP_VALUE_RE.match(value):
                self.win.toast("That name or value isn't allowed")
            elif name in known:
                self.win.toast("That property has its own setting")
            else:
                self._set_prop(name, value)
                add_name.set_text("")
                add_value.set_text("")
                self._refresh_custom()
        add_btn.connect("clicked", add_custom)
        adder = Adw.PreferencesGroup()
        adder.add(add_name)
        adder.add(add_value)
        page.add(adder)

        # diagnostics
        diag = Adw.PreferencesGroup(title="Diagnostics")
        diag.add(self._switch("Print commands to the terminal",
                              "Every adb, waydroid and systemctl call, for debugging ApkRun itself",
                              "dev_debug_cmds"))
        for title, sub, fn in (
            ("Save Android log", "Dumps logcat to a file, useful for crash reports", self.win.save_log),
            ("Take a screenshot", "Saves a PNG of the Android screen", self.win.screenshot),
            ("Open logs folder", None, self.win.open_logs),
            ("Open ApkRun data folder", "Stored APKs, backups, logs and settings.json", self.win.open_apkrun_folder),
        ):
            row = Adw.ActionRow(title=title, subtitle=sub, activatable=True)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _r, f=fn: f())
            diag.add(row)
        reset = Adw.ActionRow(title="Reset all settings", subtitle="Restores every ApkRun setting to its default",
                              activatable=True)
        reset.add_css_class("error")
        reset.connect("activated", lambda *_: self.win.confirm_reset(self))
        diag.add(reset)
        page.add(diag)
        return page

    def _refresh_custom(self):
        for row in self.custom_rows:
            self.custom_group.remove(row)
        self.custom_rows = []
        managed = set(BOOL_PROPS) | set(INT_PROPS) | {"fake_wifi"}
        for name, value in sorted(self.s["props"].items()):
            if name in managed or not value:
                continue
            row = Adw.ActionRow(title=f"persist.waydroid.{name}", subtitle=GLib.markup_escape_text(value))
            row.add_css_class("property")
            drop = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                              tooltip_text="Unset this property")
            drop.add_css_class("flat")
            drop.connect("clicked", lambda *_, n=name: self._drop_custom(n))
            row.add_suffix(drop)
            self.custom_group.add(row)
            self.custom_rows.append(row)

    def _drop_custom(self, name):
        # Keep the key with an empty value so the next launch really unsets it in Waydroid.
        self._set_prop(name, "")
        self._refresh_custom()

    def _android_page(self):
        page = Adw.PreferencesPage(title="Android", icon_name="application-x-executable-symbolic")
        arch = Waydroid.image_arch()

        arch_group = Adw.PreferencesGroup(
            title="Architecture",
            description="Waydroid runs Android with the same CPU architecture as this computer.")
        info = Adw.ActionRow(title="Android image", subtitle=arch)
        info.add_css_class("property")
        arch_group.add(info)
        arch_group.add(self._combo(
            "Prefer builds for",
            "Used when a bundle (XAPK, APKM, APKS) contains builds for several CPUs. "
            "Plain APK files are installed as they are.",
            ["Automatic", "x86", "ARM"], ["auto", "x86", "arm"], "prefer_abi"))
        page.add(arch_group)

        if Waydroid.host_is_x86():
            arm = Adw.PreferencesGroup(
                title="ARM app support",
                description="Many apps only ship ARM code. A translation layer lets them run on this "
                            "x86 computer, at some cost in speed and compatibility.")
            self.arm_status = Adw.ActionRow(title="Translation layer", subtitle="Checking…")
            self.arm_status.add_css_class("property")
            arm.add(self.arm_status)
            arm.add(self._combo(
                "Layer to use", "libndk usually works best on AMD CPUs, libhoudini on Intel CPUs.",
                ["Automatic for this CPU", "libndk", "libhoudini"],
                ["auto", "libndk", "libhoudini"], "arm_layer"))
            actions = Adw.ActionRow(
                title="Install or remove",
                subtitle="Downloads and runs the community waydroid_script as root, then restarts Android.")
            install = Gtk.Button(label="Install", valign=Gtk.Align.CENTER)
            install.add_css_class("suggested-action")
            install.connect("clicked", lambda *_: self.win.confirm_arm("install", self))
            remove = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER)
            remove.connect("clicked", lambda *_: self.win.confirm_arm("remove", self))
            actions.add_suffix(remove)
            actions.add_suffix(install)
            arm.add(actions)
            arm.add(self._cache_fix_row())
            page.add(arm)

            def probe():
                layer = Waydroid.arm_translation_installed()
                text = f"Installed ({layer})" if layer else "Not detected"
                GLib.idle_add(self.arm_status.set_subtitle, text)
            threading.Thread(target=probe, daemon=True).start()
        else:
            native = Adw.PreferencesGroup(title="ARM app support")
            native.add(Adw.ActionRow(title="Native ARM", subtitle="No translation layer is needed on this computer."))
            page.add(native)

        page.add(self._camera_group())

        compat = Adw.PreferencesGroup(title="Compatibility")
        compat.add(self._switch(
            "Allow blocked apps",
            "Fixes \"Unsafe app blocked\" and \"built for an older version of Android\". Installs "
            "through adb and turns off Play Protect's scan of installed apps. Only use it for apps "
            "you trust. Needs adb (android-tools).", "allow_blocked"))
        page.add(compat)

        windows = Adw.PreferencesGroup(title="Windows and input",
                                       description="These apply the next time an app launches.")
        windows.add(self._switch("Each app in its own window",
                                 "Turn off to use one big Android screen instead", "multi_window"))
        windows.add(self._switch("Mouse clicks act as touches",
                                 "Fixes apps that ignore the mouse", "fake_touch"))
        page.add(windows)
        return page

    def _root_fix_row(self, title, subtitle, installed, command, label):
        """Switch for a fix that changes Android's system files. It goes through the root
        helper (`apkrun-helper COMMAND on|off`) instead of ApkRun's own settings, and shows
        what is actually installed."""
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=installed)
        row.reverting = False

        def revert(on):
            row.reverting = True
            row.set_active(not on)
            row.reverting = False

        def toggled(r, _p):
            if r.reverting:
                return
            on = r.get_active()
            if self.win.busy:
                self.win.toast("Please wait for the current task to finish")
                revert(on)
                return

            def job():
                if self.win.run_helper(command, "on" if on else "off"):
                    Waydroid.stop_session()  # the next launch starts Android with the change
                    self.win.toast(f"{label} " + ("on" if on else "off"))
                else:
                    self.win.toast(f"Couldn't change {label}; see the log")
                    GLib.idle_add(revert, on)
            self.win.in_background(f"{label}: " + ("on" if on else "off"), job)
        row.connect("notify::active", toggled)
        return row

    def _cache_fix_row(self):
        return self._root_fix_row(
            "Fix apps that close right after opening",
            "Hides this computer's CPU cache details from Android. Newer ARM apps with "
            "on-device AI (FaceApp, for example) crash at startup when those don't match "
            "the translated CPU. Added automatically with a translation layer. Restarts Android.",
            Waydroid.cpu_cache_fix_installed(), "cpu-cache-fix", "CPU cache fix")

    def _camera_group(self):
        group = Adw.PreferencesGroup(
            title="Camera (experimental)",
            description="Lets Android apps use a webcam on this computer; apps see it as a "
                        "front camera. Known problem: on KDE, an app showing a live camera "
                        "preview makes Waydroid's display restart, because KDE refuses the "
                        "preview's video buffers.")
        cams = Webcam.cameras()
        loop = Webcam.loopback()
        if not loop:
            sub = ("Needs a v4l2loopback virtual camera: install v4l2loopback and load it, "
                   "for example with: modprobe v4l2loopback exclusive_caps=1")
        elif not cams:
            sub = "No webcam found"
        else:
            sub = (f"Converted for Android through {loop}. The webcam light stays on while "
                   "Android runs. Applies the next time an app launches.")
        combo = self._combo("Webcam", sub, ["Off"] + [label for _p, label in cams],
                            ["off"] + [path for path, _l in cams], "webcam")
        combo.set_sensitive(bool(loop and cams) or self.s["webcam"] != "off")

        def changed(r, _p):
            if r.get_selected() == 0:  # off: let go of the webcam right away
                threading.Thread(target=Webcam.stop, daemon=True).start()
        combo.connect("notify::selected", changed)
        group.add(combo)
        group.add(self._switch("Auto adjust picture",
                               "Evens out brightness, contrast and color as the light changes. "
                               "Switches right away, even while an app is using the camera.",
                               "webcam_auto"))
        group.add(self._root_fix_row(
            "Android camera support",
            "Needed once. Android's camera service only accepts some cameras and refuses "
            "the virtual one; this relaxes one size check in it and lowers its buffer "
            "count. Restarts Android.",
            Webcam.fix_installed(), "camera-fix", "Android camera support"))
        return group

    def _backups_page(self):
        page = Adw.PreferencesPage(title="Backups", icon_name="document-save-symbolic")
        group = Adw.PreferencesGroup(title="App data")
        group.add(self._switch("Back up before risky actions",
                               "Saves a safety copy before restoring, uninstalling or updating an app",
                               "auto_backup"))
        keep = Adw.SpinRow(
            title="Backups to keep per app", subtitle="Applies to manual and automatic backups separately; 0 keeps all",
            adjustment=Gtk.Adjustment(value=self.s["keep_backups"], lower=0, upper=100,
                                      step_increment=1, page_increment=5))
        keep.connect("notify::value", lambda r, _p: self._set("keep_backups", int(r.get_value())))
        group.add(keep)
        page.add(group)
        return page


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        settings = Settings()
        super().__init__(application=app, title="ApkRun",
                         default_width=settings["window_width"],
                         default_height=settings["window_height"])
        self.settings = settings
        Theme.apply(self.settings)
        self.library = Library()
        self.busy = False
        self.size_locked = False
        self.watch_seen = {}  # package -> mtime of the source file, for developer auto-reinstall
        DEBUG_CMDS["on"] = self.settings["dev_debug_cmds"]
        self.connect("close-request", self.on_close)

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        header = Adw.HeaderBar()
        open_btn = Gtk.Button()
        open_btn.set_child(Adw.ButtonContent(icon_name="document-open-symbolic", label="Open APK"))
        open_btn.add_css_class("suggested-action")
        open_btn.connect("clicked", self.on_open)
        header.pack_start(open_btn)

        self.spinner = Adw.Spinner(visible=False)
        header.pack_start(self.spinner)

        main_menu = Gio.Menu()
        main_menu.append("Import photos and files…", "win.import-files")
        main_menu.append("Show full Android screen", "win.full-ui")
        main_menu.append("Stop Android", "win.stop")
        main_menu.append("Open app data folder", "win.data-folder")
        settings_menu = Gio.Menu()
        for heading, pages in ANDROID_SETTINGS:
            section = Gio.Menu()
            for label, intent in pages:
                item = Gio.MenuItem.new(label, None)
                item.set_action_and_target_value("win.android-settings",
                                                 GLib.Variant.new_string(intent))
                section.append_item(item)
            settings_menu.append_section(heading, section)
        main_menu.append_submenu("Android settings", settings_menu)
        play = Gio.Menu()
        play.append("Open Play Store", "win.play-store")
        play.append("Register with Google…", "win.play-register")
        play.append("Switch to Google Play…", "win.play-switch")
        main_menu.append_section("Google Play", play)
        self.dev_menu = Gio.Menu()  # filled by update_dev_menu() while developer mode is on
        main_menu.append_section("Developer", self.dev_menu)
        app_section = Gio.Menu()
        app_section.append("Preferences", "win.preferences")
        app_section.append("Keyboard shortcuts", "win.shortcuts")
        app_section.append("About ApkRun", "win.about")
        main_menu.append_section(None, app_section)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=main_menu))
        view.add_top_bar(header)

        self.banner = Adw.Banner(revealed=False)
        self.banner.connect("button-clicked", self.on_banner)
        view.add_top_bar(self.banner)

        # Content: empty state or app list
        self.stack = Gtk.Stack()
        empty = Adw.StatusPage(
            icon_name="folder-download-symbolic",
            title="Drop an app file here",
            description="APK, XAPK, APKM or APKS. Or press “Open APK”. Each app runs in its own window, "
                        "and its data is kept between runs.\n\nDrop photos, videos or other files "
                        "here, or use “Import photos and files” in the menu, to copy them into "
                        "Android.",
        )
        self.stack.add_named(empty, "empty")

        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.listbox.add_css_class("boxed-list")
        clamp = Adw.Clamp(maximum_size=640, child=self.listbox,
                          margin_top=18, margin_bottom=18, margin_start=12, margin_end=12)
        self.stack.add_named(Gtk.ScrolledWindow(child=clamp, vexpand=True), "list")

        # Log
        self.logbuf = Gtk.TextBuffer()
        logview = Gtk.TextView(buffer=self.logbuf, editable=False, monospace=True,
                               cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                               left_margin=8, right_margin=8, top_margin=6, bottom_margin=6)
        self.logscroll = Gtk.ScrolledWindow(child=logview, min_content_height=140)
        self.expander = Gtk.Expander(label="Log", child=self.logscroll,
                                     margin_start=12, margin_end=12, margin_bottom=8,
                                     expanded=self.settings["show_log"])

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(self.stack)
        box.append(self.expander)
        view.set_content(box)

        # Drag and drop
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self.on_drop)
        self.add_controller(drop)

        for name, cb, param in [
            ("backup", self.backup, "s"), ("restore", self.restore, "s"),
            ("backups-folder", self.open_backups, "s"), ("reinstall", self.reinstall, "s"),
            ("uninstall", self.uninstall, "s"), ("full-ui", self.full_ui, None),
            ("stop", self.stop, None), ("data-folder", self.open_data_folder, None),
            ("play-store", self.open_play_store, None),
            ("android-settings", self.open_android_settings, "s"),
            ("play-register", self.play_register, None),
            ("play-switch", self.play_switch, None),
            ("preferences", self.show_preferences, None), ("about", self.show_about, None),
            ("shortcuts", self.show_shortcuts, None),
            ("open-apk", lambda: self.on_open(None), None),
            ("import-files", self.on_import, None), ("open-gallery", self.open_gallery, None),
            ("toggle-log", self.toggle_log, None),
            # developer tools
            ("force-stop", self.force_stop, "s"), ("clear-data", self.clear_data, "s"),
            ("app-log", self.save_log, "s"), ("save-log", self.save_log, None),
            ("screenshot", self.screenshot, None), ("adb-command", self.adb_command_dialog, None),
            ("adb-connect-copy", self.copy_adb_connect, None), ("open-logs", self.open_logs, None),
        ]:
            act = Gio.SimpleAction.new(name, GLib.VariantType(param) if param else None)
            act.connect("activate", lambda a, p, cb=cb: cb(p.get_string()) if p else cb())
            self.add_action(act)

        self.update_dev_menu()
        self.refresh_list()
        self.check_environment()
        GLib.timeout_add_seconds(2, self.watch_tick)

    # ---- helpers --------------------------------------------------------

    def log(self, msg):
        def _append():
            self.logbuf.insert(self.logbuf.get_end_iter(), msg.rstrip() + "\n")
            adj = self.logscroll.get_vadjustment()
            GLib.idle_add(lambda: adj.set_value(adj.get_upper()))
        GLib.idle_add(_append)

    def toast(self, msg):
        GLib.idle_add(lambda: self.toasts.add_toast(Adw.Toast(title=msg, timeout=4)))

    def in_background(self, label, fn):
        """Run fn in a worker thread, one job at a time."""
        if self.busy:
            self.toast("Please wait for the current task to finish")
            return
        self.busy = True
        self.spinner.set_visible(True)
        self.log(f"== {label}")

        def worker():
            try:
                fn()
            except Exception as e:  # surface anything unexpected in the log
                self.log(f"Error: {e}")
                self.toast(f"{label} failed")
            finally:
                def done():
                    self.busy = False
                    self.spinner.set_visible(False)
                    self.refresh_list()
                    self.check_environment()
                GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()

    def run_helper(self, *args):
        """Run the root helper through pkexec, streaming its output into the log."""
        proc = subprocess.Popen(["pkexec", str(HELPER), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        self.helper_output = []
        with Waydroid.kept_awake():
            for line in proc.stdout:
                self.helper_output.append(line.rstrip())
                self.log(line)
            proc.wait()
        self.helper_code = proc.returncode
        if proc.returncode in (126, 127):
            self.log("Authorization was cancelled.")
        return proc.returncode == 0

    def auto_backup(self, pkg, prune=True):
        """Save a safety snapshot before something risky. Returns False only if the user
        cancelled the authorization prompt; a missing data folder is not an error."""
        if not self.settings["auto_backup"]:
            return True
        dest = BACKUP_DIR / pkg / "auto" / time.strftime("%Y-%m-%d_%H-%M-%S.tar.gz")
        dest.parent.mkdir(parents=True, exist_ok=True)
        self.log("Saving a safety backup first…")
        if self.run_helper("backup", pkg, str(dest)):
            if prune:
                self.library.prune(pkg, self.settings["keep_backups"])
            return True
        if self.helper_code in (126, 127):
            return False
        self.log("No safety backup was made (the app may not have any data yet); continuing.")
        return True

    def ready_android(self):
        if not Waydroid.installed() or not Waydroid.initialized():
            self.toast("Set up Waydroid first")
            return False
        if not Waydroid.container_running():
            self.log("The waydroid-container service isn't running; trying to start it.")
            if not self.run_helper("setup"):
                return False
        was_running = Waydroid.session_running()
        cam_restart = self.prepare_webcam()
        if not Waydroid.start_session(self.log):
            self.toast("Couldn't start Android")
            return False
        if cam_restart:
            self.log("Restarting Android so it picks up the webcam…")
            Waydroid.stop_session()
            time.sleep(2)
            Waydroid.start_session(self.log)
        elif was_running:
            self.recover_display()
        Waydroid.ensure_multiwindow(self.log, self.settings["multi_window"])
        self.apply_props()
        self.apply_adb_settings()
        Waydroid.unfreeze()
        return True

    def recover_display(self):
        """Restart Android if its display crashed earlier and never recovered (see
        Waydroid.display_crashed). Needs adb; without it this check is skipped."""
        if not shutil.which("adb"):
            return False
        serial = Waydroid.adb_serial()
        if not serial or not Waydroid.display_crashed(serial):
            return False
        self.log("Android's display crashed earlier and didn't recover, so apps would open "
                 "without a window. Restarting Android…")
        Waydroid.stop_session()
        time.sleep(2)
        Waydroid.start_session(self.log)
        Waydroid.unfreeze()
        return True

    def prepare_webcam(self):
        """Start the webcam feed if one is chosen. Android's camera HAL only finds cameras
        that are ready when it boots, so returns True when Android is already running
        without the feed and has to restart."""
        src = self.settings["webcam"]
        if src == "off":
            return False
        was_feeding = Webcam.running()
        if not Webcam.start(src, self.log):
            self.toast("Webcam couldn't start; see the log")
            return False
        if not Webcam.fix_installed():
            self.log("Webcam: turn on \"Android camera support\" in Preferences, Android, "
                     "or apps won't be able to open it.")
        return not was_feeding and Waydroid.session_running()

    def apply_props(self):
        """Write changed persist.waydroid.* overrides, then restart Android once."""
        desired = dict(self.settings["props"])
        applied = self.settings["props_applied"]
        changes = {k: v for k, v in desired.items() if applied.get(k, "") != v}
        if not changes:
            return
        for name, value in changes.items():
            if not PROP_NAME_RE.match(name) or not PROP_VALUE_RE.match(value):
                self.log(f"Skipping invalid property {name}")
                continue
            self.log(f"persist.waydroid.{name} = {value or '(unset)'}")
            Waydroid.set_prop(f"persist.waydroid.{name}", value)
        self.settings.set("props_applied", desired)
        self.log("Restarting Android to apply property changes…")
        Waydroid.stop_session()
        time.sleep(2)
        Waydroid.start_session(self.log)

    def apply_adb_settings(self):
        """Apply the developer display options and density over adb, only when they changed."""
        applied = self.settings["adb_applied"]
        todo = [k for k in ALL_ADB_TOGGLES if applied.get(k, False) != self.settings[k]]
        density = self.settings["dev_density"]
        density_changed = density != self.settings["density_applied"]
        if not todo and not density_changed:
            return
        serial = Waydroid.adb_serial()
        if not serial:
            self.log("Developer display options were skipped. " + Waydroid.adb_problem)
            return
        new_applied = dict(applied)
        for key in todo:
            _t, _s, puts, on, off = ALL_ADB_TOGGLES[key]
            value = on if self.settings[key] else off
            ok = True
            for namespace, name in puts:
                r = run(["adb", "-s", serial, "shell", "settings", "put", namespace, name, value],
                        timeout=20)
                ok = ok and r.returncode == 0
            if ok:
                new_applied[key] = self.settings[key]
            else:
                self.log(f"Couldn't apply {key}")
        self.settings.set("adb_applied", new_applied)
        if density_changed:
            cmd = ["wm", "density", str(density)] if density else ["wm", "density", "reset"]
            r = run(["adb", "-s", serial, "shell", *cmd], timeout=20)
            if r.returncode == 0:
                self.settings.set("density_applied", density)
            else:
                self.log("Couldn't change the screen density: " + (r.stderr or r.stdout))

    # ---- developer tools --------------------------------------------------

    def update_dev_menu(self):
        self.dev_menu.remove_all()
        if self.settings["dev_mode"]:
            self.dev_menu.append("Save Android log", "win.save-log")
            self.dev_menu.append("Take screenshot", "win.screenshot")
            self.dev_menu.append("Run adb command…", "win.adb-command")
            self.dev_menu.append("Copy adb connect command", "win.adb-connect-copy")
            self.dev_menu.append("Open logs folder", "win.open-logs")

    def adb(self, *args, timeout=60):
        """Run an adb command against Android; None if adb or Android isn't available."""
        serial = Waydroid.adb_serial()
        if not serial:
            self.log(Waydroid.adb_problem)
            self.toast("adb isn't connected; see the log")
            return None
        return run(["adb", "-s", serial, *args], timeout=timeout)

    def open_path(self, path):
        path.mkdir(parents=True, exist_ok=True)
        GLib.idle_add(lambda: Gio.AppInfo.launch_default_for_uri(path.as_uri(), None) and None)

    def open_logs(self):
        self.open_path(LOG_DIR)

    def open_apkrun_folder(self):
        self.open_path(DATA_DIR)

    def copy_adb_connect(self):
        def job():
            ip = Waydroid.adb_ip()
            if not ip or ip == "UNKNOWN":
                self.toast("Android isn't running")
                return
            text = f"adb connect {ip}:5555"
            GLib.idle_add(lambda: self.get_clipboard().set(text) and None)
            self.log(f"Copied: {text}")
            self.toast("Copied the adb connect command")
        self.in_background("Reading Android's address", job)

    def save_log(self, pkg=None):
        """Dump logcat to a file. With a package, also write a filtered copy that keeps the
        lines about that app, crashes and cameras, which is what a crash report needs."""
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")

        def job():
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            full = LOG_DIR / f"android-{stamp}.log"
            r = None
            if shutil.which("adb") and Waydroid.session_running():
                r = self.adb("logcat", "-d", "-v", "threadtime", timeout=120)
            if r is not None and r.returncode == 0:
                full.write_text(r.stdout)
            elif not self.run_helper("logcat", str(full)):
                self.toast("Couldn't save the log; see the log panel")
                return
            self.log(f"Saved {full}")
            if pkg:
                pattern = re.compile(re.escape(pkg) + r"|AndroidRuntime|FATAL|DEBUG|tombstone|[Cc]amera",
                                     re.I)
                lines = [l for l in full.read_text(errors="replace").splitlines() if pattern.search(l)]
                filtered = LOG_DIR / f"{pkg}-{stamp}.log"
                filtered.write_text("\n".join(lines) + "\n")
                self.log(f"Saved {filtered} ({len(lines)} lines about {pkg}, crashes and cameras)")
            self.toast("Log saved")
            self.open_path(LOG_DIR)
        self.in_background("Saving Android log", job)

    def screenshot(self):
        def job():
            serial = Waydroid.adb_serial()
            if not serial:
                self.log(Waydroid.adb_problem)
                self.toast("adb isn't connected; see the log")
                return
            SHOT_DIR.mkdir(parents=True, exist_ok=True)
            out = SHOT_DIR / time.strftime("%Y-%m-%d_%H-%M-%S.png")
            r = subprocess.run(["adb", "-s", serial, "exec-out", "screencap", "-p"],
                               capture_output=True, timeout=30)
            if r.returncode != 0 or not r.stdout.startswith(b"\x89PNG"):
                self.log("Screenshot failed: " + r.stderr.decode(errors="replace"))
                self.toast("Screenshot failed")
                return
            out.write_bytes(r.stdout)
            self.log(f"Saved {out}")
            self.toast("Screenshot saved")
            self.open_path(SHOT_DIR)
        self.in_background("Taking a screenshot", job)

    def force_stop(self, pkg):
        def job():
            r = self.adb("shell", "am", "force-stop", pkg)
            if r is not None:
                self.toast(f"Stopped {pkg}" if r.returncode == 0 else "Force stop failed")
        self.in_background(f"Force stopping {pkg}", job)

    def clear_data(self, pkg):
        label = self.library.apps.get(pkg, {}).get("label", pkg)
        dialog = Adw.AlertDialog(heading=f"Clear data for {label}?",
                                 body="This deletes the app's data and settings inside Android, as if "
                                      "it had just been installed. A safety backup is saved first if "
                                      "that is turned on.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("clear", "Clear data")
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_d, resp):
            if resp != "clear":
                return

            def job():
                if not self.auto_backup(pkg):
                    self.toast("Cancelled")
                    return
                r = self.adb("shell", "pm", "clear", pkg)
                if r is not None:
                    self.log(r.stdout + r.stderr)
                    self.toast("Data cleared" if r.returncode == 0 else "Couldn't clear data")
            self.in_background(f"Clearing data for {pkg}", job)
        dialog.connect("response", on_response)
        dialog.present(self)

    def adb_command_dialog(self):
        dialog = Adw.AlertDialog(heading="Run adb shell command",
                                 body="Runs as the adb shell user inside Android, without root. "
                                      "Output goes to the log.")
        entry = Gtk.Entry(placeholder_text="pm list packages -3", activates_default=True)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("run", "Run")
        dialog.set_response_appearance("run", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("run")

        def on_response(_d, resp):
            cmd = entry.get_text().strip()
            if resp != "run" or not cmd:
                return

            def job():
                self.log(f"$ adb shell {cmd}")
                r = self.adb("shell", cmd)
                if r is not None:
                    self.log(r.stdout + r.stderr)
            self.expander.set_expanded(True)
            self.in_background("adb shell", job)
        dialog.connect("response", on_response)
        dialog.present(self)

    def watch_tick(self):
        """Developer auto-reinstall: when the APK that was opened changes on disk, install it again."""
        if self.settings["dev_mode"] and self.settings["dev_watch"] and not self.busy:
            for pkg, entry in list(self.library.apps.items()):
                src = entry.get("source")
                if not src:
                    continue
                path = Path(src)
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                seen = self.watch_seen.setdefault(pkg, mtime)
                # Wait a couple of seconds so a build that is still writing the file isn't picked up.
                if mtime != seen and time.time() - mtime > 2:
                    self.watch_seen[pkg] = mtime
                    self.log(f"{path.name} changed; reinstalling")
                    self.install_apk(path, skip_backup=self.settings["dev_watch_skip_backup"],
                                     force_launch=True)
                    break
        return True

    def confirm_reset(self, parent):
        dialog = Adw.AlertDialog(heading="Reset all settings?",
                                 body="Every ApkRun setting goes back to its default. Developer "
                                      "properties and display options that were applied to Android "
                                      "are undone the next time an app launches. Your apps and "
                                      "backups are not touched.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("reset", "Reset")
        dialog.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_d, resp):
            if resp == "reset":
                self.reset_settings()
                parent.close()
        dialog.connect("response", on_response)
        dialog.present(parent)

    def reset_settings(self):
        old = self.settings
        fresh = copy.deepcopy(DEFAULT_SETTINGS)
        # Keep the "last applied" records and blank each managed value so the next launch
        # actually reverts it inside Android instead of just forgetting about it.
        fresh["props"] = {k: "" for k in old["props"]}
        fresh["props_applied"] = dict(old["props_applied"])
        fresh["adb_applied"] = dict(old["adb_applied"])
        fresh["density_applied"] = old["density_applied"]
        old.values = fresh
        old.save()
        DEBUG_CMDS["on"] = False
        Theme.apply(old)
        self.expander.set_expanded(False)
        self.update_dev_menu()
        self.refresh_list()
        self.toast("Settings reset")

    def ensure_touch(self, pkg):
        if self.settings["fake_touch"]:
            Waydroid.ensure_fake_touch(pkg, self.log)

    # ---- environment banner --------------------------------------------

    def check_environment(self):
        def probe():
            if not Waydroid.installed() or not Waydroid.initialized():
                state = "setup"
            elif not Waydroid.container_running():
                state = "container"
            elif Waydroid.no_network():
                state = "network"
            else:
                state = "ok"
            GLib.idle_add(self.show_banner, state)
        threading.Thread(target=probe, daemon=True).start()

    def show_banner(self, state):
        if state == "setup":
            self.banner.set_title("Waydroid isn't set up yet. ApkRun needs it to run Android apps.")
            self.banner.set_button_label("Set Up")
            self.banner.set_revealed(True)
        elif state == "container":
            self.banner.set_title("The Android container service is stopped.")
            self.banner.set_button_label("Start")
            self.banner.set_revealed(True)
        elif state == "network":
            self.banner.set_title("Android has no internet: your firewall (ufw) is blocking it.")
            self.banner.set_button_label("Fix")
            self.banner.set_revealed(True)
        else:
            self.banner.set_revealed(False)
        self.banner_state = state

    def on_banner(self, _banner):
        self.expander.set_expanded(True)
        if getattr(self, "banner_state", None) == "network":
            def fix():
                if self.run_helper("fix-network"):
                    Waydroid.stop_session()
                    time.sleep(2)
                    Waydroid.start_session(self.log)
                    self.toast("Android is back online" if not Waydroid.no_network()
                               else "Still no network; see the log")
            self.in_background("Fixing Android network", fix)
            return
        self.in_background("Setting up Waydroid", lambda: self.run_helper("setup")
                           and self.toast("Waydroid is ready"))

    # ---- app list ------------------------------------------------------

    def refresh_list(self):
        while (child := self.listbox.get_first_child()) is not None:
            self.listbox.remove(child)
        apps = sorted(self.library.apps.items(), key=lambda kv: kv[1].get("label", kv[0]).lower())
        for pkg, entry in apps:
            self.listbox.append(AppRow(self, pkg, entry))
        self.stack.set_visible_child_name("list" if apps else "empty")

    # ---- opening / installing APKs ------------------------------------

    def on_open(self, _btn):
        filt = Gtk.FileFilter(name="Android apps (*.apk, *.xapk, *.apkm, *.apks)")
        for ext in PACKAGE_EXTS:
            filt.add_suffix(ext.lstrip("."))
        filt.add_mime_type("application/vnd.android.package-archive")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filt)
        dialog = Gtk.FileDialog(title="Open App", filters=filters, default_filter=filt)

        def done(d, res):
            try:
                f = d.open_finish(res)
            except GLib.Error:
                return
            if f and f.get_path():
                self.install_apk(Path(f.get_path()))
        dialog.open(self, None, done)

    def on_drop(self, _target, value, _x, _y):
        paths = [Path(f.get_path()) for f in value.get_files() if f.get_path()]
        apks = [p for p in paths if p.suffix.lower() in PACKAGE_EXTS]
        if not apks:  # photos, videos, folders, anything else: copy them into Android
            self.import_files(paths)
            return bool(paths)
        for p in apks[:1]:
            self.install_apk(p)
        return True

    # ---- importing photos, videos and files ---------------------------

    def on_import(self):
        anything = Gtk.FileFilter(name="All files")
        anything.add_pattern("*")
        media = Gtk.FileFilter(name="Photos and videos")
        media.add_mime_type("image/*")
        media.add_mime_type("video/*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(anything)
        filters.append(media)
        dialog = Gtk.FileDialog(title="Import into Android", accept_label="Import",
                                filters=filters, default_filter=anything)

        def done(d, res):
            try:
                files = d.open_multiple_finish(res)
            except GLib.Error:
                return
            paths = [Path(files.get_item(i).get_path()) for i in range(files.get_n_items())
                     if files.get_item(i).get_path()]
            if paths:
                self.import_files(paths)
        dialog.open_multiple(self, None, done)

    def import_files(self, paths):
        """Copy files into Android: photos and videos to the camera roll (DCIM/Camera),
        audio to Music, everything else to Download. Never overwrites a file there."""
        files = import_paths(paths)
        if not files:
            self.toast("Nothing to import")
            return

        def job():
            if not self.ready_android():
                return
            serial = Waydroid.adb_serial()
            if not serial:
                self.log("Importing uses adb. " + Waydroid.adb_problem)
                self.toast("Couldn't import; see the log")
                return
            counts = dict.fromkeys(IMPORT_FOLDERS, 0)
            taken, failed = {}, 0
            with Waydroid.kept_awake():  # Android freezes without a visible window; adb would hang
                for path in files:
                    kind = import_kind(path)
                    folder = "/sdcard/" + IMPORT_FOLDERS[kind]
                    if folder not in taken:
                        taken[folder] = Waydroid.adb_list_dir(serial, folder)
                    name = android_name(path.name, taken[folder])
                    remote = f"{folder}/{name}"
                    r = Waydroid.adb_push(serial, path, remote)
                    if r.returncode == 0:
                        taken[folder].add(name)
                        counts[kind] += 1
                        Waydroid.adb_scan(serial, remote)
                        self.log(f"{path.name} → {IMPORT_FOLDERS[kind]}/{name}")
                    else:
                        failed += 1
                        self.log(f"Couldn't import {path.name}: {(r.stderr or r.stdout).strip()}")
                self.gallery_pkg = None
                if counts["photo"] or counts["video"]:
                    listed = {line.strip() for line in run(
                        ["adb", "-s", serial, "shell", "pm", "list", "packages"],
                        timeout=30).stdout.splitlines()}
                    self.gallery_pkg = next((g for g in GALLERY_APPS
                                             if f"package:{g}" in listed), None)
            summary = import_summary(counts)
            if failed:
                msg = (f"Added {summary}; " if summary else "") + \
                      f"{failed} couldn't be imported (see the log)"
            else:
                msg = f"Added {summary}"
            self.log(msg)

            def show():
                toast = Adw.Toast(title=msg, timeout=6)
                if self.gallery_pkg:
                    toast.set_button_label("Open Gallery")
                    toast.set_action_name("win.open-gallery")
                self.toasts.add_toast(toast)
            GLib.idle_add(show)

        count = len(files)
        self.in_background(f"Importing {count} file{'' if count == 1 else 's'} into Android", job)

    def open_gallery(self):
        if getattr(self, "gallery_pkg", None):
            self.launch(self.gallery_pkg)

    def dev_flags(self):
        """Extra `adb install` flags from the developer settings (only in developer mode)."""
        if not self.settings["dev_mode"]:
            return []
        return [flag for key, flag in (("dev_install_downgrade", "-d"), ("dev_install_grant", "-g"),
                                       ("dev_install_test", "-t")) if self.settings[key]]

    def wants_adb(self):
        return self.settings["allow_blocked"] or bool(self.dev_flags())

    def install_flags(self, serial=None):
        flags = self.dev_flags()
        # Android 14 refuses apps built for Android 5 or older unless told otherwise.
        if self.settings["allow_blocked"] and Waydroid.sdk_version(serial) >= 34:
            flags.append("--bypass-low-target-sdk-block")
        return flags

    def blocked_hint(self, text):
        if not self.settings["allow_blocked"] and re.search(
                r"DEPRECATED_SDK|low target|VERIFICATION_FAILED|blocked", text, re.I):
            self.log("Android blocked this app. Turn on Preferences > Android > Allow blocked apps, "
                     "or tap \"Install anyway\" on the dialog.")

    def install_apk(self, apk, launch_after=True, skip_backup=False, force_launch=False):
        def job():
            work = TMP_DIR / f"{apk.stem}-{int(time.time())}"
            try:
                install(work)
            finally:
                shutil.rmtree(work, ignore_errors=True)

        def install(work):
            try:
                pkg, apks, obb_dir = unpack_package(apk, work)
            except BundleError as e:
                self.log(str(e))
                self.toast("Can't open this file")
                return
            self.log(f"File: {apk.name}  package: {pkg or 'unknown'}  "
                     f"APKs: {len(apks)}{'  + OBB data' if obb_dir else ''}")
            if not self.ready_android():
                return
            if (pkg and pkg in self.library.apps and not skip_backup
                    and not self.auto_backup(pkg)):
                self.toast("Cancelled")
                return
            before = set(Waydroid.list_apps())
            self.log("Installing…")
            with Waydroid.kept_awake():
                if len(apks) == 1:
                    serial = Waydroid.adb_serial() if self.wants_adb() else None
                    if self.wants_adb() and not serial:
                        self.log(Waydroid.adb_problem + " Installing without the extra options; "
                                 "Android may show its own block dialog.")
                    if serial:
                        r = Waydroid.adb_install(serial, apks[0], self.install_flags(serial))
                    else:
                        r = Waydroid.install(apks[0])
                    ok = r.returncode == 0 and "Failure" not in r.stdout
                    self.log(r.stdout + r.stderr)
                    if not ok:
                        self.blocked_hint(r.stdout + r.stderr)
                else:
                    device_abis = Waydroid.device_abis()
                    prefer = self.settings["prefer_abi"]
                    if prefer == "arm" and not any("arm" in a for a in device_abis):
                        self.log("ARM builds are preferred, but this Android has no ARM translation "
                                 "layer; install one in Preferences > Android.")
                    ok = self.install_splits(pkg, pick_splits(apks, order_abis(device_abis, prefer)),
                                             work)
            if not ok:
                self.toast("Install failed; see the log")
                return

            # Waydroid installs asynchronously, so wait for the package to show up.
            apps = {}
            for _ in range(30):
                apps = Waydroid.list_apps()
                if pkg in apps or (not pkg and set(apps) - before):
                    break
                time.sleep(1)
            if not pkg:
                new = set(apps) - before
                pkg = next(iter(new), None)
            if not pkg or pkg not in apps:
                self.log("Install didn't finish. The APK might not support this device's "
                         "CPU (for example, ARM-only apps on x86).")
                self.toast("Install failed; see the log")
                return

            if obb_dir:
                with Waydroid.kept_awake():
                    self.install_obb(pkg, obb_dir)

            # Keep the original file (bundle or APK) so it can be reinstalled later.
            stored = APK_DIR / f"{pkg}{apk.suffix.lower()}"
            if apk.resolve() != stored.resolve():
                for old in APK_DIR.glob(f"{pkg}.*"):
                    old.unlink()
                shutil.copy2(apk, stored)
            # Remember where the file came from so developer mode can watch it for changes.
            source = None if apk.resolve() == stored.resolve() else apk.resolve()
            self.library.add(pkg, apps.get(pkg), stored, source)
            if source:
                try:
                    self.watch_seen[pkg] = source.stat().st_mtime
                except OSError:
                    pass
            self.ensure_touch(pkg)
            self.log(f"Installed {apps.get(pkg) or pkg}")
            self.toast(f"Installed {apps.get(pkg) or pkg}")
            if force_launch or (launch_after and self.settings["launch_after_install"]):
                self._launch(pkg)
            return pkg

        self.in_background(f"Installing {apk.name}", job)

    def install_splits(self, pkg, apks, work):
        self.log("Split APKs: " + ", ".join(a.name for a in apks))
        serial = Waydroid.adb_serial()
        if serial:
            r = Waydroid.adb_install_multiple(serial, apks, self.install_flags(serial))
            self.log(r.stdout + r.stderr)
            if r.returncode == 0 and "Failure" not in r.stdout:
                return True
            self.blocked_hint(r.stdout + r.stderr)
            self.log("adb install failed; trying again through the root helper.")
        else:
            self.log(Waydroid.adb_problem + " Using the root helper instead.")
        return self.run_helper("install-split", str(work), *[a.name for a in apks])

    def install_obb(self, pkg, obb_dir):
        self.log("Copying OBB game data…")
        serial = Waydroid.adb_serial()
        if serial:
            r = Waydroid.adb_push_obb(serial, pkg, obb_dir)
            if r.returncode == 0:
                self.log("OBB data copied")
                return
            self.log(r.stdout + r.stderr)
        self.run_helper("obb", pkg, str(obb_dir))

    # ---- per-app actions ----------------------------------------------

    def _launch(self, pkg):
        r = Waydroid.launch(pkg)
        if r.returncode != 0:
            self.log(r.stderr or r.stdout)
            self.toast("Launch failed")
        else:
            self.log(f"Launched {pkg}")

    def launch(self, pkg):
        def job():
            if self.ready_android():
                self.ensure_touch(pkg)
                self._launch(pkg)
        self.in_background(f"Launching {pkg}", job)

    def backup(self, pkg):
        dest = BACKUP_DIR / pkg / time.strftime("%Y-%m-%d_%H-%M-%S.tar.gz")
        dest.parent.mkdir(parents=True, exist_ok=True)

        def job():
            if self.run_helper("backup", pkg, str(dest)):
                self.library.prune(pkg, self.settings["keep_backups"])
                self.toast("Data backed up")
        self.in_background(f"Backing up {pkg}", job)

    def restore(self, pkg):
        choices = [(p, p.name.removesuffix(".tar.gz")) for p in self.library.backups(pkg)]
        choices += [(p, p.name.removesuffix(".tar.gz") + " (automatic)")
                    for p in self.library.backups(pkg, automatic=True)]
        if not choices:
            self.toast("No backups for this app yet")
            return
        dialog = Adw.AlertDialog(heading="Restore app data?",
                                 body="This replaces the app's current data with the backup you pick.")
        dropdown = Gtk.DropDown.new_from_strings([label for _p, label in choices])
        dialog.set_extra_child(dropdown)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("restore", "Restore")
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_d, resp):
            if resp == "restore":
                chosen = choices[dropdown.get_selected()][0]

                def job():
                    # Don't prune yet: the backup being restored might be the oldest one.
                    if not self.auto_backup(pkg, prune=False):
                        self.toast("Cancelled")
                        return
                    if self.run_helper("restore", pkg, str(chosen)):
                        self.library.prune(pkg, self.settings["keep_backups"])
                        self.toast("Data restored")
                self.in_background(f"Restoring {pkg}", job)
        dialog.connect("response", on_response)
        dialog.present(self)

    def open_backups(self, pkg):
        d = BACKUP_DIR / pkg
        d.mkdir(parents=True, exist_ok=True)
        Gio.AppInfo.launch_default_for_uri(d.as_uri(), None)

    def reinstall(self, pkg):
        apk = Path(self.library.apps.get(pkg, {}).get("apk", ""))
        if not apk.is_file():
            self.toast("The stored APK is missing")
            return
        self.install_apk(apk, launch_after=False)

    def uninstall(self, pkg):
        label = self.library.apps.get(pkg, {}).get("label", pkg)
        dialog = Adw.AlertDialog(heading=f"Uninstall {label}?",
                                 body="The app and its data are removed from Android. "
                                      "Your backups and the stored APK are kept.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Uninstall")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_d, resp):
            if resp != "remove":
                return

            def job():
                if Waydroid.installed() and self.ready_android():
                    if not self.auto_backup(pkg):
                        self.toast("Cancelled; nothing was uninstalled")
                        return
                    r = Waydroid.remove(pkg)
                    self.log(r.stdout + r.stderr)
                    # `waydroid app remove` exits 0 even when it fails, so check.
                    if pkg in Waydroid.list_apps():
                        self.log("Waydroid couldn't remove it; trying Android's package manager.")
                        self.run_helper("uninstall", pkg)
                    if pkg in Waydroid.list_apps():
                        self.toast(f"Couldn't uninstall {label}; see the log")
                        return
                self.library.remove(pkg)
                self.toast(f"Uninstalled {label}")
            self.in_background(f"Uninstalling {pkg}", job)
        dialog.connect("response", on_response)
        dialog.present(self)

    # ---- preferences, about, window state -------------------------------

    def show_preferences(self):
        PreferencesDialog(self).present(self)

    def show_about(self):
        about = Adw.AboutDialog(application_name="ApkRun", version=VERSION,
                                application_icon=APP_ID,
                                comments="Run Android apps in their own windows with Waydroid, "
                                         "and keep their data between runs.",
                                release_notes_version="1.3",
                                release_notes=(
                                    "<ul>"
                                    "<li>Import: pick photos, videos or any other files (or "
                                    "drop them on the window) and they're copied into Android. "
                                    "Photos and videos land in the gallery's camera roll, music "
                                    "in Music, everything else in Downloads.</li>"
                                    "<li>Webcam picture adjusts itself: automatic contrast and "
                                    "color as the light changes, with a switch in Preferences "
                                    "that works live.</li>"
                                    "<li>Setting up Waydroid works on Fedora, and skips "
                                    "installing when Waydroid is already there.</li>"
                                    "</ul>"
                                    "<p>1.2</p>"
                                    "<ul>"
                                    "<li>Fixes ARM apps that crash right after opening (FaceApp "
                                    "14, for example) by hiding the host CPU's cache details from "
                                    "Android. Added automatically with a translation layer, with "
                                    "a switch in Preferences, Android.</li>"
                                    "<li>Switching between libndk and libhoudini is one step: "
                                    "Install removes the other layer first.</li>"
                                    "<li>The translation layer shown in Preferences is the one "
                                    "Android actually uses, not leftover files of an old one.</li>"
                                    "<li>Android settings menu: every page of Android's "
                                    "own Settings, one click away in its own window.</li>"
                                    "<li>Experimental webcam support (Preferences, Android, "
                                    "Camera). Apps see the webcam as a front camera; on KDE a "
                                    "live preview still restarts Waydroid's display.</li>"
                                    "<li>New app icon.</li>"
                                    "</ul>"))
        about.present(self)

    def show_shortcuts(self):
        dialog = Adw.AlertDialog(
            heading="Keyboard shortcuts",
            body="Ctrl+O\tOpen an APK\nCtrl+I\tImport photos, videos and files\n"
                 "Ctrl+,\tPreferences\nCtrl+L\tShow or hide the log\n"
                 "Ctrl+Q\tQuit")
        dialog.add_response("close", "Close")
        dialog.present(self)

    def toggle_log(self):
        self.expander.set_expanded(not self.expander.get_expanded())

    def arm_layer(self):
        layer = self.settings["arm_layer"]
        return Waydroid.cpu_translation_default() if layer == "auto" else layer

    def confirm_arm(self, call, parent):
        layer = self.arm_layer()
        if call == "install":
            heading = f"Install ARM translation ({layer})?"
            body = ("This downloads the community waydroid_script project from GitHub and runs it "
                    "as root to patch Android's system image, then restarts Android. It is not "
                    "made by Waydroid or ApkRun, so only continue if you are comfortable with that. "
                    "If you have the waydroid-script-git package from the AUR, that copy is used instead.\n\n"
                    "If the other layer is installed, it is removed first. The CPU cache fix for "
                    "ARM apps is added too.")
            verb = "Install"
        else:
            heading = f"Remove ARM translation ({layer})?"
            body = "ARM-only apps will stop working. Android restarts afterwards."
            verb = "Remove"
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("go", verb)
        dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_d, resp):
            if resp != "go":
                return
            self.expander.set_expanded(True)

            def job():
                if not Waydroid.installed() or not Waydroid.initialized():
                    self.toast("Set up Waydroid first")
                    return
                if self.run_helper("arm", call, layer):
                    # Restart so Android picks up the changed system overlay.
                    Waydroid.stop_session()
                    self.toast("ARM translation installed" if call == "install"
                               else "ARM translation removed")
                else:
                    self.toast("ARM translation change failed; see the log")
            self.in_background(f"ARM translation: {call} {layer}", job)
        dialog.connect("response", on_response)
        dialog.present(parent)

    def on_close(self, *_):
        if not self.size_locked and not self.is_maximized() and self.get_width() > 0:
            self.settings.values["window_width"] = self.get_width()
            self.settings.values["window_height"] = self.get_height()
            self.settings.save()
        if self.settings["stop_on_quit"] and shutil.which("waydroid"):
            subprocess.Popen(["waydroid", "session", "stop"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            subprocess.Popen(["systemctl", "--user", "stop", Webcam.UNIT], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        return False

    # ---- global actions -----------------------------------------------

    def full_ui(self):
        self.in_background("Showing Android screen",
                           lambda: self.ready_android() and Waydroid.show_full_ui())

    def stop(self):
        self.in_background("Stopping Android", lambda: (Waydroid.stop_session(), Webcam.stop(),
                                                       self.toast("Android stopped")))

    # ---- Google Play --------------------------------------------------

    def play_switch(self):
        if Waydroid.has_google_play():
            self.toast("Android already has Google Play")
            return
        if not Waydroid.initialized():
            self.toast("Set up Waydroid first")
            return
        dialog = Adw.AlertDialog(
            heading="Switch to Google Play?",
            body="This downloads Android with Google Play (about 1.2 GB) and restarts Android. "
                 "Your installed apps and their data are kept, and a full backup of the "
                 "data is saved first.\n\nAfterwards you register this device with Google "
                 "once, then sign in to the Play Store.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("switch", "Switch")
        dialog.set_response_appearance("switch", Adw.ResponseAppearance.SUGGESTED)

        def on_response(_d, resp):
            if resp != "switch":
                return
            self.expander.set_expanded(True)

            def job():
                Waydroid.stop_session()
                if not self.run_helper("gapps"):
                    self.toast("Switch failed; see the log")
                    return
                self.toast("Google Play installed")
                self._register()
            self.in_background("Switching to Google Play", job)
        dialog.connect("response", on_response)
        dialog.present(self)

    def play_register(self):
        if not Waydroid.has_google_play():
            self.toast("Switch to Google Play first")
            return
        self.in_background("Getting Google device ID", self._register)

    def _register(self):
        """Boot Android, read the GSF device ID and show the registration steps."""
        if not self.ready_android():
            return
        # Launching the Play Store wakes the container and makes GMS create its ID.
        Waydroid.launch("com.android.vending")
        if not self.run_helper("android-id"):
            self.toast("Couldn't read the device ID; see the log")
            return
        ids = [l.split("=", 1)[1] for l in self.helper_output if l.startswith("ANDROID_ID=")]
        if ids:
            GLib.idle_add(self.show_register_dialog, ids[0])

    def show_register_dialog(self, android_id):
        url = "https://www.google.com/android/uncertified"
        dialog = Adw.AlertDialog(
            heading="Register with Google",
            body="Google blocks the Play Store on devices it doesn't know. To allow it:\n\n"
                 "1. Press “Copy ID and Open Page” and sign in with your Google account.\n"
                 "2. Paste the ID below into the page and press Register.\n"
                 "3. Wait 5–10 minutes, then choose “Stop Android” and open the Play Store.\n\n"
                 "Sign-in errors right after registering are normal; give it a few minutes.",
        )
        id_label = Gtk.Label(label=android_id, selectable=True)
        id_label.add_css_class("title-2")
        id_label.add_css_class("monospace")
        dialog.set_extra_child(id_label)
        dialog.add_response("close", "Close")
        dialog.add_response("open", "Copy ID and Open Page")
        dialog.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)

        def on_response(_d, resp):
            if resp == "open":
                self.get_clipboard().set(android_id)
                Gio.AppInfo.launch_default_for_uri(url, None)
        dialog.connect("response", on_response)
        dialog.present(self)

    def open_android_settings(self, intent):
        """Open one of Android's Settings pages (ANDROID_SETTINGS) in its own window."""
        label = next((lbl for _h, pages in ANDROID_SETTINGS for lbl, i in pages if i == intent),
                     "Android settings")

        def job():
            if not self.ready_android():
                return
            serial = Waydroid.adb_serial()
            if not serial:
                self.log("Android settings open through adb. " + Waydroid.adb_problem)
                self.toast("Couldn't open Android settings; see the log")
                return
            for attempt in range(2):
                # Settings reuses its open window; without clearing it, the old page stays on top.
                r = run(["adb", "-s", serial, "shell", "am", "start", "--activity-clear-task",
                         "-a", intent], timeout=30)
                out = (r.stdout + r.stderr).strip()
                if r.returncode == 0 and "Error" not in out and "Exception" not in out:
                    return
                if attempt == 0 and "DEAD_OBJECT" in out and self.recover_display():
                    serial = Waydroid.adb_serial() or serial
                    continue
                break
            self.log("\n".join(line for line in out.splitlines() if not line.startswith("\tat ")))
            self.toast(f"Couldn't open {label}")
        self.in_background(f"Opening Android settings: {label}", job)

    def open_play_store(self):
        if not Waydroid.has_google_play():
            self.toast("Switch to Google Play first (in this menu)")
            return
        self.in_background("Opening Play Store",
                           lambda: self.ready_android() and self._launch("com.android.vending"))

    def open_data_folder(self):
        # Waydroid's /data lives here and persists across runs (app internals need root).
        target = WAYDROID_DATA if WAYDROID_DATA.exists() else DATA_DIR
        Gio.AppInfo.launch_default_for_uri(target.as_uri(), None)


class ApkRunApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit())
        self.add_action(quit_action)
        for action, accel in (("app.quit", "<Control>q"), ("win.open-apk", "<Control>o"),
                              ("win.import-files", "<Control>i"),
                              ("win.preferences", "<Control>comma"),
                              ("win.toggle-log", "<Control>l")):
            self.set_accels_for_action(action, [accel])

    def do_startup(self):
        Adw.Application.do_startup(self)
        display = Gdk.Display.get_default()
        if display:
            Gtk.IconTheme.get_for_display(display).add_search_path(str(HERE / "icons"))
        Gtk.Window.set_default_icon_name(APP_ID)

    def do_activate(self):
        win = self.get_active_window() or MainWindow(self)
        win.present()

    def do_open(self, files, _n, _hint):
        self.do_activate()
        win = self.get_active_window()
        for f in files:
            if f.get_path() and f.get_path().lower().endswith(PACKAGE_EXTS):
                win.install_apk(Path(f.get_path()))
                break


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--webcam-feed":
        sys.exit(Webcam.feed_main(sys.argv[2], sys.argv[3]))
    sys.exit(ApkRunApp().run(sys.argv))
