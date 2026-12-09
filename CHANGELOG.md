# Changelog

All notable changes to Kindle for Linux are documented here.

## [v1.0.2] - 2026-12-09

### Improved
- **Hardware GPU rendering on NVIDIA desktops.** `emu_gpu()` now enables `-gpu host` on NVIDIA when the matching Flatpak `org.freedesktop.Platform.GL.nvidia-*` runtime is mounted (with automatic fallback to `swangle_indirect` if absent or if host rendering fails), slashing frame times and cutting Android cold boot by ~7–8 s on NVIDIA GPUs.
- **Lower input & display latency (H.264 @ 60 fps + async `KindleInput`).** Switched `scrcpy` video defaults from `vp8 / 16M / 30 fps` to `h264 / 12M / 60 fps` (roughly 2× faster software encoding on Android 15, using `org.gnome.Platform`'s built-in H.264 decoder), updated `constrainFlex()` in `scrcpy-server-secure` to round both odd widths and odd heights up to even for crisp 1:1 scaling, eliminated blocking `dumpsys window windows` calls during library scrolling and page turns in `KindleInput.java` via asynchronous window-state refreshes, and shortened synthetic tap holds from `40 ms` to `5 ms`.
- **Faster cold start.** Allowed up to 6 guest CPU cores on 6+ core hosts (`avd_cpu_cores()` synced into `config.ini` on cold boot), skipped the SwiftShader-only `FallbackHome` wait on `-gpu host`, tightened boot/connect/network poll intervals, batched Display 0 `wm density`/`wm size` updates into one `adb shell` call, and disabled additional unused Google/AOSP leaf apps (`android_trimmed=4`).
- **Default to Library instead of Home.** Cold starts now open Kindle directly onto its **Library** tab via Kindle's built-in `https://read.amazon.com/application/library` deep link (keeping warm handoffs like sign-in intact), so both opening the app and exiting a book land in your Library instead of Home.

### Fixed
- **`Ctrl+F` double-press opening Android's legacy search overlay.** Pressing `Ctrl+F` a second time while already in Kindle's library or in-book search bar no longer triggers Android's system `SearchDialog` overlay; instead it refocuses Kindle's search bar and selects all text (`Ctrl+A`) so typing immediately replaces the current search term.
- **False permanent software-GPU fallback on QEMU write-lock collisions.** Recognized QEMU's `Failed to get "write" lock` message in `emu_lock_error()` so a transient lock during restart retries instead of setting `emu_gpu_fallback=1`.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v1.0.1...v1.0.2

## [v1.0.1] - 2026-12-09

### Fixed
- **Blurry book covers in the Library grid.** Android's hidden Display 0 was shrunk to `160x100` (`200×200`, Android's `small` phone bucket), causing Kindle to cache `100×150` phone-sized grid covers instead of tablet covers and making Pixel Launcher crash-loop. Display 0 is now kept at `600×800 dp` scaled to the active display density (Android's `large` bucket, strictly below `xlarge` so reader and UI font sizes stay unchanged).
- **Severely degraded (`16×24`) book covers with large Send to Kindle libraries.** Amazon's Kindle `8.160.1.0` default cover generator mutates its shared in-memory cover dimensions in-place by ~0.5–1 px per undownloaded personal document in a session, ratcheting `100×150` covers all the way down to `16×24` blobs during sync. Kindle for Linux now seeds a standard 320 dpi tablet cover floor (`336×504` small, `600×600` medium, `720×720` large) in `UserSettings.xml` and runs a one-time cache cleanup for existing installs so previously blurred covers re-fetch at full sharpness without touching downloaded books, reading progress, or sign-in.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v1.0.0...v1.0.1

## [v1.0.0] - 2026-12-02

First stable release of Kindle for Linux, verified across Arch/Hyprland (Omarchy), Fedora (GNOME and KDE Plasma with SELinux Enforcing), Ubuntu LTS (GNOME), and Linux Mint (Cinnamon X11) on Intel, AMD, NVIDIA, and VM environments.

### Fixed
- **Fedora / SELinux Enforcing software-rendering crash.** Switched software GPU rendering from legacy `swiftshader_indirect` (which triggered `execheap` `SIGSEGV` crashes under `selinuxuser_execheap=off` on Fedora, RHEL, Bazzite, and Nobara) to modern ANGLE-on-SwiftShader (`swangle_indirect`), which boots faster and runs cleanly under SELinux Enforcing and on NVIDIA desktops.
- **Ubuntu AppIndicators broken tray icon (`...`).** Pointed the tray's `IconThemePath` directly to `.../share/icons/hicolor/symbolic/apps` so Ubuntu's `ubuntu-appindicators` extension (whose isolated `St.IconTheme` cannot walk `hicolor/` without an `index.theme`), Cinnamon, KDE Plasma, and Omarchy all render the symbolic Kindle tray icon cleanly.
- **Cold-boot startup race after reboot.** Added a brief confirmation retry in `emu_start` before declaring the emulator exited so a cold-cache `execve()` handoff from `emulator` to `qemu-system-x86_64-headless` never triggers a false *"Kindle couldn't start Android."* error or leaves an orphaned emulator behind.
- **Stale AVD lockfile PID collisions in Flatpak.** Cleared leftover `*.lock` files in the AVD directory before a fresh start when no emulator is running, preventing a low sandbox PID from colliding with an unrelated process after an unclean shutdown.
- **X11 taskbar and KDE Wayland window icons.** Bundled Kindle's rendered icon as `scrcpy.png` next to the portable `scrcpy` binary and set `GLib.set_prgname` / default GTK window icons so both the Setup window and Kindle's window show Kindle's icon instead of scrcpy's green Android icon or a generic gear on Cinnamon X11 and KDE Plasma.
- **Notification icon and auto-dismiss.** Desktop portal notifications now carry Kindle's app icon (fixing Cinnamon's fallback lightbulb), reuse a single ID for transient startup status toasts, and automatically dismiss *"Starting Kindle…"* once the first frame renders.
- **Setup failure dialog polish.** Only show the *Open APKMirror* / *Choose Kindle APK…* buttons on actual Kindle APK failures (not unrelated emulator errors where the opening banner happened to mention APKMirror), and auto-scroll the expanded Setup log to the latest error.

### Documentation
- Added a note in `README.md` for first-time `apt install flatpak` users on Ubuntu/Debian to log out and back in once so **Kindle** appears in the app menu (or run via `flatpak run`).
- Updated `README.md` and the install page to reflect cold-start behavior and removed obsolete `0.1.x` migration instructions.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.2.4...v1.0.0

## [v0.2.4] - 2026-12-02

### Added
- **System tray icon & automatic idle stop.** While Android stays paused in memory between opens, Kindle now shows a symbolic tray icon (*Open Kindle* / *Quit Kindle*) on desktops with a system tray (Omarchy/Waybar, KDE, Cinnamon, Xfce, GNOME with AppIndicator). On desktops without a tray (stock GNOME), Android stops automatically after 10 minutes of being closed (`KINDLE_IDLE_STOP_MINUTES`, `0` to disable) and exposes a clean *Quit* action in GNOME's Background Apps list.
- **Smooth window transitions.** Switching from sign-in to your library or reconnecting after a dropped link now shows a dark/light-aware Libadwaita status card instead of a blank scrcpy disconnect screen.

### Improved
- **Live setup progress and dark-mode UI.** First-run setup now shows live progress across both downloads, checksum verification, and unpacking, keeps its window up until Kindle's window appears, and follows the desktop's dark theme on GNOME and other desktops (`Adw.init()`).
- **Sign-in fits floating desktops.** On floating desktops (GNOME, KDE, Cinnamon), Amazon's sign-in page now fits the smallest monitor so it displays 1:1 instead of being shrunk to fit.
- **Clearer cold-start notification.** Cold starts after installation now show *"Cold start — this might take about 20 seconds."* instead of saying it only happens the first time after login.
- **Relaunching while quitting works.** Opening Kindle again while a previous *Quit Kindle* is still powering Android off now queues the reopen instead of dropping it.

### Fixed
- **First-boot no-internet & false "already signed in" bug.** Fixed an Android 15 emulator Wi-Fi `dhcpclient` race that wiped IPv4 routes after boot (`ensure_android_network`), and verified sign-in state against Kindle's local account store (`map_data_storage.db`) plus online reachability instead of treating a missing button as already signed in.
- **Repeated mid-session crashes on first boot.** When Android 15's `CarrierConfigLoader` race leaves `eth0` down on first boot, `android_connect` now brings `eth0` up directly (`10.0.2.15`) with a scoped routing rule so scrcpy always gets the stable TCP adb link instead of falling back to the flaky vsock link, and `kindle` retries brief drops after a frame has rendered.
- **Cold-start blank/hanging window on SwiftShader (NVIDIA & VMs).** `emu_start` now waits for Android's post-boot `FallbackHome` transition to settle before opening a virtual display so a rapid tiling resize can't collide with it, and `watch_app` automatically reopens the window if a virtual display fails to produce its first frame within 10 seconds.
- **AVD lock retry false GPU fallback.** Recognized emulator 37.3.10's `"Another emulator instance is running"` message so retrying a brief shutdown lock never permanently downgrades to software rendering (`emu_gpu_fallback=1`).

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.2.3...v0.2.4

## [v0.2.3] - 2026-11-30

### Improved
- **You know how long Kindle takes to open.** Setup's window, the README and the install page now say that the first open is slow only once (setup takes a few minutes, mostly its 2 GB download), and that afterwards Kindle opens in about 20 seconds the first time after you log in, while Android starts, and in about a second every other time.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.2.2...v0.2.3

## [v0.2.2] - 2026-11-30

*(v0.2.1 was tagged, but its release stopped before publishing anything: the Flatpak repository, restored from git, lacked OSTree's empty directories. v0.2.2 is the same changes with that fixed.)*

### Improved
- **Amazon's sign-in fills Kindle's window.** The sign-in screen can't follow the window (Amazon rejects the device registration if its page is recreated midway), so it had a fixed 900x1100 dp shape, shrunk and letterboxed into tiled windows. It's now made the size of Kindle's window as it last was (recorded when the window closes), or right after setup the size the setup window had (tiling desktops open Kindle in its place), so the page shows 1:1, sharp, without bars. Right after setup, the setup window also tells Kindle the desktop's real scale, so on Hyprland it needn't measure it with a window of its own.

- **Signing in again just works.** If you sign out in Kindle and then sign in, Amazon's page used to show black (Android blanks it in Kindle's normal window), and the only way out was the menu entry's Sign in to Amazon action, which some launchers (Omarchy's, for one) don't show. Kindle now notices its sign-in page and reopens in sign-in mode by itself.
- **Sign-in no longer stalls behind a crash dialog.** Android's own screen is kept tiny, where the Pixel Launcher crashes; its "keeps stopping" dialog then covered Kindle where sign-in looks for Amazon's button, so sign-in searched for nearly a minute and gave up. Android's crash dialogs are now off (`hide_error_dialogs`).
- **A reopened window's watcher looks at its own screen.** After the window reopened (a dropped connection, or the switch to sign-in), the watcher read the previous window's screen from the log, so it could neither notice Kindle being closed nor its sign-in page.

### Fixed
- **Android starting while another copy was still shutting down no longer switches to software rendering for good.** The emulator then quits at once ("Running multiple emulators with the same AVD"), and that was taken for a GPU failure. It now waits a moment and starts again, as it was.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.2.0...v0.2.2

## [v0.2.0] - 2026-11-30

### Changed
- **Kindle for Linux is a Flatpak only.** The `.deb`, `.rpm`, AUR/Arch and tarball packages and the Waydroid backend are gone. Waydroid needed binder, root changes to the host (Waydroid itself, its images, firewall rules for ufw/firewalld, a systemd service, an ARM translation layer, an init service in its overlay) and a second code path, and couldn't run in a Flatpak. The Flatpak runs Android in Google's emulator inside its own folder: nothing on the host changes, and no password is needed.

### Added
- **Automatic updates.** Kindle for Linux now has its own signed Flatpak repository on GitHub Pages (`https://andrew-behery.github.io/kindle-for-linux/repo/`). Install with `flatpak install --user --from https://andrew-behery.github.io/kindle-for-linux/kindle-for-linux.flatpakref`; installing it (or a release's `.flatpak` bundle, which now records the repository) adds the repository as the update source, so `flatpak update`, GNOME Software and KDE Discover bring new versions. 0.1.x bundles didn't: switch once with `flatpak uninstall --user io.github.andrew_behery.KindleForLinux`, then install from the `.flatpakref` (your Android, books and sign-in are kept).

### Improved
- **Opens about 3 s sooner after a cold start** (Android off: 21.5-22.7 s -> 18.4-19.4 s measured on a Ryzen 7 4700U). Right after boot, Android's network comes up a moment later, and `adb connect` to the forwarded adbd port hung for its whole 5 s timeout before falling back to the emulator's own link, which can drop under load. It now waits for the network (1-2 s) and connects, so the first window also gets the reliable link.
- **170 MB less disk:** the emulator's ARM, 32-bit x86 and RISC-V QEMU builds, never used by the x86_64 device, are removed (also from existing installs, at the next start).

### Fixed
- The Flatpak app's own setup check needed a state key the new setup no longer writes; a fresh install would have gone back to setup on every open.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.11...v0.2.0

## [v0.1.11] - 2026-11-30

### Fixed
- **Blurry text in the Flatpak on scaled (HiDPI) displays:** scrcpy 5.0.1 sized Kindle's window, and so Android's screen, in logical pixels and stretched the picture to the screen's real pixels (1.6× on a 1.6-scaled display). The Flatpak now builds scrcpy's client from its v5.0.1 source with scrcpy's own fix ([#7096](https://github.com/Genymobile/scrcpy/issues/7096), [#7122](https://github.com/Genymobile/scrcpy/pull/7122), merged upstream but not released yet), which sizes it in real pixels, so Kindle is drawn 1:1 at 160 × the scale (e.g. 929×957 at density 256 for a 581×598 window at 1.6). It uses the runtime's SDL3 and FFmpeg; adb and scrcpy's server still come from the scrcpy release.
- **The Flatpak on Hyprland knows the real scale:** Hyprland hides `xdg-output` from sandboxed apps, so GDK only sees whole-number scales (2 for 1.6). The Flatpak app now measures the scale once per monitor layout with a 1×1, non-resizable (so floating) window shown for a moment (it gets the real scale through `wp-fractional-scale`), and keeps it in `display-scale.json` in its state folder.
- **Green band along the top of Kindle's window, colors out of line with the picture:** whenever the window's height was an odd number of pixels, Android 15's software VP8 encoder (`C2SoftVpxEnc`) put the picture's color (chroma) planes where an even height would have them, while its libvpx read them one row earlier. The top four rows lost their blue component and showed green, and the rest of the colors sat a few pixels below the picture. It affected the emulator (the Flatpak and the native packages' emulator backend). The patched scrcpy server now rounds a flex display's height up to even; the client draws it unscaled, so the extra row is cut off at the bottom of the window and the picture stays pixel-exact. The sign-in screen's fixed size is even too, and with a distro scrcpy that can't use the patched server, Kindle asks scrcpy for even sizes (`--min-size-alignment=2`).

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.10...v0.1.11

## [v0.1.10] - 2026-11-30

### Fixed
- **Kindle twice too big in the Flatpak on Hyprland:** Hyprland hides the `xdg-output` protocol from sandboxed apps, so inside the Flatpak SDL silently turned off its real-pixel mode (`SDL_VIDEO_WAYLAND_SCALE_TO_DISPLAY`) and GDK reported each display's whole-number scale (2 for 1.6). Kindle's window was measured in desktop pixels but drawn at density 160 × 2 = 320, so every button and line of text came out at twice the intended size. The Flatpak app now checks whether `xdg-output` is available (`KINDLE_REAL_PIXELS`). When it isn't, Kindle uses density 160 in desktop pixels, which is the right size at any display scale. Text is slightly softer than in the native packages because the compositor scales the window up. Desktops that offer `xdg-output` to Flatpak apps (GNOME, KDE, Sway) keep real pixels and sharp text.
- **Flatpak on X11 follows Xft.dpi:** desktops that scale by font DPI (KDE, Xfce and Cinnamon on X11) now size Kindle like their other apps, not at GDK's whole-number window scale.
- **The Flatpak's GDK scale fallback in `lib.sh` works:** it never initialized GTK, so it always came back empty.
- `kindle --diagnostics` shows `window_pixels` (real or logical).

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.9...v0.1.10

## [v0.1.9] - 2026-11-30

### Fixed
- **Flatpak setup stuck at "Starting Android" on Wayland desktops:** the manifest granted `fallback-x11`, which hides X11 whenever Wayland is available, but the emulator's host-GPU renderer draws through GLX (even with `-no-window`) and its bundled Qt has only the xcb plugin for the sign-in window. With no X display the renderer failed, and setup waited 5 minutes before failing with "Android didn't start". The Flatpak now grants `--socket=x11`; Kindle's window (scrcpy) and the setup window still use Wayland.
- **Emulator renderer failures no longer hang (`lib.sh`):** when `-gpu host` can't start its renderer, QEMU keeps running without booting, so the SwiftShader fallback (which only ran when the emulator quit) never kicked in. `emu_start` now spots the failure in `emulator.log`, stops that emulator, and retries with SwiftShader at once, including for a stuck emulator left over from an earlier attempt.
- **`emu_gpu` picks SwiftShader when there's no X display**, rather than a `-gpu host` that can't draw.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.8...v0.1.9

## [v0.1.8] - 2026-11-29

### Added
- **Flatpak support (`io.github.andrew_behery.KindleForLinux`, x86_64):**
  - Prebuilt single-file `.flatpak` bundle (`kindle-for-linux-0.1.8-x86_64.flatpak`) published on GitHub Releases alongside `.deb`, `.rpm`, Arch, and tarball packages, plus a local build script (`./packaging/flatpak/build.sh [--install]`).
  - Flatpak manifest built on the GNOME 50 runtime (`org.gnome.Platform` 50), bundling `libmd`, `libbsd` (required by Google's Android emulator), and pinned checksum-verified `scrcpy 5.0.1` + `adb` + patched `scrcpy-server-secure`.
  - Single-instance Flatpak controller (`packaging/flatpak/kfl-flatpak-app.py`) using `Gio.Application`, the XDG Background portal, and a per-app control socket so the paused Android emulator survives between window closes (~1 s reopen) instead of being terminated by Flatpak's PID namespace, while forwarding subsequent launches, desktop actions (*Sign in to Amazon*, *Run setup*, *Stop Android*), and CLI flags (`--status`, `--stop`, `--diagnostics`, `--verify`, `--density`, `--uninstall`, `--sign-in`, `--setup`) into the running instance.
  - Native GTK4 / Libadwaita first-run setup window inside Flatpak with live progress, expandable log output, an APKMirror link, and a FileChooser portal button (*Choose Kindle APK…*) for local APKs.
  - Portal-backed `notify-send` shim (`packaging/flatpak/notify-send-portal`) using `org.freedesktop.portal.Notification`, plus Flatpak desktop entry, D-Bus service, and AppStream metainfo.
- **`install.sh --no-launch`** flag to complete setup without immediately opening Kindle (used by the Flatpak setup GUI).
- **`KINDLE_DISPLAY_SCALE` override** and GDK4 monitor scale detection fallback in `lib.sh` so HiDPI scaling works inside Flatpak without host compositor CLI tools.
- **Flatpak unit tests** (11 new checks in `tests/run.sh`, bringing the suite to 67 passing checks) and automated Flatpak bundle build, smoke test, and release publishing in GitHub Actions.

### Changed
- **Sandboxed runtime isolation (`lib.sh`, `install.sh`, `kindle`, `uninstall.sh`, `verify.sh`):**
  - Detects Flatpak via `in_flatpak()`, forces the `emulator` backend (rejecting `KINDLE_BACKEND=waydroid` with a clear explanation), resolves bundled `/app/lib/kindle-for-linux/scrcpy` and `/app/share/kindle-for-linux`, and falls back `STATE_DIR` under `XDG_DATA_HOME/state` on Flatpak < 1.15.
  - Uses isolated loopback ports in Flatpak (`ANDROID_ADB_SERVER_PORT=5041`, `EMU_CONSOLE_PORT=5594`) so a Flatpak install can coexist cleanly with a native install.
  - Shows a clear host `/dev/kvm` permission command inside Flatpak instead of attempting `sudo` inside the sandbox.
  - Calls `sync` after Android orientation/permission setup in `install.sh`, runs `--setup` directly without a host terminal in Flatpak, uses `exec` for post-sign-in handoff in Flatpak, and reports `flatpak=yes/no` in `kindle --diagnostics`.
- **Documentation (`README.md`):** Updated install instructions and release download links to `v0.1.8`, including direct Flatpak bundle installation, usage, image-based distro guidance, uninstall, and sandbox file paths.

### Fixed
- **CI:** Installed `util-linux` in the Fedora container smoke test so `su` is available for non-root package checks.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.7...v0.1.8

## [v0.1.7] - 2026-11-27

- Hardened Waydroid setup and recovery for stuck `netd`, added `install.lock`, automatic Android restart/retry on boot networking failures, `--diagnostics`, bug report template, offline unit test suite (`tests/run.sh`), expanded CI matrix, and weekly APKMirror check workflow.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.6...v0.1.7

## [v0.1.6] - 2026-11-27

- Added desktop keyboard and mouse bindings for Kindle (`KindleInput` in patched `scrcpy-server`): `Ctrl+F` search, animated page turns via wheel/arrows/Page Up/Down/Space, right-click press-and-hold menu/selection, `Esc` to close menus/dialogs, `Shift+wheel` horizontal scroll, and mouse back button.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.5...v0.1.6

## [v0.1.5] - 2026-11-27

- Fixed flex-display resize crashes, improved VM/emulator resource usage, and hardened helper scripts.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.4...v0.1.5

## [v0.1.4] - 2026-11-27

- Fixed cold-start race, Waydroid sign-in loop, VM GPU check, text sharpness, and book font scaling.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.3...v0.1.4

## [v0.1.3] - 2026-11-26

- Close Kindle's window automatically if you back out of the app on Android.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.2...v0.1.3

## [v0.1.2] - 2026-11-26

- Emulator: forward `adbd` over QEMU TCP instead of `virtio-vsock`.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.1...v0.1.2

## [v0.1.1] - 2026-11-26

- Reopen Kindle's window automatically when the emulator's `adb` link drops momentarily.

**Full Changelog**: https://github.com/andrew-behery/kindle-for-linux/compare/v0.1.0...v0.1.1

## [v0.1.0] - 2026-11-26

- Initial packaged release (`.deb`, `.rpm`, Arch `.pkg.tar.zst`, `PKGBUILD`, and universal `.tar.gz`).
