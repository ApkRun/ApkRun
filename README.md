# ApkRun

Run Android apps on Linux in their own windows. Open an APK, XAPK, APKM or APKS file and ApkRun installs it into [Waydroid](https://waydro.id), starts it in a normal desktop window, and keeps its data between runs.

![ApkRun main window](docs/screenshot.png)

## Download

Get `ApkRun-<version>.run` from the [Releases page](https://github.com/ApkRun/ApkRun/releases). It's a single file that contains the whole app.

```sh
chmod +x ApkRun-1.3.run      # browsers drop the "executable" flag on downloads
./ApkRun-1.3.run             # start ApkRun
./ApkRun-1.3.run --install   # optional: add it to your app menu and open .apk files with it
```

Other options: `--uninstall` (keeps your apps and backups), `--extract DIR` (unpack the source to read it), `--version`.

To check your download: `sha256sum -c ApkRun-1.3.run.sha256`

## What it does

- **Installs app packages:** plain APKs and split bundles (XAPK, APKM, APKS), including OBB data. It picks the right builds for your CPU.
- **One window per app:** each Android app gets its own desktop window, and mouse clicks act as touches.
- **Import photos, videos and files:** choose "Import photos and files…" in the menu, or drop files on the window. Photos and videos go to the gallery's camera roll, music to Music, and everything else to Downloads. Existing files are never overwritten.
- **Your library:** installed apps are listed with back up, restore, reinstall and uninstall. It can back up an app's data automatically before anything risky.
- **Sets up Waydroid:** it can install Waydroid on Arch and Fedora and download the Android image.
- **ARM apps on x86 PCs:** installs the libndk or libhoudini translation layer through the community [waydroid_script](https://github.com/casualsnek/waydroid_script).
- **Google Play:** switches Android to the Google Play image and helps register the device with Google.
- **Android settings menu:** opens about 30 Android settings pages directly from the menu.
- **Compatibility fixes:** a CPU cache fix for newer ARM apps that crash under translation.
- **Developer mode:** run adb commands, save logcat, take screenshots, set install flags, reinstall automatically when an APK changes, change display density and Waydroid properties.
- **Webcam (experimental):** passes a host camera to Android, with automatic brightness, contrast and color correction. Camera previews can still crash Waydroid's display on KDE, so it's off by default.

## Requirements

- Linux with a **Wayland** session (Waydroid needs one)
- **Waydroid**. ApkRun can install it on Arch and Fedora. Elsewhere, follow [Waydroid's install guide](https://docs.waydro.id/usage/install-on-desktops).
- **Python 3.11+, PyGObject, GTK 4 and libadwaita 1.6+**. Ubuntu 24.04 ships libadwaita 1.5, which is too old.

| Distro | Command |
|---|---|
| Arch, CachyOS, Manjaro | `sudo pacman -S --needed python-gobject gtk4 libadwaita` |
| Debian 13, Ubuntu 24.10+ | `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1` |
| Fedora | `sudo dnf install python3-gobject gtk4 libadwaita` |
| openSUSE Tumbleweed | `sudo zypper install python3-gobject typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1` |

Optional: `adb` (android-tools) for importing files and for developer features, and `ffmpeg` for the webcam.

It's developed and tested on CachyOS with KDE Plasma on Wayland. Reports from other setups are welcome in [Issues](https://github.com/ApkRun/ApkRun/issues).

## About root access

Some jobs need root: setting up Waydroid, backing up and restoring app data, switching Android images, and the compatibility fixes. ApkRun runs these through its small helper script, [`apkrun-helper`](apkrun-helper), using `pkexec`, so your system asks for your password each time. The helper checks every argument it gets and only reads or writes backups inside ApkRun's own folder. You can read it before running anything.

## Running from source

```sh
git clone https://github.com/ApkRun/ApkRun
cd ApkRun
./apkrun.py           # run it directly
./install.sh          # or add this folder's copy to your app menu
./build.sh            # build dist/ApkRun-<version>.run
```

## License

[GPL-3.0](LICENSE). ApkRun isn't affiliated with Waydroid or Google.
