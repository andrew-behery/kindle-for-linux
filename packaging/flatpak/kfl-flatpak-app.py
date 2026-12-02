#!/usr/bin/env python3
"""Single-instance Flatpak controller and GTK4/Adwaita setup GUI for Kindle for Linux.

Why this exists inside Flatpak:
1. Flatpak runs each invocation in a private PID namespace: when PID 1 exits, the kernel
   kills any detached background processes (including the paused Android emulator). Keeping
   this Gio.Application resident via hold() + the XDG Background portal lets Android stay
   paused in RAM between opens (~1 s reopen) while forwarding subsequent launches, desktop
   actions, and CLI commands (--status, --stop, --diagnostics, --verify) into the same
   running sandbox instance over D-Bus. Paused Android still holds 2-3 GB, so it's never
   left there unseen: Kindle's icon sits in the desktop's tray while Android is loaded (Quit
   Kindle frees it), and with no tray (stock GNOME) Android stops by itself
   KINDLE_IDLE_STOP_MINUTES (10) after the window closes. The "quit" action stops Android
   cleanly first; GNOME's Background Apps list uses it.
2. Host terminal emulators aren't reachable inside the sandbox, so first-run setup gets a
   native GTK4/Libadwaita progress window with a FileChooser portal button for local APKs.
3. Compositor CLI tools (hyprctl, swaymsg, kscreen-doctor, xrdb) aren't reachable inside
   the sandbox, so monitor scale is read natively via GDK4 (or, where the compositor hides
   xdg-output from sandboxed apps, measured once per monitor layout with a 1×1 window).
"""

from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time

APP_ID = os.environ.get("FLATPAK_ID") or "io.github.andrew_behery.KindleForLinux"
SHARE_DIR = os.environ.get("KFL_SHARE_DIR") or (
    "/app/share/kindle-for-linux"
    if os.path.isdir("/app/share/kindle-for-linux")
    else os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
)
KINDLE_BIN = os.path.join(SHARE_DIR, "kindle")
INSTALL_BIN = os.path.join(SHARE_DIR, "install.sh")
APKMIRROR_URL = "https://www.apkmirror.com/apk/amazon-mobile-llc/amazon-kindle/"

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
PCT_RE = re.compile(r"(\d+(?:\.\d+)?)%")
# A line that is only a progress bar: curl's "###   42.0%" (its last one ends with a newline, not
# a carriage return) and install.sh's unpacking percentages.
PROGRESS_LINE_RE = re.compile(r"^[#=>\-\s]*(\d+(?:\.\d+)?)%$")

STATELESS_FLAGS = {"--version", "-V", "--help", "-h"}
SYNC_CLI_FLAGS = {"--status", "--diagnostics", "--verify", "--density", "--uninstall"}


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def _ensure_flatpak_state_dir() -> None:
    """Older Flatpak (< 1.15) doesn't set XDG_STATE_HOME; keep state under XDG_DATA_HOME."""
    if os.environ.get("FLATPAK_ID") and not os.environ.get("XDG_STATE_HOME"):
        data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        os.environ["XDG_STATE_HOME"] = os.path.join(data_home, "state")


SCALE_FILE = "display-scale.json"


def _monitor_layout(disp) -> str:
    """The monitors as GDK sees them without xdg-output (connector, size, whole-number scale):
    a scale measured for one layout is kept until the layout changes."""
    mons = disp.get_monitors()
    parts = []
    for i in range(mons.get_n_items()):
        m = mons.get_item(i)
        g = m.get_geometry()
        parts.append(f"{m.get_connector() or i}:{g.width}x{g.height}@{m.get_scale_factor()}")
    return ";".join(parts)


def _measured_scale(layout: str) -> float | None:
    try:
        with open(os.path.join(_state_dir(), SCALE_FILE), encoding="utf-8") as f:
            data = json.load(f)
        scale = float(data["scale"])
        if data.get("monitors") == layout and 0.5 <= scale <= 8:
            return scale
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _save_measured_scale(layout: str, scale: float) -> None:
    path = os.path.join(_state_dir(), SCALE_FILE)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"monitors": layout, "scale": round(scale, 4)}, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


def _measure_scale_async(callback) -> None:
    """Learn the desktop's scale from a 1×1 window shown for a moment, then call callback(scale or
    None) on the main loop. A window gets its real (fractional) scale through the
    wp-fractional-scale protocol even where xdg-output is hidden. The window can't be resized, so
    tiling compositors float it instead of rearranging the others."""
    from gi.repository import GLib, Gtk

    win = Gtk.Window(title="Kindle", decorated=False, resizable=False, default_width=1, default_height=1)
    done = False

    def finish(scale: float | None) -> bool:
        nonlocal done
        if not done:
            done = True
            win.destroy()
            callback(scale if scale and scale > 0 else None)
        return False

    def check(*_args) -> None:
        surface = win.get_surface()
        scale = surface.get_scale() if surface is not None else 0
        if scale and abs(scale - round(scale)) > 1e-3:
            finish(scale)

    def on_map(_win) -> None:
        surface = win.get_surface()
        surface.connect("notify::scale", check)
        check()
        # A whole-number scale gets no fractional update: take it once the window has settled.
        GLib.timeout_add(400, lambda: finish(surface.get_scale()))

    win.connect("map", on_map)
    GLib.timeout_add(3000, lambda: finish(None))  # never shown
    win.present()


def _smallest_screen_px(mons) -> str:
    """The smallest width and height among the monitors, in real pixels ("WxH"), or "": a sign-in
    page that fits it fits wherever a floating desktop opens Kindle's window (KINDLE_SCREEN_PX,
    see sign_in_size in lib.sh). GDK's geometry is in its own units (logical on Wayland), times
    the scale it divided by."""
    sizes = []
    for i in range(mons.get_n_items()):
        m = mons.get_item(i)
        g = m.get_geometry()
        sc = m.get_scale() if hasattr(m, "get_scale") else m.get_scale_factor()
        if g.width > 0 and g.height > 0 and sc and sc > 0:
            sizes.append((int(g.width * sc + 0.5), int(g.height * sc + 0.5)))
    if not sizes:
        return ""
    return f"{min(w for w, _ in sizes)}x{min(h for _, h in sizes)}"


def _detect_display_env() -> dict[str, str]:
    return _display_env_and_layout()[0]


def _display_env_and_layout() -> tuple[dict[str, str], str | None]:
    """How big to draw Kindle, asked of GDK4 (main thread only), as environment for `kindle`, and
    the monitor layout whose scale still has to be measured (see _measure_scale_async), if any.

    KINDLE_DISPLAY_SCALE: the desktop's scale factor, from GDK. Kindle's window is in real pixels
    (the Flatpak's scrcpy is built with scrcpy's own fix, scrcpy-physical-pixels.patch), so
    `kindle` sets Android's density to 160 × this scale. Hyprland hides the xdg-output
    protocol from Flatpak apps, so there GDK sees only each output's whole-number scale (2 for
    1.6), and the scale measured by a window is used instead (2 until it has been measured). On
    X11 it's GDK's whole-number window scale or Xft.dpi / 96 (how KDE, Xfce and Cinnamon scale),
    whichever is larger.
    """
    env: dict[str, str] = {}
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return env, None
    try:
        import gi

        gi.require_version("Gdk", "4.0")
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gdk, Gtk

        try:
            gi.require_version("GdkWayland", "4.0")
            from gi.repository import GdkWayland
        except (ImportError, ValueError):
            GdkWayland = None
        if not Gtk.is_initialized():
            Gtk.init()
        disp = Gdk.Display.get_default()
        if not disp:
            return env, None
        wayland = GdkWayland is not None and isinstance(disp, GdkWayland.WaylandDisplay)
        query = getattr(GdkWayland.WaylandDisplay, "query_registry", None) if wayland else None
        if wayland and query is None:
            # The display was wrapped before GdkWayland was loaded, so PyGObject has no methods
            # for it: leave it to display_scale in lib.sh (a new process).
            return env, None
        mons = disp.get_monitors()
        if mons.get_n_items() <= 0:
            return env, None
        mon = mons.get_item(0)
        to_measure = None
        if wayland and not query(disp, "zxdg_output_manager_v1"):
            layout = _monitor_layout(disp)
            sc = _measured_scale(layout)
            if sc is None:
                sc = mon.get_scale_factor()
                to_measure = layout
        else:
            sc = mon.get_scale() if hasattr(mon, "get_scale") else mon.get_scale_factor()
        if not wayland:
            settings = Gtk.Settings.get_default()
            dpi = settings.get_property("gtk-xft-dpi") if settings else 0
            if dpi and dpi > 0:
                sc = max(sc or 1, round(dpi / 1024 / 96, 3))
        if sc and sc > 0:
            env["KINDLE_DISPLAY_SCALE"] = f"{sc:g}"
        screen = _smallest_screen_px(mons)
        if screen:
            env["KINDLE_SCREEN_PX"] = screen
        return env, to_measure
    except Exception:
        pass
    return env, None


def _state_dir() -> str:
    base = os.environ.get("XDG_STATE_HOME")
    if not base:
        if os.environ.get("FLATPAK_ID"):
            base = os.path.join(
                os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                "state",
            )
        else:
            base = os.path.expanduser("~/.local/state")
    return os.path.join(base, "kindle-for-linux")


def _data_dir() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "kindle-for-linux")


def _control_sock_path() -> str:
    """Shared per-app socket visible to all Flatpak sandbox instances of this App ID."""
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if rt and os.environ.get("FLATPAK_ID"):
        d = os.path.join(rt, "app", os.environ["FLATPAK_ID"])
        if os.path.isdir(d):
            return os.path.join(d, "control.sock")
    d = _state_dir()
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "control.sock")


def _send_sock_msg(conn: socket.socket, msg: dict) -> None:
    try:
        conn.sendall((json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8"))
    except OSError:
        pass


def _try_forward_to_primary(args: list[str]) -> int | None:
    """If a primary instance is already running, forward args over control.sock and stream output."""
    path = _control_sock_path()
    if not os.path.exists(path):
        return None
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(path)
    except OSError:
        sock.close()
        return None

    try:
        req = {"args": args, "scale": os.environ.get("KINDLE_DISPLAY_SCALE", "")}
        sock.sendall((json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8"))
        rc = 0
        with sock.makefile("r", encoding="utf-8", errors="replace") as reader:
            for line in reader:
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                kind = msg.get("t")
                if kind == "out":
                    sys.stdout.write(msg.get("d", ""))
                    sys.stdout.flush()
                elif kind == "err":
                    sys.stderr.write(msg.get("d", ""))
                    sys.stderr.flush()
                elif kind == "exit":
                    rc = int(msg.get("code", 0))
                    break
        return rc
    except Exception:
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _read_state() -> dict[str, str]:
    state: dict[str, str] = {}
    path = os.path.join(_state_dir(), "state")
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if "=" in line:
                    k, v = line.split("=", 1)
                    state[k] = v
    except OSError:
        pass
    return state


def needs_setup() -> bool:
    """The same check as needs_setup in `kindle`: setup finished, emulator and virtual device there."""
    state = _read_state()
    if not state.get("command"):
        return True
    emu = os.path.join(_data_dir(), "sdk", "emulator", "emulator")
    avd = os.path.join(_data_dir(), "avd", "Kindle.avd", "config.ini")
    return not (os.access(emu, os.X_OK) and os.path.isfile(avd))


def android_is_alive() -> bool:
    try:
        out = subprocess.check_output(
            [KINDLE_BIN, "--status"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=15,
        )
        return "RUNNING" in out or "FROZEN" in out
    except Exception:
        return False


def _portal_request_background(reason: str) -> None:
    """Ask xdg-desktop-portal to allow keeping the paused emulator in the background."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        token = f"kfl_bg_{os.getpid()}"
        opts = {
            "handle_token": GLib.Variant("s", token),
            "reason": GLib.Variant("s", reason),
            "autostart": GLib.Variant("b", False),
        }
        bus.call(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Background",
            "RequestBackground",
            GLib.Variant("(sa{sv})", ("", opts)),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
            None,
        )
    except Exception:
        pass


def _portal_set_status(message: str) -> None:
    """Update the desktop's background-app status text (portal v2+, best-effort)."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Background",
            "SetStatus",
            GLib.Variant("(a{sv})", ({"message": GLib.Variant("s", message)},)),
            None,
            Gio.DBusCallFlags.NONE,
            3000,
            None,
            None,
        )
    except Exception:
        pass


# --- Tray icon ---------------------------------------------------------------------------------
# Kindle's icon in the desktop's tray (KDE, Cinnamon, XFCE, Ubuntu's GNOME, Omarchy, waybar...)
# while Android is loaded, with Open Kindle and Quit Kindle: closing the window keeps Android in
# memory for a fast reopen, and the tray shows that and frees it. It's a StatusNotifierItem
# with a com.canonical.dbusmenu menu, on a D-Bus connection of its own, so closing that
# connection takes the icon out of every tray at once. Stock GNOME has no tray: there Android
# stops by itself a while after the window closes (see KindleFlatpakApp._schedule_idle_stop).

SNI_WATCHER = "org.kde.StatusNotifierWatcher"
SNI_IFACE = "org.kde.StatusNotifierItem"
SNI_PATH = "/StatusNotifierItem"
MENU_IFACE = "com.canonical.dbusmenu"
MENU_PATH = "/MenuBar"
IDLE_STOP_MINUTES = 10  # KINDLE_IDLE_STOP_MINUTES overrides; 0 = never

TRAY_OPEN, TRAY_QUIT = 1, 3
TRAY_MENU: tuple[tuple[int, dict], ...] = (
    (TRAY_OPEN, {"label": "Open Kindle"}),
    (2, {"type": "separator"}),
    (TRAY_QUIT, {"label": "Quit Kindle"}),
)

SNI_XML = """<node>
 <interface name="org.kde.StatusNotifierItem">
  <property name="Category" type="s" access="read"/>
  <property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="WindowId" type="i" access="read"/>
  <property name="IconName" type="s" access="read"/>
  <property name="IconPixmap" type="a(iiay)" access="read"/>
  <property name="OverlayIconName" type="s" access="read"/>
  <property name="AttentionIconName" type="s" access="read"/>
  <property name="AttentionMovieName" type="s" access="read"/>
  <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
  <property name="ItemIsMenu" type="b" access="read"/>
  <property name="Menu" type="o" access="read"/>
  <property name="IconThemePath" type="s" access="read"/>
  <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
  <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
  <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
  <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/></method>
  <signal name="NewTitle"/>
  <signal name="NewIcon"/>
  <signal name="NewToolTip"/>
  <signal name="NewStatus"><arg name="status" type="s"/></signal>
 </interface>
 <interface name="com.canonical.dbusmenu">
  <property name="Version" type="u" access="read"/>
  <property name="TextDirection" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="IconThemePath" type="as" access="read"/>
  <method name="GetLayout">
   <arg name="parentId" type="i" direction="in"/><arg name="recursionDepth" type="i" direction="in"/>
   <arg name="propertyNames" type="as" direction="in"/>
   <arg name="revision" type="u" direction="out"/><arg name="layout" type="(ia{sv}av)" direction="out"/>
  </method>
  <method name="GetGroupProperties">
   <arg name="ids" type="ai" direction="in"/><arg name="propertyNames" type="as" direction="in"/>
   <arg name="properties" type="a(ia{sv})" direction="out"/>
  </method>
  <method name="GetProperty">
   <arg name="id" type="i" direction="in"/><arg name="name" type="s" direction="in"/>
   <arg name="value" type="v" direction="out"/>
  </method>
  <method name="Event">
   <arg name="id" type="i" direction="in"/><arg name="eventId" type="s" direction="in"/>
   <arg name="data" type="v" direction="in"/><arg name="timestamp" type="u" direction="in"/>
  </method>
  <method name="EventGroup">
   <arg name="events" type="a(isvu)" direction="in"/><arg name="idErrors" type="ai" direction="out"/>
  </method>
  <method name="AboutToShow">
   <arg name="id" type="i" direction="in"/><arg name="needUpdate" type="b" direction="out"/>
  </method>
  <method name="AboutToShowGroup">
   <arg name="ids" type="ai" direction="in"/>
   <arg name="updatesNeeded" type="ai" direction="out"/><arg name="idErrors" type="ai" direction="out"/>
  </method>
  <signal name="ItemsPropertiesUpdated">
   <arg name="updatedProps" type="a(ia{sv})"/><arg name="removedProps" type="a(ias)"/>
  </signal>
  <signal name="LayoutUpdated"><arg name="revision" type="u"/><arg name="parent" type="i"/></signal>
 </interface>
</node>"""


def _idle_stop_minutes() -> int:
    """Minutes Android stays paused after the window closes when there's no tray; 0 = always."""
    raw = os.environ.get("KINDLE_IDLE_STOP_MINUTES", "")
    return int(raw) if raw.isdigit() else IDLE_STOP_MINUTES


def _menu_props(item_id: int, names: list[str] | tuple = ()) -> dict:
    """A tray menu item's dbusmenu properties (all of them, or just `names`), as GVariants."""
    from gi.repository import GLib

    items = {0: {"children-display": "submenu"}, **dict(TRAY_MENU)}
    return {
        k: GLib.Variant("b" if isinstance(v, bool) else "s", v)
        for k, v in items.get(item_id, {}).items()
        if not names or k in names
    }


def _menu_node(item_id: int, depth: int, names: list[str] | tuple = ()) -> tuple:
    """dbusmenu's (ia{sv}av) layout of `item_id` and, `depth` levels down (-1: all), its children."""
    from gi.repository import GLib

    children = []
    if item_id == 0 and depth != 0:
        children = [GLib.Variant("(ia{sv}av)", _menu_node(i, depth - 1, names)) for i, _ in TRAY_MENU]
    return (item_id, _menu_props(item_id, names), children)


def _rgba_to_argb(width: int, height: int, rowstride: int, rgba: bytes) -> bytes:
    """RGBA rows (GdkPixbuf's layout) as the ARGB32, network byte order a tray icon pixmap is."""
    packed = b"".join(rgba[y * rowstride : y * rowstride + width * 4] for y in range(height))
    argb = bytearray(len(packed))
    argb[0::4], argb[1::4], argb[2::4], argb[3::4] = packed[3::4], packed[0::4], packed[1::4], packed[2::4]
    return bytes(argb)


TRAY_ICON = f"{APP_ID}-symbolic"


def _tray_icon_theme_path() -> str:
    """Where a tray outside the sandbox finds TRAY_ICON when it doesn't search Flatpak's exported
    icons: the directory holding TRAY_ICON.svg directly.

    Points to .../share/icons/hicolor/symbolic/apps rather than .../share/icons: Ubuntu's
    ubuntu-appindicators builds an isolated St.IconTheme rooted solely at IconThemePath, and
    without a hicolor/index.theme inside it, St.IconTheme only finds unthemed icons sitting
    directly inside IconThemePath (otherwise it fails lookup and renders '...' without falling
    back to the system theme or IconPixmap). Placing the SVG directly at IconThemePath works on
    Ubuntu AppIndicators, Mint Cinnamon xapp-sn-watcher, KDE Plasma, and Omarchy alike."""
    if not os.path.isfile(f"/app/share/icons/hicolor/symbolic/apps/{TRAY_ICON}.svg"):
        return ""
    try:
        with open("/.flatpak-info", encoding="utf-8") as f:
            for line in f:
                if line.startswith("app-path="):
                    return os.path.join(
                        line.split("=", 1)[1].strip(), "share", "icons", "hicolor", "symbolic", "apps"
                    )
    except OSError:
        pass
    return ""


def _icon_pixmaps() -> list[tuple[int, int, bytes]]:
    """The full-color app icon at tray sizes, for a tray that finds no icon by name (most find
    TRAY_ICON, the glyph they tint to their panel's color) and for tooltips."""
    for path in (
        f"/app/share/icons/hicolor/scalable/apps/{APP_ID}.svg",
        os.path.join(SHARE_DIR, "packaging", "kindle-for-linux.svg"),
    ):
        if os.path.isfile(path):
            break
    else:
        return []
    try:
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        out = []
        for size in (22, 32, 48, 64):
            pb = GdkPixbuf.Pixbuf.new_from_file_at_size(path, size, size)
            if not pb.get_has_alpha():
                pb = pb.add_alpha(False, 0, 0, 0)
            w, h = pb.get_width(), pb.get_height()
            out.append((w, h, _rgba_to_argb(w, h, pb.get_rowstride(), pb.get_pixels())))
        return out
    except Exception:
        return []


class _Tray:
    def __init__(self, on_open, on_quit, on_change) -> None:
        self._on_open = on_open  # all three run on the main loop
        self._on_quit = on_quit
        self._on_change = on_change  # the icon appeared in or left the tray
        self._conn = None  # the icon's own connection
        self._reg_ids: list[int] = []
        self._watcher = False  # a tray is running
        self._wanted = False
        self._shown = False
        self._tooltip = ""
        self._pixmaps: list[tuple[int, int, bytes]] | None = None
        self._theme_path = _tray_icon_theme_path()
        # The glyph by name only when it's there to be found: a tray that recolors -symbolic icons
        # (Omarchy's paints its color through the icon's alpha) would otherwise fall back to the
        # full-color pixmap, fully opaque, and paint a solid square. Then the app's own icon, as is.
        self._icon_name = TRAY_ICON if self._theme_path else APP_ID
        self._info = None

    @property
    def shown(self) -> bool:
        """Kindle's icon is in a tray right now."""
        return self._shown

    def start(self) -> None:
        from gi.repository import Gio

        Gio.bus_watch_name(
            Gio.BusType.SESSION,
            SNI_WATCHER,
            Gio.BusNameWatcherFlags.NONE,
            lambda *_a: self._set_watcher(True),
            lambda *_a: self._set_watcher(False),
        )

    def show(self, tooltip: str) -> None:
        self._wanted = True
        self.set_tooltip(tooltip)
        if self._watcher and self._conn is None:
            self._register()

    def hide(self) -> None:
        self._wanted = False
        self._drop()

    def set_tooltip(self, text: str) -> None:
        if text == self._tooltip:
            return
        self._tooltip = text
        if self._conn is not None:
            try:
                self._conn.emit_signal(None, SNI_PATH, SNI_IFACE, "NewToolTip", None)
            except Exception:
                pass

    def _set_watcher(self, present: bool) -> None:
        self._watcher = present
        self._drop()  # a new tray needs a new registration; a gone one has no icon
        if present and self._wanted:
            self._register()

    def _register(self) -> None:
        from gi.repository import Gio, GLib

        try:
            if self._info is None:
                self._info = Gio.DBusNodeInfo.new_for_xml(SNI_XML)
            if self._pixmaps is None:
                self._pixmaps = _icon_pixmaps()
            addr = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
            conn = Gio.DBusConnection.new_for_address_sync(
                addr,
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None,
                None,
            )
            # register_object_with_closures2 (GLib 2.84+) replaces PyGObject's deprecated register_object.
            register = getattr(conn, "register_object_with_closures2", None) or conn.register_object
            for path, iface in ((SNI_PATH, SNI_IFACE), (MENU_PATH, MENU_IFACE)):
                self._reg_ids.append(
                    register(path, self._info.lookup_interface(iface), self._on_call, self._on_get, None)
                )
        except Exception:
            self._reg_ids = []
            return
        self._conn = conn

        def _done(c, res) -> None:
            try:
                c.call_finish(res)
            except Exception:
                if self._conn is c:
                    self._drop()
                return
            if self._conn is c:
                self._shown = True
                self._on_change()

        conn.call(
            SNI_WATCHER,
            "/StatusNotifierWatcher",
            SNI_WATCHER,
            "RegisterStatusNotifierItem",
            GLib.Variant("(s)", (conn.get_unique_name(),)),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
            _done,
        )

    def _drop(self) -> None:
        conn, self._conn = self._conn, None
        was_shown, self._shown = self._shown, False
        if conn is not None:
            for reg_id in self._reg_ids:
                conn.unregister_object(reg_id)
            try:
                conn.close_sync(None)
            except Exception:
                pass
        self._reg_ids = []
        if was_shown:
            self._on_change()

    def _on_get(self, _conn, _sender, _path, iface, prop):
        from gi.repository import GLib

        if iface == MENU_IFACE:
            return {
                "Version": GLib.Variant("u", 3),
                "TextDirection": GLib.Variant("s", "ltr"),
                "Status": GLib.Variant("s", "normal"),
                "IconThemePath": GLib.Variant("as", []),
            }.get(prop)
        pixmaps = self._pixmaps or []
        values = {
            "Category": ("s", "ApplicationStatus"),
            "Id": ("s", APP_ID),
            "Title": ("s", "Kindle"),
            "Status": ("s", "Active"),
            "WindowId": ("i", 0),
            "IconName": ("s", self._icon_name),
            "IconPixmap": ("a(iiay)", pixmaps),
            "OverlayIconName": ("s", ""),
            "AttentionIconName": ("s", ""),
            "AttentionMovieName": ("s", ""),
            "ToolTip": ("(sa(iiay)ss)", ("", pixmaps, "Kindle", self._tooltip)),
            "ItemIsMenu": ("b", False),
            "Menu": ("o", MENU_PATH),
            "IconThemePath": ("s", self._theme_path),
        }
        if prop not in values:
            return None
        sig, value = values[prop]
        return GLib.Variant(sig, value)

    def _clicked(self, item_id: int) -> None:
        from gi.repository import GLib

        if item_id == TRAY_OPEN:
            GLib.idle_add(lambda: self._on_open() and False)
        elif item_id == TRAY_QUIT:
            GLib.idle_add(lambda: self._on_quit() and False)

    def _on_call(self, _conn, _sender, _path, iface, method, params, invocation) -> None:
        from gi.repository import GLib

        args = params.unpack()
        if iface == SNI_IFACE:
            if method in ("Activate", "SecondaryActivate"):
                self._clicked(TRAY_OPEN)
            invocation.return_value(None)
            return
        if method == "GetLayout":
            parent, depth, names = args
            invocation.return_value(GLib.Variant("(u(ia{sv}av))", (1, _menu_node(parent, depth, names))))
        elif method == "GetGroupProperties":
            ids, names = args
            ids = ids or [0] + [i for i, _ in TRAY_MENU]
            invocation.return_value(GLib.Variant("(a(ia{sv}))", ([(i, _menu_props(i, names)) for i in ids],)))
        elif method == "GetProperty":
            item_id, name = args
            value = _menu_props(item_id, [name]).get(name)
            if value is None:
                invocation.return_dbus_error("com.canonical.dbusmenu.Error", f"no property {name}")
            else:
                invocation.return_value(GLib.Variant("(v)", (value,)))
        elif method == "Event":
            if args[1] == "clicked":
                self._clicked(args[0])
            invocation.return_value(None)
        elif method == "EventGroup":
            for item_id, event_id, _data, _ts in args[0]:
                if event_id == "clicked":
                    self._clicked(item_id)
            invocation.return_value(GLib.Variant("(ai)", ([],)))
        elif method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
        elif method == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiai)", ([], [])))
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)


def _pump_lines(stream, on_line) -> None:
    """Call on_line(text, ended_by_cr) for each line (or carriage-return progress update) of a
    pipe as soon as it's written, until EOF. read1, not read(n): on a pipe read(n) waits for n
    bytes, so a quiet step's lines (a heading, an unpacking percentage) sat unseen until more
    output came, and setup looked stuck."""
    buf = bytearray()
    while True:
        chunk = stream.read1(4096)
        if not chunk:
            break
        for byte in chunk:
            if byte in (10, 13):  # \n or \r
                if buf:
                    on_line(buf.decode("utf-8", "replace"), byte == 13)
                    buf.clear()
            else:
                buf.append(byte)
    if buf:
        on_line(buf.decode("utf-8", "replace"), False)


def _is_apk_failure_line(line: str) -> bool:
    """True only when install.sh reports an actual Kindle APK download/verification/install error
    (not the opening banner that mentions APKMirror before setup even starts)."""
    return any(
        needle in line
        for needle in (
            "Couldn't download the Kindle app",
            "The Kindle app couldn't be downloaded",
            "is the wrong build of Kindle",
            "NOT signed by Amazon's Kindle certificate",
            "Kindle didn't install",
        )
    )


def _build_bridge_window(on_close):
    """The card shown where Kindle's window was while it closes only to reopen (signed in, or the
    link to Android dropped): a spinner, a title and a line. Returns (window, set_text)."""
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk

    GLib.set_prgname(APP_ID)
    GLib.set_application_name("Kindle")
    Adw.init()  # also after GTK alone was initialized (screen measuring): light/dark, styles
    Gtk.Window.set_default_icon_name(APP_ID)

    win = Adw.Window(title="Kindle")
    win.set_default_size(420, 260)
    toolbar_view = Adw.ToolbarView()
    toolbar_view.add_top_bar(Adw.HeaderBar())

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.set_valign(Gtk.Align.CENTER)
    box.set_halign(Gtk.Align.CENTER)
    box.set_margin_start(24)
    box.set_margin_end(24)
    box.set_margin_bottom(24)
    spinner = Adw.Spinner() if hasattr(Adw, "Spinner") else Gtk.Spinner(spinning=True)
    spinner.set_size_request(40, 40)
    box.append(spinner)
    title_lbl = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
    title_lbl.add_css_class("title-2")
    box.append(title_lbl)
    body_lbl = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
    body_lbl.add_css_class("dim-label")
    box.append(body_lbl)
    toolbar_view.set_content(box)
    win.set_content(toolbar_view)

    def set_text(title: str, body: str) -> None:
        title_lbl.set_text(title)
        body_lbl.set_text(body)
        body_lbl.set_visible(bool(body))

    win.connect("close-request", lambda _w: on_close() or False)
    return win, set_text


def _build_setup_window(controller: "KindleFlatpakApp", initial_apk: str | None, after_setup: str | None):
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk

    GLib.set_prgname(APP_ID)
    GLib.set_application_name("Kindle")
    Adw.init()  # also after GTK alone was initialized (screen measuring): light/dark, styles
    Gtk.Window.set_default_icon_name(APP_ID)

    win = Adw.Window(title="Kindle for Linux Setup")
    win.set_default_size(580, 420)
    win.set_resizable(True)

    toolbar_view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    toolbar_view.add_top_bar(header)

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    outer.set_margin_top(20)
    outer.set_margin_bottom(20)
    outer.set_margin_start(22)
    outer.set_margin_end(22)

    title_lbl = Gtk.Label(label="Setting up Kindle for Linux", xalign=0)
    title_lbl.add_css_class("title-2")
    title_lbl.set_wrap(True)
    outer.append(title_lbl)

    # Stays up while setup runs (detail_lbl below is replaced by each step's output).
    note_lbl = Gtk.Label(
        label="This takes a few minutes, mostly the download, and happens only once. After that, "
        "Kindle opens in about 20 seconds the first time after you log in, and in about a "
        "second every other time.",
        xalign=0,
    )
    note_lbl.add_css_class("dim-label")
    note_lbl.set_wrap(True)
    outer.append(note_lbl)

    step_lbl = Gtk.Label(label="Checking system requirements…", xalign=0)
    step_lbl.add_css_class("heading")
    step_lbl.set_wrap(True)
    outer.append(step_lbl)

    detail_lbl = Gtk.Label(
        label="Downloads Google's Android emulator, Android 15 (~2 GB), and Amazon's Kindle app.",
        xalign=0,
    )
    detail_lbl.add_css_class("dim-label")
    detail_lbl.set_wrap(True)
    outer.append(detail_lbl)

    progress = Gtk.ProgressBar()
    progress.set_show_text(False)
    outer.append(progress)

    log_buf = Gtk.TextBuffer()
    log_view = Gtk.TextView(buffer=log_buf, editable=False, monospace=True)
    log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    log_view.set_top_margin(6)
    log_view.set_bottom_margin(6)
    log_view.set_left_margin(8)
    log_view.set_right_margin(8)

    scroller = Gtk.ScrolledWindow()
    scroller.set_vexpand(True)
    scroller.set_min_content_height(150)
    scroller.set_child(log_view)
    scroller.add_css_class("card")

    expander = Gtk.Expander(label="Setup log")
    expander.set_vexpand(True)
    expander.set_child(scroller)
    outer.append(expander)

    btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btn_box.set_halign(Gtk.Align.END)

    apkmirror_btn = Gtk.Button(label="Open APKMirror")
    apkmirror_btn.set_visible(False)
    btn_box.append(apkmirror_btn)

    apk_btn = Gtk.Button(label="Choose Kindle APK…")
    apk_btn.set_visible(False)
    btn_box.append(apk_btn)

    retry_btn = Gtk.Button(label="Retry")
    retry_btn.add_css_class("suggested-action")
    retry_btn.set_visible(False)
    btn_box.append(retry_btn)

    cancel_btn = Gtk.Button(label="Cancel")
    btn_box.append(cancel_btn)

    outer.append(btn_box)
    toolbar_view.set_content(outer)
    win.set_content(toolbar_view)

    state = {
        "proc": None,
        "pulse_id": 0,
        "determinate": False,
        "cancelled": False,
        "apk_arg": initial_apk,
        "saw_apk_fail": False,
        "closed": False,
        "handoff": False,  # setup finished; up until Kindle's window is about to appear
    }

    def append_log(line: str) -> None:
        end = log_buf.get_end_iter()
        log_buf.insert(end, line + "\n")
        mark = log_buf.create_mark(None, log_buf.get_end_iter(), False)
        log_view.scroll_mark_onscreen(mark)
        log_buf.delete_mark(mark)

    def stop_pulse() -> None:
        if state["pulse_id"]:
            GLib.source_remove(state["pulse_id"])
            state["pulse_id"] = 0

    def start_pulse() -> None:
        if state["pulse_id"]:
            return

        def _tick() -> bool:
            if state["closed"] or (state["proc"] is None and not state["handoff"]):
                state["pulse_id"] = 0
                return False
            if not state["determinate"]:
                progress.pulse()
            return True

        state["pulse_id"] = GLib.timeout_add(120, _tick)

    def handle_line(raw: str, is_cr: bool) -> None:
        if state["closed"]:
            return
        clean = strip_ansi(raw).strip()
        if not clean:
            return
        pct_match = PCT_RE.search(clean) if is_cr else PROGRESS_LINE_RE.match(clean)
        if pct_match:
            try:
                pct = max(0.0, min(100.0, float(pct_match.group(1))))
                state["determinate"] = True
                progress.set_fraction(pct / 100.0)
                progress.set_show_text(True)
                progress.set_text(f"{pct:.0f}%")
            except ValueError:
                pass
            return

        # Anything else says what's happening now, which has no percentage of its own (checking,
        # unpacking, starting Android): the bar goes back to pulsing, so it never sits at a
        # finished download's 100%.
        state["determinate"] = False
        progress.set_show_text(False)
        if clean.startswith("==> "):
            step_lbl.set_text(clean[4:])
            detail_lbl.set_text("")
        elif clean.startswith("Error: "):
            detail_lbl.set_text(clean[7:])
        elif not clean.startswith("====="):
            detail_lbl.set_text(clean)

        if _is_apk_failure_line(clean):
            state["saw_apk_fail"] = True
        append_log(clean)

    def finish_setup(rc: int) -> None:
        state["proc"] = None
        stop_pulse()
        if state["closed"]:
            return
        if rc == 0:
            title_lbl.set_text("Setup complete")
            step_lbl.set_text("Opening Kindle…")
            cancel_btn.set_sensitive(False)
            if after_setup not in ("open", "sign-in"):
                progress.set_fraction(1.0)
                progress.set_show_text(False)
                GLib.timeout_add(450, lambda: win.close() and False)
                return
            # Kindle takes a while to come up the first time (half a minute until Amazon's sign-in
            # page): this window stays, pulsing, until Kindle's is about to appear (launch_kindle
            # closes it then), so there's never a moment with nothing on screen.
            detail_lbl.set_text(
                "Starting Kindle. The first time, it then opens Amazon's sign-in page: about half a minute."
            )
            state["handoff"] = True
            state["determinate"] = False
            progress.set_show_text(False)
            start_pulse()

            def _launch_next() -> bool:
                sign_in = after_setup == "sign-in"
                if state["closed"]:
                    controller.launch_kindle(sign_in=sign_in)
                else:
                    controller.note_setup_window(win)
                    controller.launch_kindle(sign_in=sign_in, setup_win=win)
                return False

            GLib.timeout_add(450, _launch_next)
            return

        if state["cancelled"]:
            title_lbl.set_text("Setup cancelled")
            step_lbl.set_text("Nothing else was changed. You can resume anytime.")
        else:
            title_lbl.set_text("Setup couldn't finish")
            step_lbl.set_text("See the details below, then retry.")
            expander.set_expanded(True)

            def _scroll_log_end() -> bool:
                log_view.scroll_to_iter(log_buf.get_end_iter(), 0.0, False, 0.0, 1.0)
                return False

            GLib.idle_add(_scroll_log_end)

        progress.set_fraction(0.0)
        progress.set_show_text(False)
        cancel_btn.set_label("Close")
        cancel_btn.set_sensitive(True)
        retry_btn.set_visible(True)
        apk_btn.set_visible(state["saw_apk_fail"] or state["cancelled"])
        apkmirror_btn.set_visible(state["saw_apk_fail"])

    def start_run(apk_path: str | None = None) -> None:
        if state["proc"] is not None:
            return
        state["apk_arg"] = apk_path
        state["cancelled"] = False
        state["saw_apk_fail"] = False
        state["determinate"] = False

        title_lbl.set_text("Setting up Kindle for Linux")
        step_lbl.set_text("Starting setup…")
        detail_lbl.set_text("Downloads are checksum-verified; finished steps are skipped on retry.")
        cancel_btn.set_label("Cancel")
        cancel_btn.set_sensitive(True)
        retry_btn.set_visible(False)
        apk_btn.set_visible(False)
        apkmirror_btn.set_visible(False)
        log_buf.set_text("")
        start_pulse()

        cmd = [INSTALL_BIN, "--no-launch"]
        if apk_path:
            cmd += ["--apk", apk_path]
        env = os.environ.copy()
        env["KFL_KEEP_ANDROID_RUNNING"] = "1"

        def _worker() -> None:
            rc = 1
            try:
                proc = subprocess.Popen(
                    cmd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                state["proc"] = proc
                assert proc.stdout is not None
                _pump_lines(proc.stdout, lambda line, cr: GLib.idle_add(handle_line, line, cr))
                rc = proc.wait()
            except Exception as exc:
                GLib.idle_add(handle_line, f"Error: {exc}", False)
                rc = 1
            GLib.idle_add(finish_setup, rc)

        threading.Thread(target=_worker, daemon=True).start()

    def terminate_proc() -> None:
        proc = state["proc"]
        if proc is not None and proc.poll() is None:
            state["cancelled"] = True
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def on_cancel(_btn) -> None:
        if state["proc"] is not None:
            cancel_btn.set_sensitive(False)
            step_lbl.set_text("Cancelling…")
            terminate_proc()
        else:
            win.close()

    def on_retry(_btn) -> None:
        start_run(state["apk_arg"])

    def on_apkmirror(_btn) -> None:
        launcher = Gtk.UriLauncher(uri=APKMIRROR_URL)
        launcher.launch(win, None, None, None)

    def on_choose_apk(_btn) -> None:
        dialog = Gtk.FileDialog(title="Choose Kindle APK")
        flt = Gtk.FileFilter()
        flt.set_name("Android packages (*.apk)")
        flt.add_pattern("*.apk")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dialog.set_filters(filters)

        def _picked(dlg, res) -> None:
            try:
                gfile = dlg.open_finish(res)
                if gfile:
                    path = gfile.get_path()
                    if path:
                        start_run(path)
            except Exception:
                pass

        dialog.open(win, None, _picked)

    def on_close_request(_win) -> bool:
        was_running = state["proc"] is not None and state["proc"].poll() is None
        terminate_proc()
        state["closed"] = True
        stop_pulse()
        controller.on_setup_closed(cleanup_android=was_running or state["cancelled"])
        return False

    cancel_btn.connect("clicked", on_cancel)
    retry_btn.connect("clicked", on_retry)
    apkmirror_btn.connect("clicked", on_apkmirror)
    apk_btn.connect("clicked", on_choose_apk)
    win.connect("close-request", on_close_request)

    start_run(initial_apk)
    return win


class KindleFlatpakApp:
    def __init__(self) -> None:
        from gi.repository import Gio, GLib

        GLib.set_prgname(APP_ID)
        GLib.set_application_name("Kindle")
        flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        self.app = Gio.Application(application_id=APP_ID, flags=flags)
        self.app.connect("startup", self._on_startup)
        self.app.connect("activate", self._on_activate)
        self.app.connect("command-line", self._on_command_line)

        self._lock = threading.Lock()
        self._bg_held = False
        self._setup_held = False
        self._measuring_scale = False
        self._window_hint: str | None = None
        self._bridge_win = None  # the card while Kindle's window reopens (see _watch_bridge)
        self._bridge_set_text = None
        self._bridge_text = ""
        self._bridge_dismissed = ""  # a card you closed yourself stays closed
        self._bridge_tick = 0
        self._kindle_proc: subprocess.Popen | None = None
        self._setup_win = None
        self._stopping = False
        self._reopen_after_stop: bool | None = None
        self._ctrl_sock: socket.socket | None = None
        self._ctrl_sock_path = ""
        self._tray: _Tray | None = None
        self._idle_stop_id = 0
        # Set on the main thread (GTK isn't thread-safe), read by the CLI threads.
        self._display_env: dict[str, str] = {}

    def _kindle_env(self) -> dict[str, str]:
        """Environment for `kindle`: the detected display settings, unless the user set them."""
        return {**self._display_env, **os.environ}

    def _start_control_socket(self) -> None:
        path = _control_sock_path()
        try:
            os.unlink(path)
        except OSError:
            pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(path)
            os.chmod(path, 0o600)
            sock.listen(8)
        except OSError:
            sock.close()
            return
        self._ctrl_sock = sock
        self._ctrl_sock_path = path

        def _accept_loop() -> None:
            while True:
                try:
                    conn, _ = sock.accept()
                except OSError:
                    break
                threading.Thread(target=self._handle_control_client, args=(conn,), daemon=True).start()

        threading.Thread(target=_accept_loop, daemon=True).start()

    def _close_control_socket(self) -> None:
        sock = self._ctrl_sock
        self._ctrl_sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self._ctrl_sock_path:
            try:
                os.unlink(self._ctrl_sock_path)
            except OSError:
                pass
            self._ctrl_sock_path = ""

    def _stream_subprocess_to_conn(self, conn: socket.socket, cmd: list[str]) -> int:
        proc = subprocess.Popen(
            cmd,
            env=self._kindle_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        send_lock = threading.Lock()

        def _pump(stream, kind: str) -> None:
            assert stream is not None
            while True:
                data = stream.read(4096)
                if not data:
                    break
                with send_lock:
                    _send_sock_msg(conn, {"t": kind, "d": data.decode("utf-8", "replace")})

        t_out = threading.Thread(target=_pump, args=(proc.stdout, "out"), daemon=True)
        t_err = threading.Thread(target=_pump, args=(proc.stderr, "err"), daemon=True)
        t_out.start()
        t_err.start()
        rc = proc.wait()
        t_out.join()
        t_err.join()
        return rc

    def _handle_control_client(self, conn: socket.socket) -> None:
        from gi.repository import GLib

        try:
            with conn.makefile("r", encoding="utf-8", errors="replace") as reader:
                first_line = reader.readline()
            if not first_line:
                return
            req = json.loads(first_line)
            args = list(req.get("args") or [])
            scale = req.get("scale") or ""
            if scale and not os.environ.get("KINDLE_DISPLAY_SCALE"):
                os.environ["KINDLE_DISPLAY_SCALE"] = scale

            if not args:
                GLib.idle_add(self.launch_kindle, False)
                _send_sock_msg(conn, {"t": "exit", "code": 0})
                return

            first = args[0]
            if first == "--sign-in":
                GLib.idle_add(self.launch_kindle, True)
                _send_sock_msg(conn, {"t": "exit", "code": 0})
                return

            if first == "--stop":
                with self._lock:
                    proc = self._kindle_proc
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=5)
                    except Exception:
                        pass
                rc = self._stream_subprocess_to_conn(conn, [KINDLE_BIN, "--stop"])
                _send_sock_msg(conn, {"t": "exit", "code": rc})
                GLib.idle_add(self._release_background)
                return

            if first == "--setup":
                rest = [a for a in args[1:] if a != "--gui"]
                if "--check" in rest:
                    rc = self._stream_subprocess_to_conn(conn, [KINDLE_BIN, "--setup", *rest])
                    _send_sock_msg(conn, {"t": "exit", "code": rc})
                    return
                apk_arg = None
                if "--apk" in rest:
                    idx = rest.index("--apk")
                    if idx + 1 < len(rest):
                        apk_arg = rest[idx + 1]
                GLib.idle_add(self.open_setup, apk_arg, "open")
                _send_sock_msg(conn, {"t": "exit", "code": 0})
                return

            if first in SYNC_CLI_FLAGS or first in STATELESS_FLAGS:
                rc = self._stream_subprocess_to_conn(conn, [KINDLE_BIN, *args])
                _send_sock_msg(conn, {"t": "exit", "code": rc})
                return

            _send_sock_msg(conn, {"t": "err", "d": f"Error: unknown option: {first} (try --help)\n"})
            _send_sock_msg(conn, {"t": "exit", "code": 1})
        except Exception as exc:
            _send_sock_msg(conn, {"t": "err", "d": f"Error: {exc}\n"})
            _send_sock_msg(conn, {"t": "exit", "code": 1})
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _on_startup(self, app) -> None:
        from gi.repository import Gio, GLib

        self._display_env = _detect_display_env()
        self._start_control_socket()
        app.connect("shutdown", lambda _a: self._close_control_socket())

        try:
            from gi.repository import GLibUnix

            GLibUnix.signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, self._on_signal)
            GLibUnix.signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, self._on_signal)
        except Exception:
            GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, self._on_signal)
            GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, self._on_signal)

        for name, cb in (
            ("sign-in", lambda _a, _p: self.launch_kindle(sign_in=True)),
            ("setup", lambda _a, _p: self.open_setup(initial_apk=None, after_setup="open")),
            ("stop", lambda _a, _p: self._stop_async(cmdline=None)),
            # GNOME's Background Apps close button asks for "quit", and kills the whole sandbox
            # (Android with it, mid-write) when an app has none.
            ("quit", lambda _a, _p: self.quit_clean()),
        ):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            app.add_action(act)

        try:
            self._tray = _Tray(
                on_open=lambda: self.launch_kindle(sign_in=False),
                on_quit=self.quit_clean,
                on_change=self._on_tray_change,
            )
            self._tray.start()
        except Exception:
            self._tray = None

    def _on_activate(self, _app) -> None:
        self.launch_kindle(sign_in=False)

    def _hold_background(self) -> None:
        if not self._bg_held:
            self.app.hold()
            self._bg_held = True
            _portal_request_background(
                "Keep Android paused in the background so Kindle reopens in about a second."
            )
        if self._tray is not None:
            self._tray.show("Kindle is open")

    def _release_background(self) -> None:
        self._cancel_idle_stop()
        if self._bg_held:
            self._bg_held = False
            self.app.release()
        if self._tray is not None:
            self._tray.hide()

    def _window_open(self) -> bool:
        with self._lock:
            return self._kindle_proc is not None and self._kindle_proc.poll() is None

    def _on_window_closed(self) -> None:
        """Kindle's window closed and Android is paused, still in memory: say where to free it, in
        the tray; with no tray, free it by itself a while later."""
        if self._tray is not None and self._tray.shown:
            self._cancel_idle_stop()
            msg = "Android is paused in the background so Kindle reopens fast. Quit Kindle here to free its memory."
            self._tray.set_tooltip(msg)
            _portal_set_status("Android is paused in the background for fast reopening")
        else:
            self._schedule_idle_stop()

    def _on_tray_change(self) -> None:
        """The icon appeared in a tray, or its tray went away (a bar restarted, say)."""
        if self._bg_held and not self._stopping and not self._window_open():
            self._on_window_closed()

    def _schedule_idle_stop(self) -> None:
        from gi.repository import GLib

        if self._idle_stop_id:
            return
        minutes = _idle_stop_minutes()
        if minutes == 0:
            _portal_set_status("Android is paused in the background for fast reopening")
            return
        _portal_set_status(f"Android stops in {minutes} minute{'s' if minutes != 1 else ''} to free its memory")
        self._idle_stop_id = GLib.timeout_add_seconds(minutes * 60, self._idle_stop)

    def _cancel_idle_stop(self) -> None:
        from gi.repository import GLib

        if self._idle_stop_id:
            GLib.source_remove(self._idle_stop_id)
            self._idle_stop_id = 0

    def _idle_stop(self) -> bool:
        self._idle_stop_id = 0
        if self._bg_held and not self._stopping and not self._window_open():
            self._stop_async(cmdline=None)
        return False

    def quit_clean(self, force_exit: bool = False) -> None:
        """Shut Android down cleanly and exit: the tray's Quit, GNOME's Background Apps, SIGTERM."""
        if self._stopping:
            if force_exit:
                self._reopen_after_stop = None
            return
        self._stopping = True
        self._reopen_after_stop = None
        self._cancel_idle_stop()
        if self._tray is not None:
            self._tray.hide()
        _portal_set_status("Stopping Android…")
        self._stop_async(cmdline=None, quit_after=True, allow_reopen=not force_exit)

    def _on_signal(self) -> bool:
        self.quit_clean(force_exit=True)
        return False

    def open_setup(self, initial_apk: str | None = None, after_setup: str | None = "open") -> None:
        if self._setup_win is not None:
            self._setup_win.present()
            return
        if not self._setup_held:
            self.app.hold()
            self._setup_held = True
        self._setup_win = _build_setup_window(self, initial_apk, after_setup)
        self._setup_win.present()

    def on_setup_closed(self, cleanup_android: bool = False) -> None:
        self._setup_win = None
        if cleanup_android and not self._bg_held:
            # Stop any emulator/adb that an interrupted install.sh started inside this PID namespace.
            self._stop_async(cmdline=None)
        if self._setup_held:
            self._setup_held = False
            self.app.release()

    def note_setup_window(self, win) -> None:
        """Remember what the setup window, about to close, says about where Kindle opens next.

        Its size, when it isn't the size it asked for (a tiling desktop placed it, or you resized
        it): Kindle's first window opens in the same place, so the sign-in screen is made that
        size and fills it (KINDLE_WINDOW_HINT, see sign_in_size in lib.sh). And its real scale,
        so Kindle needn't measure it with a window of its own (see _measure_scale_async).
        """
        try:
            w, h = win.get_width(), win.get_height()
            dw, dh = win.get_default_size()
            if w > 0 and h > 0 and (w, h) != (dw, dh):
                self._window_hint = f"{w}x{h}"
            _env, layout = _display_env_and_layout()
            surface = win.get_surface()
            scale = surface.get_scale() if surface is not None else 0
            if layout is not None and scale and scale > 0:
                _save_measured_scale(layout, scale)
        except Exception:
            pass

    def launch_kindle(self, sign_in: bool = False, setup_win=None) -> None:
        """Open Kindle's window. setup_win: the setup window that has just finished, which stays
        up until Kindle's window is about to appear and then closes (_close_when_window_starts)."""
        from gi.repository import GLib

        def _drop_setup_win() -> None:
            if setup_win is not None and self._setup_win is setup_win:
                setup_win.close()

        if self._stopping:
            _drop_setup_win()
            # Reopened right after Quit while Android is still powering off (~10 s): don't drop
            # the launch; reopen as soon as the clean shutdown finishes.
            self._reopen_after_stop = bool(self._reopen_after_stop or sign_in)
            return
        if self._setup_win is not None and self._setup_win is not setup_win:
            self._setup_win.present()
            return
        if needs_setup():
            _drop_setup_win()
            self.open_setup(initial_apk=None, after_setup="sign-in" if sign_in else "open")
            return
        if self._window_open():
            _drop_setup_win()
            return

        self._cancel_idle_stop()
        self._hold_background()
        # Again each time: the desktop's scale can change.
        self._display_env, to_measure = _display_env_and_layout()
        if to_measure is not None and not self._measuring_scale:
            self._measuring_scale = True

            def _measured(scale: float | None) -> None:
                if scale is not None:
                    _save_measured_scale(to_measure, scale)
                self._measuring_scale = False
                self.launch_kindle(sign_in=sign_in, setup_win=setup_win)

            _measure_scale_async(_measured)
            return
        if self._measuring_scale:
            _drop_setup_win()
            return
        env = self._kindle_env()
        env["KFL_BRIDGE"] = "1"  # `kindle` asks for the card instead of notifying (see _watch_bridge)
        if self._window_hint:
            env.setdefault("KINDLE_WINDOW_HINT", self._window_hint)
            self._window_hint = None

        cmd = [KINDLE_BIN] + (["--sign-in"] if sign_in else [])
        _portal_set_status("Kindle is open")
        if self._tray is not None:
            self._tray.set_tooltip("Kindle is open")

        def _runner() -> None:
            try:
                proc = subprocess.Popen(cmd, env=env)
                with self._lock:
                    self._kindle_proc = proc
                proc.wait()
            finally:
                with self._lock:
                    self._kindle_proc = None
                alive = android_is_alive()

                def _after() -> bool:
                    if self._stopping or self._window_open():
                        return False
                    if alive:
                        self._on_window_closed()
                    else:
                        self._release_background()
                    return False

                GLib.idle_add(_after)

        since = time.time()
        threading.Thread(target=_runner, daemon=True).start()
        self._watch_bridge()
        if setup_win is not None:
            self._close_when_window_starts(setup_win, since)

    def _watch_bridge(self) -> None:
        """While `kindle` runs: when Kindle's window closes only to reopen, `kindle` writes
        STATE_DIR/bridge (a title, then a line) and removes it as the next window starts. Show a
        card meanwhile, so the window never just vanishes, as if Kindle had crashed."""
        from gi.repository import GLib

        if self._bridge_tick:
            return
        path = os.path.join(_state_dir(), "bridge")
        started = time.monotonic()

        def _tick() -> bool:
            running = self._window_open()
            text = None
            if running:
                try:
                    with open(path, encoding="utf-8") as f:
                        text = f.read().strip()
                except OSError:
                    pass
            if text and text != self._bridge_dismissed:
                self._show_bridge(text)
            else:
                self._hide_bridge()
                if not text:
                    self._bridge_dismissed = ""
            if not running and time.monotonic() - started > 3:
                self._bridge_tick = 0
                return False
            return True

        self._bridge_tick = GLib.timeout_add(120, _tick)

    def _show_bridge(self, text: str) -> None:
        if self._bridge_win is None:

            def _closed() -> None:  # you closed the card: Kindle's next window still comes
                self._bridge_dismissed = self._bridge_text
                self._bridge_win = None

            self._bridge_win, self._bridge_set_text = _build_bridge_window(_closed)
            self._bridge_text = ""
            self._bridge_win.present()
        if text != self._bridge_text:
            title, _, body = text.partition("\n")
            self._bridge_set_text(title.strip(), body.strip())
            self._bridge_text = text

    def _hide_bridge(self) -> None:
        win, self._bridge_win = self._bridge_win, None
        self._bridge_text = ""
        if win is not None:
            win.destroy()

    def _close_when_window_starts(self, setup_win, since: float) -> None:
        """Close the setup window once Kindle's is about to appear: when scrcpy starts (`kindle`
        empties window.log and scrcpy writes to it), which is a second or so before its window
        maps, so on a tiling desktop Kindle's window gets the setup window's place (the size the
        sign-in screen was made for). Or when `kindle` has ended without a window, or at the
        latest after 3 minutes."""
        from gi.repository import GLib

        log = os.path.join(_state_dir(), "window.log")
        started = time.monotonic()

        def _check() -> bool:
            if self._setup_win is not setup_win:
                return False  # already closed
            waited = time.monotonic() - started
            try:
                st = os.stat(log)
                ready = st.st_size > 0 and st.st_mtime >= since
            except OSError:
                ready = False
            if ready or waited > 180 or (waited > 3 and not self._window_open()):
                setup_win.close()
                return False
            return True

        GLib.timeout_add(200, _check)

    def _run_cli_passthrough(self, cmdline, args: list[str]) -> None:
        from gi.repository import GLib

        self.app.hold()
        env = self._kindle_env()

        def _worker() -> None:
            rc = 1
            out = ""
            err = ""
            try:
                res = subprocess.run(
                    [KINDLE_BIN, *args],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                rc = res.returncode
                out = res.stdout
                err = res.stderr
            except Exception as exc:
                err = f"Error: {exc}\n"

            def _done() -> bool:
                if out:
                    cmdline.print_literal(out)
                if err:
                    cmdline.printerr_literal(err)
                cmdline.set_exit_status(rc)
                self.app.release()
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _stop_async(self, cmdline, quit_after: bool = False, allow_reopen: bool = False) -> None:
        from gi.repository import GLib

        self.app.hold()

        def _worker() -> None:
            with self._lock:
                proc = self._kindle_proc
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except Exception:
                    pass
            rc = 0
            out = ""
            err = ""
            try:
                res = subprocess.run(
                    [KINDLE_BIN, "--stop"],
                    env=self._kindle_env(),
                    capture_output=True,
                    text=True,
                    timeout=50,
                )
                rc = res.returncode
                out = res.stdout
                err = res.stderr
            except Exception as exc:
                rc = 1
                err = f"Error: {exc}\n"

            def _done() -> bool:
                if cmdline is not None:
                    if out:
                        cmdline.print_literal(out)
                    if err:
                        cmdline.printerr_literal(err)
                    cmdline.set_exit_status(rc)
                self._release_background()
                self.app.release()
                if quit_after:
                    reopen = self._reopen_after_stop if allow_reopen else None
                    self._reopen_after_stop = None
                    self._stopping = False
                    if reopen is not None:
                        self.launch_kindle(sign_in=reopen)
                    else:
                        self.app.quit()
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_command_line(self, _app, cmdline) -> int:
        args = cmdline.get_arguments()[1:]
        if not args:
            self.launch_kindle(sign_in=False)
            return 0

        first = args[0]
        if first == "--sign-in":
            self.launch_kindle(sign_in=True)
            return 0

        if first == "--stop":
            self._stop_async(cmdline)
            return 0

        if first == "--setup":
            rest = args[1:]
            use_gui = "--gui" in rest
            rest = [a for a in rest if a != "--gui"]
            if "--check" in rest:
                self._run_cli_passthrough(cmdline, ["--setup", *rest])
                return 0
            apk_arg = None
            if "--apk" in rest:
                idx = rest.index("--apk")
                if idx + 1 < len(rest):
                    apk_arg = rest[idx + 1]
            if not use_gui and not cmdline.get_is_remote() and sys.stdin.isatty():
                # Interactive terminal setup: run directly so user sees native terminal output.
                env = os.environ.copy()
                env["KFL_KEEP_ANDROID_RUNNING"] = "1"
                rc = subprocess.call([INSTALL_BIN, "--no-launch", *rest], env=env)
                cmdline.set_exit_status(rc)
                if rc == 0:
                    self.launch_kindle(sign_in=_read_state().get("signed_in_emulator") != "1")
                return rc
            self.open_setup(initial_apk=apk_arg, after_setup="open")
            return 0

        if first in SYNC_CLI_FLAGS or first in STATELESS_FLAGS:
            self._run_cli_passthrough(cmdline, args)
            return 0

        cmdline.printerr_literal(f"Error: unknown option: {first} (try --help)\n")
        cmdline.set_exit_status(1)
        return 1

    def run(self, argv: list[str]) -> int:
        return self.app.run(argv)


def main() -> int:
    _ensure_flatpak_state_dir()
    args = sys.argv[1:]

    # Stateless flags: bypass IPC and D-Bus completely.
    if args and args[0] in STATELESS_FLAGS:
        os.execv(KINDLE_BIN, [KINDLE_BIN, *args])

    # If a primary instance is already running in this Flatpak's runtime dir, forward via our
    # private Unix control socket so stdout, stderr, and exit codes stream cleanly across sandboxes.
    if not (args and args[0] == "--gapplication-service"):
        if args and args[0] == "--uninstall" and sys.stdin.isatty():
            _try_forward_to_primary(["--stop"])
            os.execv(KINDLE_BIN, [KINDLE_BIN, *args])
        fwd_rc = _try_forward_to_primary(args)
        if fwd_rc is not None:
            return fwd_rc

    # Headless environments (no session D-Bus): run kindle directly.
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        os.execv(KINDLE_BIN, [KINDLE_BIN, *args])

    return KindleFlatpakApp().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
