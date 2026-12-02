# Kindle for Linux

The real **Kindle Android app** on any Linux desktop, in its own window, with your Amazon library,
your **Send to Kindle documents** and your reading position synced with your other devices.

Amazon makes no Kindle app for Linux. The web reader (read.amazon.com) can't open Send to Kindle
documents, and Kindle for PC doesn't run under Wine (2.2+ crash in Amazon's anti-tamper code,
2.1 crashes opening books, 1.x can no longer register; Amazon retired it on June 30, 2026).
This runs Amazon's own Android app, unmodified, with no DRM removal, in Google's Android emulator
(using KVM), packaged as a Flatpak.

Kindle's window comes from [scrcpy](https://github.com/Genymobile/scrcpy): Android draws Kindle on
a virtual screen that follows the window, so Kindle fills it whether it's tiled, side by side or
fullscreen, with sharp text on scaled displays. And it works like a desktop app: the mouse wheel and
the keyboard turn pages, Ctrl+F searches, right-click opens Kindle's menu for a word, Esc closes
menus (see [Use](#use)).

*Not affiliated with Amazon. Kindle is a trademark of Amazon.com, Inc.*

## Install

You need [Flatpak](https://flatpak.org/setup/) (already there on Fedora, Linux Mint, Pop!_OS and
others; `sudo apt install flatpak` on Debian and Ubuntu, `sudo pacman -S flatpak` on Arch). Then:

```sh
flatpak install --user --from https://andrew-behery.github.io/kindle-for-linux/kindle-for-linux.flatpakref
```

and open **Kindle** from your app menu. That's all: the GNOME runtime it runs on comes from
[Flathub](https://flathub.org), which Flatpak adds by itself if it isn't set up yet.

The first open shows a setup window: it downloads Google's Android emulator and Android (about
2 GB), sets them up, downloads the Kindle app and opens Amazon's sign-in. **All you do by hand is
sign in.** No Google account, no Play Store, no password for your computer: everything stays in
the Flatpak's own folder.

**The first open is slow, but only once.** Setup takes a few minutes (about 3 on a fast
connection; most of it is the download). After that, Kindle opens in about 20 seconds the first
time after you log in, while Android starts, and in about a second every other time (see
[Use](#use)).

*Prefer a file? Each [release](https://github.com/andrew-behery/kindle-for-linux/releases) has the
`.flatpak` bundle: `flatpak install --user kindle-for-linux-<version>-x86_64.flatpak`. It sets up
updates the same way. ([Changelog](CHANGELOG.md).)*

### Updates

Installing (from the `.flatpakref` or the bundle) adds Kindle for Linux's own Flatpak repository
(`https://andrew-behery.github.io/kindle-for-linux/repo/`, signed) to your computer as the app's
update source. New versions then arrive with everything else:

- **GNOME Software and KDE Discover** install Flatpak updates automatically (when automatic
  updates are on in their settings), or show them under Updates.
- **Anywhere else** (Hyprland, Sway, Omarchy and other setups without a software center), run
  `flatpak update`, or let a timer do it, for example a systemd user timer running
  `flatpak update --user --noninteractive`.

Your books, sign-in and settings are kept across updates.

**Coming from version 0.1.x?** Those bundles didn't know where updates come from. Switch once;
your Android, books and sign-in are kept (only `--delete-data` would remove them):

```sh
flatpak uninstall --user io.github.andrew_behery.KindleForLinux
flatpak install --user --from https://andrew-behery.github.io/kindle-for-linux/kindle-for-linux.flatpakref
```

## How setup works

1. Checks your computer: x86_64 with KVM, enough memory and disk.
2. Downloads Google's Android emulator and its Android 15 "Google APIs" image (about 2 GB, pinned
   and checksum-verified; Google's Google-free images can't run ARM apps, and Kindle only ships
   ARM code), and switches off the Google apps and services Kindle doesn't need.
3. Tunes Android for reading: no animations, no screen sleep, light or dark like your desktop,
   and paused (no CPU use) whenever Kindle's window is closed (see [Use](#use) for how its
   memory is freed).
4. **Downloads Kindle** (Google Play's build, mirrored by
   [APKMirror](https://www.apkmirror.com/apk/amazon-mobile-llc/amazon-kindle/)), **checks it's signed
   with Amazon's Kindle certificate**, and installs it. Amazon's 14.x builds, which other stores
   carry, are its Fire tablet version, which ordinary Android refuses to install.
5. Opens Amazon's sign-in. Once you're signed in, Kindle reopens with your library. Ctrl+V pastes
   there (from a password manager, say). To sign in again later, use the menu entry's **Sign in to
   Amazon** action.

Google's emulator and image come under the
[Android SDK License](https://developer.android.com/studio/terms). Already have the Kindle APK? The
setup window's **Choose Kindle APK…** button uses it instead (same checks).

Kindle's window uses scrcpy with a few changes. Its client (the window) is built from scrcpy's
v5.0.1 source with scrcpy's own fix for blurry virtual displays on HiDPI screens, which isn't in a
scrcpy release yet ([`packaging/flatpak/scrcpy-physical-pixels.patch`](packaging/flatpak/scrcpy-physical-pixels.patch):
four upstream commits, unchanged). Its server, inside Android, has
[`scrcpy-server/secure-display.patch`](scrcpy-server/secure-display.patch) (built from scrcpy's
tagged source by [`scrcpy-server/build.sh`](scrcpy-server/build.sh)): Kindle's desktop keys and
mouse buttons (`KindleInput.java`, see [Use](#use)), a fix for fast window resizes on Android 14/15,
an even picture height (Android 15's VP8 encoder shifts the colors of odd-height pictures), and a
secure screen for signing in. Amazon marks its sign-in page as secure, and Android blanks secure
pages out of screen captures, which is what Kindle's window shows. So for signing in, the server
runs as Android's system user (via `adb root`) and marks its screen secure. The system user can't
use Android's clipboard, so that's only until you're signed in. Where it isn't possible, signing in
happens in a separate window showing Android's own screen.

## Use

Open **Kindle** from your app menu. Its menu entry also has **Sign in to Amazon**, **Run setup**
and **Stop Android (free memory)**.

- The first open after logging in starts Android in the background (about 20 s, a bit longer in a
  power-saving mode; the same after **Stop Android**). After that, Android stays loaded but paused
  while Kindle is closed, so it reopens in about a second.
- Paused, Android uses no CPU but still holds 2–3 GB of memory, so it never stays there unseen:
  - **With a tray** (KDE, Cinnamon, XFCE, Ubuntu, Omarchy, and other desktops whose panel or bar
    shows app icons), Kindle's icon is in it while Android is loaded. Click it to open Kindle;
    its menu's **Quit Kindle** shuts Android down and frees the memory.
  - **Without one** (GNOME as it comes on Fedora, Debian and others), Android stops by itself
    10 minutes after you close Kindle. Until then Kindle is listed under **Background Apps** in
    GNOME's quick settings, and its close button there quits it the same way. To keep Android
    paused longer, or never stop it:
    `flatpak override --user --env=KINDLE_IDLE_STOP_MINUTES=60 io.github.andrew_behery.KindleForLinux`
    (`0` = never).
- Kindle is light or dark like your desktop, and switches when your desktop does. It's read from
  the desktop portal, so it works on GNOME, KDE, Hyprland, Sway and others.
- Kindle takes desktop keys and mouse buttons:

  | | |
  |---|---|
  | Ctrl+F | Search your library, or the book you're reading |
  | Mouse wheel, Page Up / Page Down, arrow keys, Space / Shift+Space | Turn pages in a book, one per key press or wheel flick |
  | Right-click | Kindle's menu for what's under the pointer: in a book, select the word (highlight, note, copy, dictionary); drag with the right button held to select more |
  | Esc | Close what's open: a menu or dialog, the book's toolbar, a selection, search. It never closes your book |
  | Mouse back button | Back |
  | Shift+wheel | Scroll sideways (the rows of covers on Home) |
  | F11 | Fullscreen |
  | Ctrl+C / Ctrl+V | Copy and paste between Kindle and your other apps |

  Click the left or right edge of a page to turn it, or the middle for the book's toolbar.
- Everything in Kindle is sized like your other apps, and drawn in your screen's real pixels, so
  text stays sharp on scaled (HiDPI) displays. On Hyprland, which hides the `xdg-output` protocol
  from Flatpak apps, Kindle learns your scale the first time it opens on a monitor layout, from a
  1×1 window shown for a moment.

From a terminal, `flatpak run io.github.andrew_behery.KindleForLinux` opens Kindle, and takes:

| | |
|---|---|
| `--sign-in` | open Kindle at Amazon's sign-in page |
| `--density N` / `--density reset` | smaller or larger text and buttons everywhere (default 160 × your display's scale; e.g. `110` smaller, `200` larger) |
| `--stop` | shut Android down and free its memory |
| `--status` | whether Android is running, paused or stopped |
| `--setup [--apk FILE]` | run setup again |
| `--verify [--bench]` | check the install and show disk, memory and CPU use (`--bench` also times opening Kindle, cold and paused, and closes and reopens it) |
| `--diagnostics` | system, install and log details for a bug report (your home folder is shown as `~`) |
| `--uninstall` | remove Kindle for Linux's Android, Kindle and downloaded books |
| `--version` | the version |

## Requirements

| | |
|---|---|
| CPU | x86_64 with virtualization (Intel VT-x or AMD-V) turned on in the firmware; in a virtual machine, nested virtualization |
| KVM | `/dev/kvm` usable by you (most distros; otherwise setup shows the one command that fixes it) |
| GPU | any: your GPU draws Android where it can, or the CPU (SwiftShader) on NVIDIA and in VMs without 3D |
| Memory | 6 GB or more recommended, 4 GB minimum (Android holds 2–3 GB while it's loaded, open or paused; paused, Linux can compress it) |
| Disk | about 6 GB in your home folder |
| Desktop | Wayland or X11 |

## Uninstall

```sh
flatpak run io.github.andrew_behery.KindleForLinux --uninstall
flatpak uninstall --delete-data io.github.andrew_behery.KindleForLinux
```

The first removes Android, Kindle and your downloaded books; the second, the app. Its update
source goes with `flatpak remote-delete kindle-for-linux` (installed from the bundle instead:
`flatpak remotes` shows its name).

## Files

| | |
|---|---|
| `~/.var/app/io.github.andrew_behery.KindleForLinux/data/kindle-for-linux/` | the emulator and Android's image (`sdk/`), Android's data with Kindle and your books (`avd/`), the adb key (`adb/`), Kindle's icon |
| `~/.var/app/io.github.andrew_behery.KindleForLinux/.local/state/kindle-for-linux/` | `install.log`, `emulator.log`, `window.log`, and the setup state |

## Building

```sh
./packaging/flatpak/build.sh --install
```

builds the Flatpak from this folder and installs it for you (needs `flatpak-builder`, or Flathub's
`org.flatpak.Builder`). `./tests/run.sh` runs the tests.

## License

MIT ([`LICENSE`](LICENSE)). scrcpy, whose client and patched server Kindle's window uses, is
[Genymobile/scrcpy](https://github.com/Genymobile/scrcpy) under the Apache-2.0 license.
