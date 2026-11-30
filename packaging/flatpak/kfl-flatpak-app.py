#!/usr/bin/env python3
"""Single-instance Flatpak controller and GTK4/Adwaita setup GUI for Kindle for Linux.

Why this exists inside Flatpak:
1. Flatpak runs each invocation in a private PID namespace: when PID 1 exits, the kernel
   kills any detached background processes (including the paused Android emulator). Keeping
   this Gio.Application resident via hold() + the XDG Background portal lets Android stay
   paused in RAM between opens (~1 s reopen) while forwarding subsequent launches, desktop
   actions, and CLI commands (--status, --stop, --diagnostics, --verify) into the same
   running sandbox instance over D-Bus.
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


def _build_setup_window(controller: "KindleFlatpakApp", initial_apk: str | None, after_setup: str | None):
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk

    if not Gtk.is_initialized():
        Adw.init()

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
            if state["closed"] or state["proc"] is None:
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
        pct_match = PCT_RE.search(clean)
        if is_cr and pct_match:
            try:
                pct = max(0.0, min(100.0, float(pct_match.group(1))))
                state["determinate"] = True
                progress.set_fraction(pct / 100.0)
                progress.set_show_text(True)
                progress.set_text(f"{pct:.0f}%")
            except ValueError:
                pass
            return

        if clean.startswith("==> "):
            state["determinate"] = False
            progress.set_show_text(False)
            step_lbl.set_text(clean[4:])
            detail_lbl.set_text("")
        elif clean.startswith("Error: "):
            detail_lbl.set_text(clean[7:])
        elif not clean.startswith("====="):
            detail_lbl.set_text(clean)

        if "APKMirror" in clean or "Couldn't download the Kindle app" in clean:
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
            progress.set_fraction(1.0)
            progress.set_show_text(False)
            cancel_btn.set_sensitive(False)

            def _launch_next() -> bool:
                if not state["closed"]:
                    controller.note_setup_window(win)
                    win.close()
                if after_setup == "sign-in":
                    controller.launch_kindle(sign_in=True)
                elif after_setup == "open":
                    controller.launch_kindle(sign_in=False)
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

        progress.set_fraction(0.0)
        progress.set_show_text(False)
        cancel_btn.set_label("Close")
        cancel_btn.set_sensitive(True)
        retry_btn.set_visible(True)
        apk_btn.set_visible(True)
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
                buf = bytearray()
                while True:
                    chunk = proc.stdout.read(256)
                    if not chunk:
                        break
                    for byte in chunk:
                        if byte in (10, 13):  # \n or \r
                            if buf:
                                line = buf.decode("utf-8", "replace")
                                GLib.idle_add(handle_line, line, byte == 13)
                                buf.clear()
                        else:
                            buf.append(byte)
                if buf:
                    GLib.idle_add(handle_line, buf.decode("utf-8", "replace"), False)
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
        from gi.repository import Gio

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
        self._kindle_proc: subprocess.Popen | None = None
        self._setup_win = None
        self._stopping = False
        self._ctrl_sock: socket.socket | None = None
        self._ctrl_sock_path = ""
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
        ):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            app.add_action(act)

    def _on_activate(self, _app) -> None:
        self.launch_kindle(sign_in=False)

    def _hold_background(self) -> None:
        if not self._bg_held:
            self.app.hold()
            self._bg_held = True
            _portal_request_background(
                "Keep Android paused in the background so Kindle reopens in about a second."
            )

    def _release_background(self) -> None:
        if self._bg_held:
            self._bg_held = False
            self.app.release()

    def _on_signal(self) -> bool:
        if self._stopping:
            return False
        self._stopping = True
        self._stop_async(cmdline=None, quit_after=True)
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

    def launch_kindle(self, sign_in: bool = False) -> None:
        from gi.repository import GLib

        if self._setup_win is not None:
            self._setup_win.present()
            return
        if needs_setup():
            self.open_setup(initial_apk=None, after_setup="sign-in" if sign_in else "open")
            return
        with self._lock:
            if self._kindle_proc is not None and self._kindle_proc.poll() is None:
                return

        self._hold_background()
        # Again each time: the desktop's scale can change.
        self._display_env, to_measure = _display_env_and_layout()
        if to_measure is not None and not self._measuring_scale:
            self._measuring_scale = True

            def _measured(scale: float | None) -> None:
                if scale is not None:
                    _save_measured_scale(to_measure, scale)
                self._measuring_scale = False
                self.launch_kindle(sign_in=sign_in)

            _measure_scale_async(_measured)
            return
        if self._measuring_scale:
            return
        env = self._kindle_env()
        if self._window_hint:
            env.setdefault("KINDLE_WINDOW_HINT", self._window_hint)
            self._window_hint = None

        cmd = [KINDLE_BIN] + (["--sign-in"] if sign_in else [])
        _portal_set_status("Kindle is open")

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
                    if alive:
                        _portal_set_status("Android is paused in the background for fast reopening")
                    else:
                        self._release_background()
                    return False

                GLib.idle_add(_after)

        threading.Thread(target=_runner, daemon=True).start()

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

    def _stop_async(self, cmdline, quit_after: bool = False) -> None:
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
