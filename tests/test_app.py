import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import Mock, call, mock_open, patch

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("GdkX11", "3.0")
gi.require_version("Vte", "2.91")

from gi.repository import Gdk, GdkPixbuf, GdkX11, Gio, GLib, Gtk, Vte

from ai_bar.app import (
    AiBarWindow,
    CSS,
    EMBED_POLL_INTERVAL_MS,
    NaturalWrapBox,
    ToolNotebook,
    VolumeState,
    RecordingAreaSelector,
    SpiralTiling,
    WindowInfo,
    Wnck,
    X,
    X11SuperToggle,
    application_ids_match,
    clean_window_title,
    command_to_shell_line,
    configuration_assistant_command,
    recording_audio_sources,
    focus_x11_window,
    restore_x11_window,
    release_x11_window,
    xlib_display,
    maximize_launched_window,
    centered_position,
    panel_animation_step,
    panel_vertical_span,
    pinned_window_command,
    place_window,
    panel_x_for_state,
    webkit_cookie_storage_path,
    webkit_cache_directory,
    launcher_page_key,
    favicon_cache_path,
    launcher_application_id,
    same_origin,
    set_system_muted,
    set_system_volume,
    spiral_layout,
    spiral_rectangles,
    terminal_argv,
    terminal_session_key,
    volume_icon_name,
    volume_state_from_pactl,
    volume_state_from_wpctl,
    volume_status_from_pactl,
    volume_status_from_wpctl,
)
from ai_bar.xembed_tray import TRAY_BACKGROUND_RGB, TRAY_COLOR_VALUES
from ai_bar.config import default_config


class RecordingAudioSourceTests(unittest.TestCase):
    @patch("ai_bar.app.run_text_command")
    def test_sources_distinguish_microphones_from_computer_audio(self, run):
        run.return_value = json.dumps([
            {"name": "alsa_input.internal", "description": "Microfono integrato"},
            {"name": "bluez_input.headset", "description": "Cuffie Bluetooth"},
            {"name": "alsa_output.speakers.monitor", "description": "Altoparlanti",
             "monitor_source": "alsa_output.speakers"},
            {"name": "custom_loopback", "description": "USB",
             "properties": {"device.class": "monitor"}},
        ])
        self.assertEqual(recording_audio_sources(), [
            ("alsa_input.internal", "Microfono / ingresso — Microfono integrato"),
            ("bluez_input.headset", "Microfono / ingresso — Cuffie Bluetooth"),
            ("alsa_output.speakers.monitor", "Audio del computer — Altoparlanti"),
            ("custom_loopback", "Audio del computer — USB"),
        ])
        run.assert_called_once_with(["pactl", "--format=json", "list", "sources"])

    @patch("ai_bar.app.run_text_command")
    def test_missing_audio_server_or_invalid_response_leaves_video_available(self, run):
        for output in ("", "not json", "null", "{}", "[]"):
            with self.subTest(output=output):
                run.return_value = output
                self.assertEqual(recording_audio_sources(), [])

    @patch("ai_bar.app.run_text_command")
    def test_missing_description_uses_source_name_and_invalid_entries_are_skipped(self, run):
        run.return_value = json.dumps([{}, None, {"name": "usb_mic"}, {"name": "speakers.monitor"}])
        self.assertEqual(recording_audio_sources(), [
            ("usb_mic", "Microfono / ingresso — usb_mic"),
            ("speakers.monitor", "Audio del computer — speakers.monitor"),
        ])

    @patch("ai_bar.app.run_text_command")
    def test_muted_microphone_is_identified_without_changing_device_settings(self, run):
        run.return_value = json.dumps([
            {"name": "mic", "description": "Integrato", "monitor_source": None, "mute": True},
        ])
        self.assertEqual(recording_audio_sources(), [
            ("mic", "Microfono / ingresso — Integrato (silenziato)"),
        ])
        run.assert_called_once_with(["pactl", "--format=json", "list", "sources"])

    @patch("ai_bar.app.recording_audio_sources")
    def test_dialog_refreshes_devices_keeps_selection_and_supports_cancel(self, sources):
        sources.return_value = [("mic", "Microfono integrato"), ("output.monitor", "Audio del computer")]
        window = AiBarWindow.__new__(AiBarWindow)
        Gtk.Window.__init__(window)
        self.addCleanup(window.destroy)
        window.recording_audio_source = "mic"
        dialogs = []
        responses = [(Gtk.ResponseType.OK, "output.monitor"), (Gtk.ResponseType.CANCEL, "mic")]
        def respond(dialog):
            dialogs.append(dialog)
            combo = next(child for child in dialog.get_content_area().get_children()
                         if isinstance(child, Gtk.ComboBoxText))
            self.assertEqual(combo.get_active_id(), "mic")
            response, selection = responses.pop(0)
            combo.set_active_id(selection)
            return response
        with patch.object(Gtk.Dialog, "run", respond):
            self.assertEqual(window._choose_recording_audio_source(), "output.monitor")
            self.assertIsNone(window._choose_recording_audio_source())
        self.assertEqual(sources.call_count, 2)
        self.assertTrue(all(not dialog.get_visible() for dialog in dialogs))

    @patch("ai_bar.app.recording_audio_sources", return_value=[])
    def test_disconnected_device_falls_back_to_no_audio(self, sources):
        window = AiBarWindow.__new__(AiBarWindow)
        Gtk.Window.__init__(window)
        self.addCleanup(window.destroy)
        window.recording_audio_source = "disconnected_usb_mic"
        def accept(dialog):
            combo = next(child for child in dialog.get_content_area().get_children()
                         if isinstance(child, Gtk.ComboBoxText))
            self.assertEqual(combo.get_active_id(), "")
            return Gtk.ResponseType.OK
        with patch.object(Gtk.Dialog, "run", accept):
            self.assertEqual(window._choose_recording_audio_source(), "")


class RecordingAreaSelectorTests(unittest.TestCase):
    def choose(self, interact):
        window = AiBarWindow.__new__(AiBarWindow)
        errors = []
        def run_interaction():
            selector = next(widget for widget in Gtk.Window.list_toplevels()
                            if isinstance(widget, RecordingAreaSelector))
            try:
                interact(selector)
            except Exception as exc:
                errors.append(exc)
                selector.response(Gtk.ResponseType.CANCEL)
            return False
        GLib.idle_add(run_interaction)
        result = window._choose_recording_area()
        if errors:
            raise errors[0]
        self.assertFalse(any(isinstance(widget, RecordingAreaSelector) and widget.get_visible()
                             for widget in Gtk.Window.list_toplevels()))
        return result

    def emit_pointer(self, selector, signal_name, event_type, x, y):
        event = Gdk.Event.new(event_type)
        event.window = selector.get_window()
        event.x, event.y = x, y
        if event_type != Gdk.EventType.MOTION_NOTIFY:
            event.button = 1
        selector.emit(signal_name, event)

    def drag(self, selector, start, end):
        self.emit_pointer(selector, "button-press-event", Gdk.EventType.BUTTON_PRESS, *start)
        self.emit_pointer(selector, "motion-notify-event", Gdk.EventType.MOTION_NOTIFY, *end)
        self.emit_pointer(selector, "button-release-event", Gdk.EventType.BUTTON_RELEASE, *end)

    def test_drag_in_both_directions_returns_the_selected_screen_coordinates(self):
        for start, end in (((50, 60), (691, 539)), ((691, 539), (50, 60))):
            with self.subTest(start=start):
                area = self.choose(lambda selector: self.drag(selector, start, end))
                self.assertEqual((area.x, area.y, area.width, area.height), (50, 60, 641, 479))

    def test_selection_is_clamped_to_desktop_bounds(self):
        root = Gdk.get_default_root_window()
        area = self.choose(lambda selector: self.drag(
            selector, (root.get_width() - 100, root.get_height() - 100),
            (root.get_width() + 100, root.get_height() + 100)))
        self.assertEqual((area.width, area.height), (100, 100))

    def test_escape_cancels_and_a_click_without_drag_does_not_record(self):
        def interact(selector):
            responses = []
            selector.connect("response", lambda _dialog, response: responses.append(response))
            self.drag(selector, (50, 60), (50, 60))
            self.assertEqual(responses, [])
            event = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
            event.keyval = Gdk.KEY_Escape
            selector.emit("key-press-event", event)
            self.assertEqual(responses, [Gtk.ResponseType.CANCEL])
        self.assertIsNone(self.choose(interact))

    def test_scaled_desktop_returns_physical_pixels_for_ffmpeg(self):
        with patch.object(RecordingAreaSelector, "get_scale_factor", return_value=2):
            area = self.choose(lambda selector: self.drag(selector, (50, 60), (691, 539)))
        self.assertEqual((area.x, area.y, area.width, area.height), (100, 120, 1282, 958))

    def test_unavailable_input_grab_cancels_selection(self):
        window = AiBarWindow.__new__(AiBarWindow)
        with patch.object(Gdk.Seat, "grab", return_value=Gdk.GrabStatus.ALREADY_GRABBED):
            self.assertIsNone(window._choose_recording_area())


class ScreenRecordingTests(unittest.TestCase):
    def setUp(self):
        self.window = AiBarWindow.__new__(AiBarWindow)
        self.window.recording_process = None
        self.window.recording_path = None
        self.window.recording_stopping = False
        self.window.recording_audio_source = ""
        self.window._choose_recording_audio_source = Mock(return_value="")
        self.window._choose_recording_area = Mock(return_value=SimpleNamespace(
            x=2021, y=137, width=641, height=479))
        self.window._show_error = Mock()
        self.window._monitor_geometry = Mock(return_value=SimpleNamespace(
            x=1920, y=0, width=1080, height=1920))
        self.button = self.window._build_screen_recording_button()
        self.addCleanup(self.button.destroy)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        patcher = patch("ai_bar.app.GLib.get_user_special_dir", return_value=self.temporary.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch("ai_bar.app.Gio.Subprocess.new")
    @patch.dict(os.environ, {"DISPLAY": ":7", "XDG_SESSION_TYPE": "x11"})
    def test_click_starts_recording_and_second_click_stops_then_saves(self, spawn):
        process = spawn.return_value
        self.button.clicked()
        argv, flags = spawn.call_args.args
        self.assertEqual(argv[0], "ffmpeg")
        self.assertEqual(argv[argv.index("-video_size") + 1], "641x479")
        self.assertEqual(argv[argv.index("-i") + 1], ":7+2021,137")
        self.assertEqual(argv[argv.index("-vf") + 1], "pad=ceil(iw/2)*2:ceil(ih/2)*2")
        self.assertEqual(argv[argv.index("-framerate") + 1], "30")
        self.assertEqual(Path(argv[-1]).parent, Path(self.temporary.name) / "Registrazioni")
        self.assertEqual(Path(argv[-1]).suffix, ".mp4")
        self.assertFalse(flags & Gio.SubprocessFlags.STDIN_PIPE)
        self.assertTrue(self.button.get_style_context().has_class("recording"))
        self.assertEqual(self.button.get_tooltip_text(), "Ferma e salva la registrazione")
        self.window._choose_recording_audio_source.assert_called_once_with()
        self.window._choose_recording_area.assert_called_once_with()
        self.button.clicked()
        self.window._choose_recording_audio_source.assert_called_once_with()
        self.window._choose_recording_area.assert_called_once_with()
        process.send_signal.assert_called_once_with(signal.SIGINT)
        self.assertFalse(self.button.get_sensitive())
        self.assertIs(self.window.recording_process, process)
        process.communicate_utf8_finish.return_value = (True, None, "")
        process.get_successful.return_value = False
        process.get_if_exited.return_value = True
        process.get_exit_status.return_value = 255
        callback = process.communicate_utf8_async.call_args.args[2]
        callback(process, Mock())
        self.assertIsNone(self.window.recording_process)
        self.assertTrue(self.button.get_sensitive())
        self.assertFalse(self.button.get_style_context().has_class("recording"))
        self.assertIn(argv[-1], self.button.get_tooltip_text())
        self.window._show_error.assert_not_called()

    @patch("ai_bar.app.Gio.Subprocess.new")
    def test_cancel_does_not_start_a_recording_or_create_a_file(self, spawn):
        self.window._choose_recording_audio_source.return_value = None
        self.button.clicked()
        self.window._choose_recording_area.assert_not_called()
        spawn.assert_not_called()
        self.assertIsNone(self.window.recording_process)
        self.assertEqual(list(Path(self.temporary.name).iterdir()), [])

    @patch("ai_bar.app.Gio.Subprocess.new")
    def test_cancel_area_selection_does_not_start_recording_or_create_a_file(self, spawn):
        self.window._choose_recording_area.return_value = None
        self.button.clicked()
        spawn.assert_not_called()
        self.assertIsNone(self.window.recording_process)
        self.assertTrue(self.button.get_sensitive())
        self.assertFalse(self.button.get_style_context().has_class("recording"))
        self.assertEqual(list(Path(self.temporary.name).iterdir()), [])

    @patch("ai_bar.app.Gio.Subprocess.new")
    def test_selected_microphone_and_system_audio_are_captured_as_aac(self, spawn):
        for source in ("alsa_input.laptop", "alsa_output.headphones.monitor"):
            with self.subTest(source=source):
                self.window.recording_process = None
                self.window._choose_recording_audio_source.return_value = source
                self.button.clicked()
                argv = spawn.call_args.args[0]
                inputs = [argv[i + 1] for i, option in enumerate(argv) if option == "-i"]
                self.assertEqual(inputs[1], source)
                self.assertIn("pulse", argv)
                self.assertNotIn("-an", argv)
                self.assertEqual(argv[argv.index("-c:a") + 1], "aac")
                self.assertEqual(argv[argv.index("-af") + 1], "aresample=async=1:first_pts=0")
                self.assertEqual(self.window.recording_audio_source, source)

    @patch("ai_bar.app.Gio.Subprocess.new")
    def test_without_audio_has_no_audio_input(self, spawn):
        self.button.clicked()
        argv = spawn.call_args.args[0]
        self.assertIn("-an", argv)
        self.assertNotIn("pulse", argv)
        self.assertEqual(argv.count("-i"), 1)

    @patch("ai_bar.app.Gio.Subprocess.new", side_effect=GLib.Error("ffmpeg assente"))
    def test_launch_error_leaves_button_ready(self, spawn):
        self.button.clicked()
        self.assertIsNone(self.window.recording_process)
        self.assertTrue(self.button.get_sensitive())
        self.assertFalse(self.button.get_style_context().has_class("recording"))
        self.window._show_error.assert_called_once()

    @patch("ai_bar.app.Gio.Subprocess.new")
    def test_encoder_failure_is_reported_and_allows_retry(self, spawn):
        process = spawn.return_value
        self.button.clicked()
        process.communicate_utf8_finish.return_value = (True, None, "Cannot open display")
        process.get_successful.return_value = False
        callback = process.communicate_utf8_async.call_args.args[2]
        callback(process, Mock())
        self.assertIsNone(self.window.recording_process)
        self.assertEqual(self.button.get_tooltip_text(), "Registra lo schermo")
        self.window._show_error.assert_called_once()
        self.assertIn("Cannot open display", self.window._show_error.call_args.args[0])

    @patch("ai_bar.app.Gio.Subprocess.new")
    def test_shutdown_stops_and_waits_for_video_finalization(self, spawn):
        self.button.clicked()
        process = spawn.return_value
        self.window._stop_screen_recording(wait=True)
        process.send_signal.assert_called_once_with(signal.SIGINT)
        process.wait.assert_called_once_with(None)
        self.assertIsNone(self.window.recording_process)

    @patch("ai_bar.app.os.execvp")
    @patch("ai_bar.app.Gtk.main_quit")
    def test_reload_and_destroy_finalize_the_recording(self, quit_main, execvp):
        window = SimpleNamespace(
            _stop_screen_recording=Mock(), xapp_tray_host=None, tray_host=None,
            embedded_window_xids={}, ssh_tray=Mock(),
            volume_update_timeout_id=None, panel_animation_id=None,
            window_list_poll_id=None, super_toggle=None, window_cycle=None)
        AiBarWindow._reload(window)
        window._stop_screen_recording.assert_called_once_with(wait=True)
        self.assertEqual(window.ssh_tray.mock_calls, [call.force_exit(), call.wait(None)])
        execvp.assert_called_once()
        window._stop_screen_recording.reset_mock()
        AiBarWindow._on_destroy(window, window)
        window._stop_screen_recording.assert_called_once_with(wait=True)
        quit_main.assert_called_once_with()

    @patch("ai_bar.app.os.execvp")
    @patch("ai_bar.app.restore_x11_window")
    @patch.dict(os.environ)
    def test_reload_restores_embedded_windows_after_exec(self, restore, execvp):
        window = SimpleNamespace(
            _stop_screen_recording=Mock(), xapp_tray_host=None, tray_host=None,
            embedded_window_xids={"window:chatgpt": 20}, ssh_tray=None,
        )
        AiBarWindow._reload(window)
        restore.assert_not_called()
        execvp.assert_called_once()
        self.assertEqual(json.loads(os.environ["AI_BAR_RESTORE_XIDS"]), [20])
        self.assertFalse(AiBarWindow._restore_native_windows_after_reload(window))
        restore.assert_called_once_with(20)
        self.assertNotIn("AI_BAR_RESTORE_XIDS", os.environ)

    @patch("ai_bar.app.Gio.Subprocess.new")
    @patch.dict(os.environ, {"XDG_SESSION_TYPE": "wayland"})
    def test_wayland_reports_unsupported_capture(self, spawn):
        self.button.clicked()
        spawn.assert_not_called()
        self.window._show_error.assert_called_once()


class FilesystemSyncTests(unittest.TestCase):
    def setUp(self):
        self.window = AiBarWindow.__new__(AiBarWindow)
        Gtk.Window.__init__(self.window)
        self.window._show_error = Mock()
        self.button = Gtk.Button(label="Sync")
        self.addCleanup(self.window.destroy)
        self.addCleanup(self.button.destroy)

    @patch.object(Gtk.MessageDialog, "set_keep_above")
    @patch("ai_bar.app.Gio.Subprocess.new")
    def test_sync_dialog_stays_open_until_the_command_finishes(self, spawn, set_keep_above):
        self.window._sync_filesystems(self.button)

        spawn.assert_called_once_with(["sync"], Gio.SubprocessFlags.NONE)
        set_keep_above.assert_called_once_with(True)
        dialog, = [window for window in Gtk.Window.list_toplevels()
                   if window.get_transient_for() is self.window]
        self.assertTrue(dialog.get_visible())
        self.assertFalse(dialog.get_modal())
        self.assertTrue(self.window.get_sensitive())
        self.assertFalse(self.button.get_sensitive())
        self.assertTrue(dialog.emit("delete-event", Gdk.Event.new(Gdk.EventType.DELETE)))
        self.assertTrue(dialog.get_visible())

        process = spawn.return_value
        finish = process.wait_check_async.call_args.args[1]
        finish(process, None)

        process.wait_check_finish.assert_called_once_with(None)
        self.assertFalse(dialog.get_visible())
        self.assertTrue(self.button.get_sensitive())
        self.window._show_error.assert_not_called()

    @patch("ai_bar.app.Gio.Subprocess.new")
    def test_failed_sync_closes_the_wait_dialog_and_reports_the_error(self, spawn):
        process = spawn.return_value
        process.wait_check_finish.side_effect = GLib.Error(message="sync failed")
        self.window._sync_filesystems(self.button)
        dialog, = [window for window in Gtk.Window.list_toplevels()
                   if window.get_transient_for() is self.window]
        process.wait_check_async.call_args.args[1](process, None)

        self.assertFalse(dialog.get_visible())
        self.assertTrue(self.button.get_sensitive())
        self.assertIn("sync failed", self.window._show_error.call_args.args[0])


class KeyboardNavigationTests(unittest.TestCase):
    def setUp(self):
        self.window = AiBarWindow.__new__(AiBarWindow)
        Gtk.Window.__init__(self.window)
        self.addCleanup(self.window.destroy)
        self.window.connect("key-press-event", self.window._on_key_press)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.window.add(box)
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_min_children_per_line(2)
        flow.set_max_children_per_line(2)
        self.buttons = [Gtk.Button(label=str(i)) for i in range(4)]
        for button in self.buttons:
            self.window._add_flow_child(flow, button)
        self.window.window_flow = flow
        box.pack_start(flow, False, False, 0)
        self.last = Gtk.Button(label="Other group")
        box.pack_start(self.last, False, False, 0)
        self.entry = Gtk.Entry()
        box.pack_start(self.entry, False, False, 0)
        self.terminal = Vte.Terminal()
        notebook = Gtk.Notebook()
        notebook.append_page(self.terminal, Gtk.Label(label="Terminal"))
        box.pack_start(notebook, True, True, 0)
        self.window.show_all()
        while Gtk.events_pending():
            Gtk.main_iteration()

    def press(self, key, state=0):
        event = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
        event.keyval = key
        event.state = state
        return self.window.emit("key-press-event", event)

    def test_arrows_follow_button_positions_and_cross_groups(self):
        self.buttons[0].grab_focus()
        for key, target in (
            (Gdk.KEY_Right, self.buttons[1]),
            (Gdk.KEY_Down, self.buttons[3]),
            (Gdk.KEY_Left, self.buttons[2]),
            (Gdk.KEY_Up, self.buttons[0]),
            (Gdk.KEY_Down, self.buttons[2]),
            (Gdk.KEY_Down, self.last),
        ):
            self.assertTrue(self.press(key))
            self.assertIs(self.window.get_focus(), target)

    def test_enter_activates_selected_button_once(self):
        clicked = Mock()
        self.buttons[1].connect("clicked", clicked)
        self.buttons[1].grab_focus()
        for key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            clicked.reset_mock()
            self.assertTrue(self.press(key))
            clicked.assert_called_once_with(self.buttons[1])

    def test_disabled_and_hidden_buttons_are_skipped(self):
        self.buttons[2].set_sensitive(False)
        self.buttons[3].hide()
        self.buttons[0].grab_focus()
        self.assertTrue(self.press(Gdk.KEY_Down))
        self.assertIs(self.window.get_focus(), self.last)
        self.assertTrue(self.press(Gdk.KEY_Down))
        self.assertIs(self.window.get_focus(), self.last)

    def test_editing_widgets_keep_their_keys(self):
        for widget in (self.entry, self.terminal):
            widget.grab_focus()
            for key in (Gdk.KEY_Left, Gdk.KEY_Down, Gdk.KEY_Return):
                event = SimpleNamespace(keyval=key, state=0)
                self.assertFalse(self.window._on_key_press(self.window, event))
                self.assertIs(self.window.get_focus(), widget)

    def test_opening_panel_focuses_dock_without_launching(self):
        clicked = Mock()
        self.buttons[0].connect("clicked", clicked)
        self.terminal.grab_focus()
        self.assertFalse(self.window._focus_panel_controls())
        self.assertIs(self.window.get_focus(), self.buttons[0])
        self.assertTrue(self.window.get_focus_visible())
        clicked.assert_not_called()


class ClockLayoutTests(unittest.TestCase):
    def setUp(self):
        thread_patch = patch("ai_bar.app.threading.Thread")
        self.thread = thread_patch.start()
        self.addCleanup(thread_patch.stop)
        self.ip_timer = Mock(return_value=43)
        timeout_add = GLib.timeout_add

        def add_timeout(interval, callback, *args):
            if getattr(callback, "__func__", None) is AiBarWindow._toggle_ip:
                return self.ip_timer(interval, callback, *args)
            return timeout_add(interval, callback, *args)

        timer_patch = patch("ai_bar.app.GLib.timeout_add", side_effect=add_timeout)
        timer_patch.start()
        self.addCleanup(timer_patch.stop)
        remove_patch = patch("ai_bar.app.GLib.source_remove")
        remove_patch.start()
        self.addCleanup(remove_patch.stop)

    @patch("ai_bar.app.GLib.timeout_add_seconds", return_value=42)
    @patch("ai_bar.app.GLib.source_remove")
    def test_time_beside_stacked_date_and_ip_and_stops_on_destroy(self, remove, timeout):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        clock = window._build_clock()
        self.assertEqual(window.clock_details.get_children(),
                         [window.date_label, window.public_ip_link])
        self.assertEqual(window.clock_box.get_children(),
                         [window.time_label, window.clock_details])
        self.assertEqual(window.clock_box.get_orientation(), Gtk.Orientation.HORIZONTAL)
        self.assertEqual(window.clock_details.get_orientation(), Gtk.Orientation.VERTICAL)
        self.assertEqual(window.public_ip_label.get_xalign(), 0)
        self.assertEqual(window.public_ip_label.get_text(), "IP esterno: —")
        timeout.assert_any_call(60, window._refresh_public_ip)
        clock.destroy()
        self.assertCountEqual(remove.call_args_list, [call(42), call(43)])
        self.assertFalse(window._show_public_ip("203.0.113.7", 125))
        self.assertEqual(window.public_ip_label.get_text(), "IP esterno: —")

    @patch("ai_bar.app.GLib.timeout_add_seconds")
    def test_ip_display_alternates_every_three_seconds(self, _timeout):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        clock = window._build_clock()
        self.addCleanup(clock.destroy)
        clock.show_all()
        self.ip_timer.assert_called_once()
        interval, toggle = self.ip_timer.call_args.args
        self.assertEqual(interval, 3000)
        stack = window.public_ip_link.get_child()
        self.assertIs(stack.get_visible_child(), window.public_ip_label)

        with patch("ai_bar.app.socket.socket") as socket:
            connection = socket.return_value.__enter__.return_value
            connection.getsockname.return_value = ("192.168.1.20", 45000)
            self.assertTrue(toggle())
            self.assertEqual(stack.get_visible_child().get_text(), "IP locale: 192.168.1.20")
            window._show_public_ip("203.0.113.7", 125)
            self.assertEqual(stack.get_visible_child().get_text(), "IP locale: 192.168.1.20")
            self.assertTrue(toggle())
            self.assertEqual(stack.get_visible_child().get_text(), "IP esterno: 203.0.113.7")
            connection.connect.side_effect = OSError("offline")
            self.assertTrue(toggle())
            self.assertEqual(stack.get_visible_child().get_text(), "IP locale: —")

    @patch("ai_bar.app.GLib.timeout_add_seconds")
    def test_tiling_button_sits_beside_ip_and_fills_header_height(self, _timeout):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        window._tile_windows_spiral = Mock()
        host = Gtk.Window()
        self.addCleanup(host.destroy)
        header = window._build_clock()
        host.add(header)
        host.show_all()
        clock, _screenshot, tile = header.get_children()
        self.assertIs(clock.get_child(), window.clock_box)
        self.assertEqual(window.clock_box.get_halign(), Gtk.Align.START)
        self.assertEqual(window.time_label.get_xalign(), 0)
        self.assertEqual(window.public_ip_link.get_child().get_children(),
                         [window.public_ip_label, window.local_ip_label])
        self.assertIs(window.clock_details.get_children()[-1], window.public_ip_link)
        self.assertEqual(tile.get_tooltip_text(), "Affianca le finestre a chiocciola")
        self.assertEqual(tile.get_allocated_height(), header.get_allocated_height())
        self.assertGreater(tile.get_allocated_height(), 1)
        self.assertEqual(tile.get_child().get_pixel_size(), 20)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode("utf-8"))
        style = tile.get_style_context()
        style.add_provider(provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        for state in (Gtk.StateFlags.NORMAL, Gtk.StateFlags.PRELIGHT, Gtk.StateFlags.ACTIVE):
            self.assertEqual(style.get_border(state).left, 0)
            self.assertEqual(style.get_color(state).to_string(), "rgb(242,242,238)")
        tile.emit("clicked")
        window._tile_windows_spiral.assert_called_once_with(tile)

    @patch("ai_bar.app.GLib.timeout_add_seconds")
    def test_ip_menu_items_open_the_network_tools(self, _timeout):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        window._launch = Mock()
        window._launch_cruscotto = Mock()
        clock = window._build_clock()
        self.addCleanup(clock.destroy)
        items = window.public_ip_menu.get_children()
        self.assertEqual([item.get_label() for item in items],
                         ["LibreSpeed", "Speedometer 2", "FRITZ!Box", "FritzMonitor", "Cruscotto PC"])
        for item in items:
            item.activate()
        self.assertEqual(window._launch.call_args_list, [
            call(["gtk-launch", "chrome-nbiekbfobbodclgbbjnmabmomekfpaap-Default.desktop"]),
            call(["google-chrome", "--app=https://browserbench.org/Speedometer2.0/"]),
            call(["google-chrome", "--app=http://192.168.178.1/"]),
            call(["google-chrome", "--app=http://127.0.0.1:8090/"]),
        ])
        window._launch_cruscotto.assert_called_once_with()

    @unittest.skipIf(X is None, "python-xlib not available")
    @patch("ai_bar.app.GLib.timeout_add_seconds")
    def test_both_pointer_buttons_open_the_ip_menu_during_both_phases(self, _timeout):
        from Xlib.ext import xtest

        display = xlib_display.Display()
        self.addCleanup(display.close)
        if not display.has_extension("XTEST"):
            self.skipTest("XTEST not available")
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        window._launch = Mock()
        host = Gtk.Window()
        self.addCleanup(host.destroy)
        host.add(window._build_clock())
        host.show_all()
        _, root_x, root_y = host.get_window().get_origin()

        for label in (window.public_ip_label, window.local_ip_label):
            with self.subTest(label=label.get_text()):
                window.ip_stack.set_visible_child(label)
                host.get_display().sync()
                x, y = window.public_ip_link.translate_coordinates(host, 4, 4)
                xtest.fake_input(display, X.MotionNotify, x=root_x + x, y=root_y + y)
                for button in (2, 1, 3):
                    xtest.fake_input(display, X.ButtonPress, button)
                    xtest.fake_input(display, X.ButtonRelease, button)
                    display.sync()
                    loop = GLib.MainLoop()
                    GLib.timeout_add(50, lambda: (loop.quit(), False)[1])
                    loop.run()
                    self.assertEqual(window.public_ip_menu.get_mapped(), button in (1, 3), f"button {button}")
                    if button in (1, 3):
                        window.public_ip_menu.popdown()
                    window._launch.assert_not_called()

    @patch("ai_bar.app.GLib.timeout_add_seconds")
    def test_screenshot_and_window_tiling_stay_together_at_the_right_edge(self, _timeout):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        window._launch = Mock()
        host = Gtk.Window()
        self.addCleanup(host.destroy)
        header = window._build_clock()
        host.add(header)
        host.show_all()

        clock, screenshot, tile = header.get_children()
        self.assertEqual(clock.get_child().get_children(), [window.time_label, window.clock_details])
        self.assertEqual(screenshot.get_tooltip_text(), "Screenshot")
        self.assertTrue(screenshot.get_style_context().has_class("tray-icon-cell"))
        self.assertEqual(screenshot.get_child().get_children()[0].get_icon_name()[0], "camera-photo-symbolic")
        self.assertEqual(tile.get_tooltip_text(), "Affianca le finestre a chiocciola")
        header_area = header.get_allocation()
        for width in (400, 540):
            with self.subTest(width=width):
                header_area.width = width
                header.size_allocate(header_area)
                clock_area = clock.get_allocation()
                screenshot_area = screenshot.get_allocation()
                tile_area = tile.get_allocation()
                self.assertEqual(tile_area.x + tile_area.width, header_area.x + width)
                self.assertEqual(screenshot_area.x + screenshot_area.width, tile_area.x)
                self.assertEqual(clock_area.x, header_area.x)
                self.assertGreaterEqual(screenshot_area.x - (clock_area.x + clock_area.width), 16)
        screenshot.clicked()
        window._launch.assert_called_once_with(["/usr/bin/mate-screenshot", "--area"])

    @patch("ai_bar.app.GLib.timeout_add_seconds")
    def test_clock_omits_screenshot_when_unconfigured(self, _timeout):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        window.config["tray"]["items"] = []
        header = window._build_clock()
        self.addCleanup(header.destroy)

        clock, tile = header.get_children()
        self.assertEqual(clock.get_child().get_children(), [window.time_label, window.clock_details])
        self.assertEqual(tile.get_tooltip_text(), "Affianca le finestre a chiocciola")

    @patch("ai_bar.app.GLib.timeout_add_seconds")
    @patch("ai_bar.app.GLib.idle_add")
    @patch("ai_bar.app.urllib.request.urlopen")
    def test_public_ip_fetch_runs_in_worker_and_updates_via_idle(self, urlopen, idle, _timeout):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        clock = window._build_clock()
        self.addCleanup(clock.destroy)
        fetch = self.thread.call_args.kwargs["target"]
        urlopen.assert_not_called()
        response = urlopen.return_value.__enter__.return_value
        response.read.return_value = b"203.0.113.7\n"
        with patch("ai_bar.app.time.monotonic", side_effect=[10, 10.125]):
            fetch()
        urlopen.assert_called_once_with("https://api.ipify.org", timeout=5)
        idle.assert_called_once_with(window._show_public_ip, "203.0.113.7", 125)
        self.assertFalse(window._show_public_ip("203.0.113.7", 125))
        self.assertEqual(window.public_ip_label.get_text(), "IP esterno: 203.0.113.7")
        for result in (b"invalid", OSError("offline")):
            with self.subTest(result=result):
                idle.reset_mock()
                if isinstance(result, Exception):
                    urlopen.side_effect = result
                else:
                    response.read.return_value = result
                fetch()
                idle.assert_called_once_with(window._show_public_ip, "—", None)

    @patch("ai_bar.app.GLib.timeout_add_seconds")
    def test_public_ip_color_tracks_latency_and_clears_previous_state(self, _timeout):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        clock = window._build_clock()
        self.addCleanup(clock.destroy)
        for latency, expected in ((50, "fast"), (200, "fast"),
                                  (201, "medium"), (800, "medium"),
                                  (801, "slow"), (None, "slow"), (100, "fast")):
            with self.subTest(latency=latency):
                window._show_public_ip("—" if latency is None else "203.0.113.7", latency)
                style = window.public_ip_label.get_style_context()
                for state in ("fast", "medium", "slow"):
                    self.assertEqual(style.has_class(f"connection-{state}"), state == expected)
                tooltip = window.public_ip_label.get_tooltip_text()
                self.assertIn("non disponibile" if latency is None else f"{latency:.0f} ms", tooltip)

    @unittest.skipIf(X is None, "python-xlib not available")
    def test_focus_returns_false_for_a_destroyed_x11_window(self):
        display = xlib_display.Display()
        window = display.screen().root.create_window(
            0, 0, 10, 10, 0, X.CopyFromParent)
        xid = window.id
        window.destroy()
        display.sync()
        self.assertFalse(focus_x11_window(xid))
        display.close()

    @patch("ai_bar.app.GLib.timeout_add_seconds")
    def test_clock_click_opens_google_calendar_in_chrome(self, _timeout_add):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        window.config["clock"].update(time_format="time", date_format="date")
        window._launch = Mock()
        header = window._build_clock()
        self.addCleanup(header.destroy)
        clock = header.get_children()[0]
        self.assertEqual(window.time_label.get_text(), "time")
        self.assertEqual(window.date_label.get_text(), "date")
        self.assertTrue(window.time_label.is_ancestor(clock))
        self.assertTrue(window.date_label.is_ancestor(clock))
        event = Gdk.Event.new(Gdk.EventType.BUTTON_PRESS)
        event.button = 1
        self.assertTrue(clock.emit("button-press-event", event))
        window._launch.assert_called_once_with(
            ["google-chrome", "https://calendar.google.com/"]
        )

        window._launch.reset_mock()
        for button in (2, 3):
            event.button = button
            self.assertFalse(clock.emit("button-press-event", event))
        window._launch.assert_not_called()

    @patch("ai_bar.app.GLib.timeout_add_seconds")
    def test_clock_click_uses_configured_command_or_is_disabled(self, _timeout_add):
        for command in (["firefox", "https://calendar.google.com/"], "gsimplecal", None):
            with self.subTest(command=command):
                window = AiBarWindow.__new__(AiBarWindow)
                window.config = default_config()
                window.config["clock"]["command"] = command
                window._launch = Mock()
                header = window._build_clock()
                self.addCleanup(header.destroy)
                clock = header.get_children()[0]
                event = Gdk.Event.new(Gdk.EventType.BUTTON_PRESS)
                event.button = 1
                self.assertEqual(clock.emit("button-press-event", event), command is not None)
                if command is None:
                    window._launch.assert_not_called()
                else:
                    window._launch.assert_called_once_with(command)

    def test_natural_wrap_box_wraps_without_table_columns(self):
        wrap = NaturalWrapBox(spacing=6)
        widgets = []
        for width in (40, 220, 90, 70):
            widget = Gtk.DrawingArea()
            widget.set_size_request(width, 30)
            wrap.add(widget)
            widgets.append(widget)

        window = Gtk.Window()
        window.set_default_size(350, 100)
        window.add(wrap)
        window.show_all()
        while Gtk.events_pending():
            Gtk.main_iteration()

        allocations = [widget.get_allocation() for widget in widgets]
        self.assertEqual(
            [(item.x, item.y, item.width, item.height) for item in allocations],
            [
                (0, 0, 40, 30),
                (46, 0, 220, 30),
                (0, 36, 90, 30),
                (96, 36, 70, 30),
            ],
        )

        window.destroy()

    def test_panel_and_buttons_use_flat_surfaces(self):
        panel_css = CSS.split("#ai-bar {", 1)[1].split("}", 1)[0]
        button_css = CSS.split("button {", 1)[1].split("}", 1)[0]

        self.assertIn("background: #2b2f32;", panel_css)
        self.assertNotIn("linear-gradient", CSS)
        self.assertIn("background-image: none;", button_css)
        self.assertIn("box-shadow: none;", button_css)

    def test_page_actions_quick_launchers_and_tray_icons_are_transparent(self):
        page_action_css = CSS.split("button.page-action-button {", 1)[1].split(
            "}", 1
        )[0]
        quick_launcher_css = CSS.split("button.quick-launcher-button {", 1)[1].split(
            "}", 1
        )[0]
        tray_css = CSS.split(".tray-icon-cell {", 1)[1].split("}", 1)[0]

        for transparent_css in (page_action_css, quick_launcher_css, tray_css):
            self.assertIn("background-color: transparent;", transparent_css)
            self.assertIn("border: 0;", transparent_css)
            self.assertIn("box-shadow: none;", transparent_css)

    def test_tray_window_separator_is_light_gray(self):
        separator_css = CSS.split(".tray-window-separator {", 1)[1].split("}", 1)[0]

        self.assertIn("background-color: #c0c0c0;", separator_css)

    def test_window_dock_marks_pinned_open_and_grouped_buttons_differently(self):
        pinned_css = CSS.split("button.window-button.pinned-window,", 1)[1].split(
            "}", 1
        )[0]
        underlined_css = CSS.split(
            ".window-flow flowboxchild.open-window,", 1
        )[1].split(
            "}", 1
        )[0]

        self.assertIn("border-color: #f2f2ee;", pinned_css)
        self.assertIn("border-width: 2px;", pinned_css)
        self.assertIn("border-bottom: 2px solid #ffea00;", underlined_css)
        self.assertIn("padding-bottom: 3px;", underlined_css)

    def test_terminal_frame_is_sunken_with_light_bottom_right_edges(self):
        terminal_css = CSS.split(".terminal-wrap {", 1)[1].split("}", 1)[0]

        self.assertIn("border-top: 1px solid #17191a;", terminal_css)
        self.assertIn("border-left: 1px solid #17191a;", terminal_css)
        self.assertIn("border-right: 1px solid #4a5054;", terminal_css)
        self.assertIn("border-bottom: 1px solid #4a5054;", terminal_css)
        self.assertIn("box-shadow: none;", terminal_css)

    def test_tool_and_session_buttons_have_rounder_corners(self):
        rounded_css = CSS.split("button.launcher-button,\nbutton.session-button {", 1)[1].split("}", 1)[0]
        self.assertIn("border-radius: 10px;", rounded_css)

    def test_volume_fill_tracks_system_level_without_changing_audio(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.volume_controls = []
        control = window._build_volume_control({})
        scale, label, icon = window.volume_controls[0]
        try:
            self.assertTrue(scale.get_has_origin())
            with patch("ai_bar.app.GLib.timeout_add") as schedule:
                for percent in (0, 25, 50, 100, 125):
                    window._show_volume_state(VolumeState(percent, False), update_scale=True)
                    self.assertEqual(scale.get_value(), min(percent, 100))
                    self.assertEqual(label.get_text(), f"{percent}%")
                window._show_volume_state(VolumeState(50, True), update_scale=True)
                self.assertEqual(scale.get_value(), 50)
                self.assertEqual(label.get_text(), "Mute")
                schedule.assert_not_called()
        finally:
            control.destroy()

    def test_microphone_left_of_mute_opens_dictation(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.volume_controls = []
        with patch("ai_bar.app.GLib.find_program_in_path", return_value="/opt/bin/wdict-live") as find:
            control = window._build_volume_control({})
        try:
            microphone, mute, slider, _label = control.get_children()
            self.assertTrue(mute.get_style_context().has_class("volume-mute-button"))
            self.assertEqual(microphone.get_image().get_icon_name()[0], "audio-input-microphone-symbolic")
            self.assertIsInstance(slider, Gtk.Scale)
            find.assert_called_once_with("wdict-live")
            with patch.object(window, "_launch") as launch:
                microphone.emit("clicked")
            launch.assert_called_once_with(["/opt/bin/wdict-live"])
        finally:
            control.destroy()

    def test_volume_has_no_dictation_button_without_the_launcher(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.volume_controls = []
        with patch("ai_bar.app.GLib.find_program_in_path", return_value=None):
            control = window._build_volume_control({})
        try:
            self.assertIsInstance(control.get_children()[1], Gtk.Scale)
        finally:
            control.destroy()

    def test_volume_leaves_room_for_three_status_buttons(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        window = AiBarWindow.__new__(AiBarWindow)
        window.volume_controls = []
        window.status_labels = []
        with patch("ai_bar.app.GLib.find_program_in_path", return_value="/opt/bin/wdict-live"):
            widgets = [window._build_volume_control({"command": ["pavucontrol"]})]
        for icon in ("preferences-desktop-display-symbolic", "system-software-install-symbolic", "preferences-system-symbolic"):
            widgets.append(window._build_status_button({"icon": icon, "icon_only": True}))
        row = NaturalWrapBox(spacing=6)
        for widget in widgets:
            row.add(widget)
        row.show_all()
        try:
            self.assertLessEqual(row.get_preferred_width().natural_width, 376)
            fixed_widths = [widget.get_preferred_width().natural_width for widget in widgets]
            minimum_width = sum(fixed_widths) + 6 * (len(widgets) - 1)
            volume_widths = []
            for width in (minimum_width, 376, 500, 376):
                with self.subTest(width=width):
                    allocation = Gdk.Rectangle()
                    allocation.width = width
                    allocation.height = row.get_preferred_height_for_width(width).natural_height
                    row.size_allocate(allocation)
                    positions = [widget.get_allocation() for widget in widgets]
                    volume_widths.append(positions[0].width)
                    self.assertEqual(len({position.y for position in positions}), 1)
                    self.assertEqual(len({position.height for position in positions}), 1)
                    self.assertEqual(positions[-1].x + positions[-1].width, width)
                    for index in (1, 2, 3):
                        self.assertEqual(positions[index].width, fixed_widths[index])
            self.assertGreater(volume_widths[2], volume_widths[1])
            self.assertEqual(volume_widths[3], volume_widths[1])
            widgets[-1].hide()
            row.size_allocate(allocation)
            self.assertEqual(widgets[0].get_allocated_width(), volume_widths[-1] + fixed_widths[-1] + 6)
        finally:
            row.destroy()
            Gtk.StyleContext.remove_provider_for_screen(Gdk.Screen.get_default(), provider)

    def test_compact_tools_fit_four_per_row_and_wrap_on_a_narrow_panel(self):
        screen = Gdk.Screen.get_default()
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.addCleanup(Gtk.StyleContext.remove_provider_for_screen, screen, provider)
        window = AiBarWindow.__new__(AiBarWindow)
        window.launcher_buttons = {}
        labels = [f"Tool {index + 1}" for index in range(12)]
        group = window._build_launcher_group({
            "title": "Tools",
            "columns": 4,
            "buttons": [
                {"label": label, "icon": "utilities-terminal-symbolic",
                 "command": ["sh"], "target": "terminal"}
                for label in labels
            ],
        })
        self.addCleanup(group.destroy)
        group.show_all()
        flow = group.get_children()[-1]
        buttons = [child.get_child() for child in flow.get_children()]
        self.assertEqual([button.get_tooltip_text() for button in buttons], labels)
        for button in buttons:
            padding = button.get_style_context().get_padding(button.get_state_flags())
            self.assertEqual((padding.top, padding.bottom), (2, 2))

        allocation = Gdk.Rectangle()
        allocation.width = 380
        allocation.height = flow.get_preferred_height_for_width(380).natural_height
        flow.size_allocate(allocation)
        rows = [button.get_allocation().y for button in buttons]
        self.assertEqual([rows.count(row) for row in sorted(set(rows))], [4, 4, 4])
        self.assertLessEqual(allocation.height, 136)

        allocation.width = 160
        allocation.height = flow.get_preferred_height_for_width(160).natural_height
        flow.size_allocate(allocation)
        self.assertGreater(len({button.get_allocation().y for button in buttons}), 3)

    def test_six_tools_fit_the_standard_panel_width_with_an_active_button(self):
        screen = Gdk.Screen.get_default()
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.addCleanup(Gtk.StyleContext.remove_provider_for_screen, screen, provider)
        window = AiBarWindow.__new__(AiBarWindow)
        window.launcher_buttons = {}
        labels = (
            "Menu", "ds-codex", "codex", "terminal", "Za", "Alexia",
            "Iris", "Hermes", "OpenCode", "Ollama", "Note", "Musica",
            "Calcolo", "Meteo", "Ricerca", "Preferiti", "Clipboard", "Terminale",
        )
        group = window._build_launcher_group({
            "title": "Tools",
            "columns": 6,
            "buttons": [
                {"label": label, "icon": "utilities-terminal-symbolic",
                 "command": ["sh"], "target": "terminal"}
                for label in labels
            ],
        })
        self.addCleanup(group.destroy)
        group.show_all()
        flow = group.get_children()[-1]
        buttons = [child.get_child() for child in flow.get_children()]
        buttons[labels.index("OpenCode")].get_style_context().add_class("active-launcher")
        allocation = Gdk.Rectangle()
        # A 400 px panel reserves 20 px of padding and 6 px for the resize handle.
        allocation.width = 374
        allocation.height = flow.get_preferred_height_for_width(380).natural_height
        flow.size_allocate(allocation)
        self.assertEqual(len({button.get_allocation().y for button in buttons}), 3)
        for button in buttons:
            label = button.get_child().get_children()[-1]
            self.assertFalse(label.get_layout().is_ellipsized(), label.get_text())

    def test_launcher_buttons_cycle_through_distinct_flat_colors(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.launcher_buttons = {}
        window._switch_terminal = Mock()
        group = window._build_launcher_group(
            {
                "title": "Tools",
                "buttons": [
                    {"label": "One", "command": ["one"], "target": "terminal"},
                    {"label": "Two", "command": ["two"], "target": "terminal"},
                    {"label": "Three", "command": ["three"], "target": "terminal"},
                ],
            }
        )

        flow = group.get_children()[-1]
        buttons = [child.get_child() for child in flow.get_children()]

        for button, color_class in zip(
            buttons,
            ("accent-blue", "accent-orange", "accent-green"),
        ):
            self.assertTrue(button.get_style_context().has_class(color_class))

        group.destroy()

    def test_dragging_a_tool_reorders_the_widgets_and_saves_the_group(self):
        first = {"label": "One", "command": ["one"], "target": "terminal"}
        pinned = {"label": "Firefox", "command": ["firefox"]}
        second = {"label": "Two", "command": ["two"], "target": "terminal"}
        third = {"label": "Three", "command": ["three"], "target": "terminal"}
        group = {"title": "Tools", "columns": 2, "buttons": [first, pinned, second, third]}
        window = AiBarWindow.__new__(AiBarWindow)
        window.launcher_buttons = {}
        window._switch_terminal = Mock()
        window.config = {"launcher_groups": [group]}
        directory = self.enterContext(tempfile.TemporaryDirectory())
        window.config_path = Path(directory) / "config.json"
        widget = window._build_launcher_group(group)
        self.addCleanup(widget.destroy)
        flow = widget.get_children()[-1]
        source, middle, destination = [child.get_child() for child in flow.get_children()]
        source.get_style_context().add_class("active-launcher")
        context = Gdk.DragContext()

        with (
            patch.object(Gtk, "drag_get_source_widget", return_value=source),
            patch.object(Gtk, "drag_finish") as finish,
        ):
            self.assertTrue(destination.emit("drag-drop", context, 5, 5, 42))

        finish.assert_called_once_with(context, True, False, 42)
        self.assertEqual([child.get_child() for child in flow.get_children()], [middle, destination, source])
        self.assertTrue(source.get_style_context().has_class("active-launcher"))
        self.assertEqual(group["buttons"], [second, pinned, third, first])
        self.assertEqual(json.loads(window.config_path.read_text()), window.config)
        window._switch_terminal.assert_not_called()
        source.emit("clicked")
        window._switch_terminal.assert_called_once_with(["one"], "One")

    def test_dragging_a_tool_leaves_the_order_intact_when_saving_fails(self):
        buttons = [
            {"label": "One", "command": ["one"], "target": "terminal"},
            {"label": "Two", "command": ["two"], "target": "terminal"},
        ]
        group = {"title": "Tools", "buttons": buttons[:]}
        window = AiBarWindow.__new__(AiBarWindow)
        window.launcher_buttons = {}
        window._save_current_config = Mock(return_value=False)
        widget = window._build_launcher_group(group)
        self.addCleanup(widget.destroy)
        flow = widget.get_children()[-1]
        source, destination = [child.get_child() for child in flow.get_children()]
        context = Gdk.DragContext()

        with (
            patch.object(Gtk, "drag_get_source_widget", return_value=source),
            patch.object(Gtk, "drag_finish") as finish,
            patch.object(GLib, "idle_add") as show_error,
        ):
            self.assertTrue(destination.emit("drag-drop", context, 5, 5, 42))

        finish.assert_called_once_with(context, False, False, 42)
        show_error.assert_called_once()
        self.assertEqual(group["buttons"], buttons)
        self.assertEqual([child.get_child() for child in flow.get_children()], [source, destination])

    @patch("ai_bar.app.GLib.timeout_add_seconds")
    @patch("ai_bar.app.XEmbedTrayHost")
    @patch("ai_bar.app.XAppStatusIconHost")
    def test_tray_and_status_rows_exclude_the_header_screenshot(
        self,
        _xapp_host,
        _xembed_host,
        _timeout_add,
    ):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {
            "panel": {"side": "left"},
            "session_buttons": [{"label": "Reload", "icon": "view-refresh-symbolic", "action": "reload"}],
            "tray": {
                "items": [
                    {"type": "volume"},
                    {
                        "type": "display",
                        "label": "Display",
                        "icon": "preferences-desktop-display-symbolic",
                    },
                    {
                        "type": "screenshot",
                        "label": "Screenshot",
                        "icon": "camera-photo-symbolic",
                        "command": ["/usr/bin/mate-screenshot", "--area"],
                    },
                ],
                "icon_size": 24,
                "xembed": True,
                "status_refresh_seconds": 5,
            },
        }
        window.status_labels = []
        window.battery_statuses = []
        window.volume_controls = []
        window.tray_host = None
        window.xapp_tray_host = None
        window._launch = Mock()
        status_area = window._build_tray_row()
        self.addCleanup(status_area.destroy)

        status_flow = status_area.get_children()[0]
        volume_control, display_button, system_status = status_flow.get_children()
        battery_button, = system_status.get_children()
        self.assertEqual(system_status.get_orientation(), Gtk.Orientation.HORIZONTAL)
        tray_row = status_area.get_children()[1]
        tray_flow, = tray_row.get_children()
        self.assertEqual(tray_row.get_direction(), Gtk.TextDirection.LTR)
        self.assertTrue(tray_row.query_child_packing(tray_flow).expand)
        self.assertIsInstance(volume_control, Gtk.Box)
        self.assertIsInstance(status_flow, NaturalWrapBox)
        self.assertTrue(volume_control.get_hexpand())
        self.assertEqual(display_button.get_tooltip_text(), "Display")
        self.assertIsInstance(tray_flow, Gtk.FlowBox)
        self.assertTrue(tray_row.get_style_context().has_class("tray-row"))
        self.assertNotIn(
            display_button,
            [child.get_child() for child in tray_flow.get_children()],
        )
        _xapp_host.assert_called_once_with(tray_flow, 24, "left", window._activate_tray_window)
        _xembed_host.assert_called_once_with(tray_flow, 24, window._activate_tray_window)
        self.assertEqual(window.window_flow.get_max_children_per_line(), 20)
        separator = status_area.get_children()[2]
        self.assertIsInstance(separator, Gtk.Separator)
        self.assertEqual(separator.get_orientation(), Gtk.Orientation.HORIZONTAL)
        self.assertTrue(
            separator.get_style_context().has_class("tray-window-separator")
        )
        self.assertIs(status_area.get_children()[3], window.window_flow)

    def test_quick_launcher_tools_keep_icons_and_actions(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = default_config()
        window._sync_filesystems = Mock()
        window._toggle_screen_recording = Mock()

        bar = window._build_quick_launcher_bar()
        self.addCleanup(bar.destroy)
        tools = bar.get_children()[-1]
        record_button, sync_button, kill_button = tools.get_children()
        self.assertEqual(record_button.get_tooltip_text(), "Registra lo schermo")
        record_button.clicked()
        window._toggle_screen_recording.assert_called_once_with(record_button)
        for button, tooltip in (
            (sync_button, "Scrivi su disco le modifiche pendenti"),
            (kill_button, "Seleziona una finestra da chiudere con xkill"),
        ):
            with self.subTest(tooltip=tooltip):
                self.assertIsNone(button.get_label())
                self.assertEqual(button.get_tooltip_text(), tooltip)
                self.assertEqual(button.get_accessible().get_name(), tooltip)
        self.assertEqual(sync_button.get_image().get_icon_name()[0], "drive-harddisk-symbolic")
        icon = kill_button.get_image().get_gicon()[0]
        self.assertIsInstance(icon, Gio.FileIcon)
        icon_info = Gtk.IconTheme.get_default().lookup_by_gicon(icon, 16, 0)
        self.assertFalse(icon_info.is_symbolic())
        loaded = icon_info.load_icon()
        self.assertEqual((loaded.get_width(), loaded.get_height()), (16, 16))
        pixels = loaded.get_pixels()
        self.assertIn(b"\xff\x6b\x6b\xff", [pixels[i:i + 4] for i in range(0, len(pixels), 4)])
        sync_button.clicked()
        window._sync_filesystems.assert_called_once_with(sync_button)
        with patch("ai_bar.app.Gio.Subprocess.new") as spawn:
            kill_button.clicked()
        spawn.assert_called_once_with(["xkill"], Gio.SubprocessFlags.NONE)

    def test_legacy_screenshot_button_starts_area_selection(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._launch = Mock()
        button = window._build_status_button(
            {
                "type": "screenshot",
                "label": "Screenshot",
                "command": [
                    "/usr/bin/mate-screenshot",
                    "/home/user/Immagini/screenshot_%Y-%m-%d_%H-%M-%S.png",
                ],
            }
        )

        button.emit("clicked")

        window._launch.assert_called_once_with(
            ["/usr/bin/mate-screenshot", "--area"]
        )
        button.destroy()

    def test_screenshot_button_preserves_a_custom_command(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._launch = Mock()
        button = window._build_status_button(
            {
                "type": "screenshot",
                "label": "Screenshot",
                "command": ["flameshot", "gui"],
            }
        )

        button.emit("clicked")

        window._launch.assert_called_once_with(["flameshot", "gui"])
        button.destroy()

    def test_spiral_rectangles_turn_around_the_remaining_space(self):
        area = SimpleNamespace(x=400, y=0, width=800, height=600)

        self.assertEqual(
            spiral_rectangles(area, area, 4),
            [
                (405, 5, 392, 590),
                (802, 5, 393, 292),
                (1001, 302, 194, 293),
                (802, 302, 194, 293),
            ],
        )

    def test_spiral_rectangles_start_top_to_bottom_in_portrait_area(self):
        area = SimpleNamespace(x=400, y=0, width=600, height=800)

        self.assertEqual(
            spiral_rectangles(area, area, 4),
            [
                (405, 5, 590, 392),
                (703, 402, 292, 393),
                (405, 601, 293, 194),
                (405, 402, 293, 194),
            ],
        )

    def test_dragging_first_spiral_divider_resizes_both_sides(self):
        area = SimpleNamespace(x=400, y=0, width=800, height=600)
        minimums = [(200, 80), (260, 100), (160, 120)]
        rectangles, dividers = spiral_layout(area, area, minimums, {0: 0.9})

        self.assertEqual(rectangles, [
            (405, 5, 525, 590),
            (935, 5, 260, 292),
            (935, 302, 260, 293),
        ])
        self.assertEqual(dividers[0].geometry, (930, 5, 5, 590))
        self.assertEqual(dividers[0].limits, (200, 525))

    def test_dragging_an_inner_spiral_divider_preserves_outer_split(self):
        area = SimpleNamespace(x=0, y=0, width=600, height=800)
        rectangles, dividers = spiral_layout(area, area, [(100, 100)] * 3, {1: 0.7})

        self.assertEqual(rectangles, [
            (5, 5, 590, 392),
            (185, 402, 410, 393),
            (5, 402, 175, 393),
        ])
        self.assertEqual(dividers[1].geometry, (180, 402, 5, 393))
        self.assertEqual(dividers[1].direction, 2)

    @unittest.skipIf(xlib_display is None, "python-xlib not available")
    def test_spiral_dividers_accept_input_along_the_full_gap_without_drawing(self):
        panel = Gtk.Window()
        panel.own_xid = 99
        panel.wnck_screen = Mock()
        panel.wnck_screen.get_active_window.return_value = None
        panel._place_spiral_window = Mock()
        panel.show()
        self.addCleanup(panel.destroy)
        area = SimpleNamespace(x=0, y=0, width=800, height=600)
        windows = [Mock() for _ in range(3)]
        with patch("ai_bar.app.spiral_minimum_sizes", return_value=[(80, 60)] * 3):
            tiling = SpiralTiling(panel, windows, area, area, 15)
        panel.spiral_tiling = tiling
        self.addCleanup(tiling.destroy)
        tiling.start()
        for handle, divider in zip(tiling.handles, tiling.dividers):
            with self.subTest(direction=divider.direction):
                info = handle.get_geometry()
                self.assertEqual((info.x, info.y, info.width, info.height), divider.geometry)
                self.assertEqual(handle.get_attributes().win_class, X.InputOnly)

    def test_spiral_tiling_moves_only_normal_windows_on_the_panel_monitor(self):
        class Window:
            def __init__(self, xid, geometry, *, minimized=False, state=0):
                self.xid = xid
                self.geometry = geometry
                self.minimized = minimized
                self.state = state
                self.connect = Mock(return_value=12)
                self.disconnect = Mock()
                self.unmaximize = Mock()
                self.set_geometry = Mock()

            def get_xid(self):
                return self.xid

            def get_window_type(self):
                return "normal"

            def is_skip_tasklist(self):
                return False

            def is_minimized(self):
                return self.minimized

            def is_pinned(self):
                return False

            def is_on_workspace(self, _workspace):
                return True

            def get_geometry(self):
                return self.geometry

            def get_state(self):
                return self.state

        left = Window(10, (500, 100, 400, 400))
        topmost = Window(20, (900, 100, 400, 400), state=3)
        minimized = Window(30, (600, 100, 400, 400), minimized=True)
        other_monitor = Window(40, (2100, 100, 400, 400))
        screen = Mock()
        screen.get_active_workspace.return_value = object()
        screen.get_active_window.return_value = None
        screen.get_windows_stacked.return_value = [left, topmost, minimized, other_monitor]
        window = AiBarWindow.__new__(AiBarWindow)
        window.wnck_screen = screen
        window.own_xid = 99
        window._monitor_geometry = lambda: SimpleNamespace(
            x=0, y=0, width=1920, height=1080
        )
        window._monitor_workarea = lambda: SimpleNamespace(
            x=400, y=0, width=1520, height=1080
        )
        wnck = SimpleNamespace(
            WindowType=SimpleNamespace(NORMAL="normal"),
            WindowGravity=SimpleNamespace(STATIC=10),
            WindowMoveResizeMask=SimpleNamespace(X=1, Y=2, WIDTH=4, HEIGHT=8),
            WindowState=SimpleNamespace(MAXIMIZED_HORIZONTALLY=1, MAXIMIZED_VERTICALLY=2),
        )

        with (
            patch("ai_bar.app.Wnck", wnck),
            patch("ai_bar.app.Gdk.Display.get_default", return_value=None),
            patch("ai_bar.app.GLib.timeout_add") as timeout_add,
        ):
            window._tile_windows_spiral()
            topmost.unmaximize.assert_called_once()
            topmost.set_geometry.assert_not_called()
            signal, on_state_changed = topmost.connect.call_args.args
            self.assertEqual(signal, "state-changed")
            on_state_changed(topmost, 1, 2)
            timeout_add.assert_not_called()
            on_state_changed(topmost, 2, 0)

        topmost.disconnect.assert_called_once_with(12)
        timeout_add.assert_called_once_with(
            50, topmost.set_geometry, 10, 15, 400, 5, 755, 1070, priority=GLib.PRIORITY_LOW,
        )
        left.set_geometry.assert_called_once_with(10, 15, 1160, 5, 755, 1070)
        minimized.set_geometry.assert_not_called()
        other_monitor.set_geometry.assert_not_called()

    def test_spiral_tiling_uses_the_focused_window_monitor(self):
        class Window:
            def __init__(self, xid, geometry):
                self.xid = xid
                self.geometry = geometry
                self.unmaximize = Mock()
                self.set_geometry = Mock()

            def get_xid(self):
                return self.xid

            def get_window_type(self):
                return "normal"

            def is_skip_tasklist(self):
                return False

            def is_minimized(self):
                return False

            def is_pinned(self):
                return False

            def is_on_workspace(self, _workspace):
                return True

            def get_geometry(self):
                return self.geometry

            def get_state(self):
                return 0

        left = Window(10, (500, 100, 400, 400))
        focused = Window(20, (2200, 100, 400, 400))
        right = Window(30, (2600, 100, 400, 400))
        screen = Mock()
        screen.get_active_workspace.return_value = object()
        screen.get_active_window.return_value = focused
        screen.get_windows_stacked.return_value = [left, focused, right]
        right_monitor = SimpleNamespace(
            get_geometry=lambda: SimpleNamespace(x=1920, y=0, width=1080, height=1080),
            get_workarea=lambda: SimpleNamespace(x=1925, y=5, width=1070, height=1070)
        )
        display = SimpleNamespace(get_monitor_at_point=Mock(return_value=right_monitor))
        window = AiBarWindow.__new__(AiBarWindow)
        window.wnck_screen = screen
        window.own_xid = 99
        window._monitor_geometry = lambda: SimpleNamespace(
            x=0, y=0, width=1920, height=1080
        )
        window._monitor_workarea = lambda: SimpleNamespace(
            x=0, y=0, width=1920, height=1080
        )
        wnck = SimpleNamespace(
            WindowType=SimpleNamespace(NORMAL="normal"),
            WindowGravity=SimpleNamespace(STATIC=10),
            WindowMoveResizeMask=SimpleNamespace(X=1, Y=2, WIDTH=4, HEIGHT=8),
            WindowState=SimpleNamespace(MAXIMIZED_HORIZONTALLY=1, MAXIMIZED_VERTICALLY=2),
        )

        with patch("ai_bar.app.Wnck", wnck), patch(
            "ai_bar.app.Gdk.Display.get_default", return_value=display
        ):
            window._tile_windows_spiral()

        display.get_monitor_at_point.assert_called_once_with(2400, 300)
        right.set_geometry.assert_called_once_with(10, 15, 1925, 5, 532, 1070)
        focused.set_geometry.assert_called_once_with(10, 15, 2462, 5, 533, 1070)
        left.set_geometry.assert_not_called()

    def test_configuration_assistant_command_uses_active_config(self):
        self.assertEqual(
            configuration_assistant_command(Path("/tmp/ai bar.json")),
            [
                os.sys.executable,
                "-m",
                "ai_bar.config_assistant",
                "--config",
                "/tmp/ai bar.json",
            ],
        )

    def test_opening_configuration_assistant_resets_previous_session(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config_path = Path("/tmp/config.json")
        command = configuration_assistant_command(window.config_path)
        key = terminal_session_key(command)
        previous_terminal = Mock()
        window.terminals = {key: previous_terminal}
        window.detached = {}
        window.terminal_notebook = Mock()
        window.terminal_notebook.page_num.return_value = 2
        window._switch_terminal = Mock()

        window._open_configuration_assistant()

        self.assertNotIn(key, window.terminals)
        window.terminal_notebook.remove_page.assert_called_once_with(2)
        previous_terminal.destroy.assert_called_once_with()
        window._switch_terminal.assert_called_once_with(command, "Configura")

    def test_opening_configuration_assistant_resets_a_detached_session(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config_path = Path("/tmp/config.json")
        command = configuration_assistant_command(window.config_path)
        key = terminal_session_key(command)
        previous_terminal = Mock()
        detached_window = Mock()
        detached_window.get_child.return_value = previous_terminal
        window.terminals = {key: previous_terminal}
        window.detached = {key: detached_window}
        window.terminal_notebook = Mock()
        window.terminal_notebook.page_num.return_value = -1
        window._switch_terminal = Mock()

        window._open_configuration_assistant()

        self.assertNotIn(key, window.detached)
        detached_window.remove.assert_called_once_with(previous_terminal)
        detached_window.destroy.assert_called_once_with()
        previous_terminal.destroy.assert_called_once_with()
        window._switch_terminal.assert_called_once_with(command, "Configura")

    def test_window_button_uses_the_application_icon(self):
        window = AiBarWindow.__new__(AiBarWindow)
        icon = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 16, 16)

        button = window._build_window_button([WindowInfo(1, "Firefox", False, icon)])

        image = button.get_child()
        self.assertIsInstance(image, Gtk.Image)
        self.assertEqual(image.get_storage_type(), Gtk.ImageType.PIXBUF)
        self.assertIsNotNone(image.get_pixbuf())
        self.assertEqual(image.get_pixbuf().get_width(), 20)
        self.assertEqual(image.get_pixbuf().get_height(), 20)
        self.assertEqual(button.get_tooltip_text(), "Firefox")
        button.destroy()

    def test_window_button_falls_back_to_the_generic_icon(self):
        window = AiBarWindow.__new__(AiBarWindow)

        button = window._build_window_button([WindowInfo(1, "Finestra", False, None)])

        image = button.get_child()
        self.assertIsInstance(image, Gtk.Image)
        self.assertEqual(image.get_icon_name()[0], "window-symbolic")
        self.assertEqual(image.get_pixel_size(), 20)
        button.destroy()

    def test_pinned_launchers_and_windows_share_one_grouped_dock(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {
            "launcher_groups": [
                {
                    "buttons": [
                        {
                            "label": "Firefox",
                            "icon": "firefox",
                            "command": ["firefox"],
                        },
                        {
                            "label": "Terminale",
                            "icon": "utilities-terminal-symbolic",
                            "command": ["gnome-terminal"],
                        },
                        {
                            "label": "Codex",
                            "command": ["codex"],
                            "target": "terminal",
                        },
                    ]
                }
            ]
        }
        window.window_flow = Gtk.FlowBox()
        window.window_children = []
        window._present_matching_window = Mock()
        window._launch = Mock()

        window._rebuild_window_buttons(
            [
                WindowInfo(10, "Firefox - prima", False, None, "firefox"),
                WindowInfo(11, "Firefox - seconda", True, None, "firefox"),
                WindowInfo(20, "Telegram", False, None, "telegramdesktop"),
                WindowInfo(21, "Telegram chat", False, None, "telegramdesktop"),
            ]
        )

        children = window.window_flow.get_children()
        buttons = [child.get_child() for child in children]
        self.assertEqual(
            [button.get_tooltip_text() for button in buttons],
            ["Firefox", "Terminale", "Telegram chat"],
        )
        self.assertTrue(buttons[0].get_style_context().has_class("open-window"))
        self.assertFalse(buttons[1].get_style_context().has_class("open-window"))
        self.assertTrue(buttons[0].get_style_context().has_class("active-window"))
        self.assertTrue(buttons[0].get_style_context().has_class("pinned-window"))
        self.assertTrue(buttons[1].get_style_context().has_class("pinned-window"))
        self.assertFalse(buttons[2].get_style_context().has_class("pinned-window"))
        self.assertTrue(children[0].get_style_context().has_class("pinned-window"))
        self.assertTrue(children[1].get_style_context().has_class("pinned-window"))
        self.assertFalse(children[2].get_style_context().has_class("pinned-window"))
        self.assertTrue(children[0].get_style_context().has_class("open-window"))
        self.assertFalse(children[1].get_style_context().has_class("open-window"))
        self.assertFalse(children[2].get_style_context().has_class("open-window"))
        self.assertFalse(children[0].get_style_context().has_class("grouped-window"))
        self.assertFalse(children[1].get_style_context().has_class("grouped-window"))
        self.assertTrue(children[2].get_style_context().has_class("grouped-window"))

        buttons[0].emit("clicked")
        buttons[0].emit("clicked")
        buttons[1].emit("clicked")
        buttons[2].emit("clicked")
        buttons[2].emit("clicked")

        matching_xids = []
        for activation in window._present_matching_window.call_args_list:
            matches, _timestamp = activation.args
            matching_xids.append([
                xid for xid in (10, 11, 20, 21) if matches(Mock(get_xid=lambda: xid))
            ])
        self.assertEqual(matching_xids, [[10, 11], [10, 11], [20, 21], [20, 21]])
        window._launch.assert_called_once_with(["gnome-terminal"], maximized=False)
        window.window_flow.destroy()

    @unittest.skipIf(Wnck is None, "libwnck not available")
    def test_tray_maximizes_and_cycles_in_a_stable_order_after_restacking(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.own_xid = 99
        screen = window.wnck_screen = Mock()
        first, second, third, unrelated = [
            Mock(get_xid=Mock(return_value=xid), get_pid=Mock(return_value=pid),
                 get_window_type=Mock(return_value=Wnck.WindowType.NORMAL))
            for xid, pid in [(10, 123), (20, 123), (30, 123), (40, 456)]
        ]
        for active, stack, target in (
            (unrelated, [second, third, first, unrelated], first),
            (first, [second, third, unrelated, first], second),
            (second, [third, unrelated, first, second], third),
            (third, [unrelated, first, second, third], first),
        ):
            screen.get_active_window.return_value = active
            screen.get_windows_stacked.return_value = stack
            target.reset_mock()
            self.assertTrue(window._activate_tray_window(123, 42))
            self.assertIn(call.maximize(), target.mock_calls)
            target.activate.assert_called_once_with(42)
            target.minimize.assert_not_called()
        unrelated.activate.assert_not_called()
        self.assertFalse(window._activate_tray_window(999, 42))

    def test_pinned_open_window_is_underlined_without_focus(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {
            "launcher_groups": [
                {
                    "buttons": [
                        {
                            "label": "Firefox",
                            "command": ["firefox"],
                        }
                    ]
                }
            ]
        }
        window.window_flow = Gtk.FlowBox()
        window.window_children = []

        window._rebuild_window_buttons(
            [WindowInfo(10, "Firefox", False, None, "firefox")]
        )

        child = window.window_flow.get_children()[0]
        self.assertTrue(child.get_style_context().has_class("open-window"))
        self.assertFalse(child.get_style_context().has_class("active-window"))
        window.window_flow.destroy()

    def test_unpinned_active_single_window_is_not_underlined(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {"launcher_groups": []}
        window.window_flow = Gtk.FlowBox()
        window.window_children = []

        window._rebuild_window_buttons(
            [WindowInfo(10, "Editor", True, None, "editor")]
        )

        child = window.window_flow.get_children()[0]
        button = child.get_child()
        self.assertTrue(button.get_style_context().has_class("active-window"))
        self.assertFalse(child.get_style_context().has_class("active-window"))
        self.assertFalse(child.get_style_context().has_class("grouped-window"))
        window.window_flow.destroy()

    @patch(
        "ai_bar.app.pinned_window_command",
        return_value=["gtk-launch", "telegram.desktop"],
    )
    def test_window_can_be_pinned_from_its_context_menu(self, launch_command):
        with tempfile.TemporaryDirectory() as directory:
            window = AiBarWindow.__new__(AiBarWindow)
            window.config_path = Path(directory) / "config.json"
            window.config = {"launcher_groups": []}
            window.window_list_signature = ((20, "Chat", "telegramdesktop", False),)
            window._update_window_list = Mock()
            info = WindowInfo(
                20,
                "Chat",
                False,
                None,
                "telegramdesktop",
                pid=123,
                app_name="Telegram",
            )

            menu = window._build_window_context_menu(info=info)
            item = menu.get_children()[0]
            self.assertEqual(item.get_label(), "Mantieni nella barra")
            item.emit("activate")

            saved = json.loads(window.config_path.read_text(encoding="utf-8"))

        self.assertEqual(
            saved["launcher_groups"][0]["buttons"],
            [
                {
                    "label": "Telegram",
                    "icon": "telegram",
                    "command": ["gtk-launch", "telegram.desktop"],
                    "app_id": "telegramdesktop",
                }
            ],
        )
        self.assertEqual(
            launcher_application_id(saved["launcher_groups"][0]["buttons"][0]),
            "telegramdesktop",
        )
        launch_command.assert_called_once_with("telegramdesktop", 123)
        self.assertEqual(window.window_list_signature, ())
        window._update_window_list.assert_called_once_with()
        menu.destroy()

    def test_pinned_launcher_can_be_removed_from_its_context_menu(self):
        with tempfile.TemporaryDirectory() as directory:
            button_config = {
                "label": "Telegram",
                "command": ["telegram-desktop"],
                "app_id": "telegramdesktop",
            }
            window = AiBarWindow.__new__(AiBarWindow)
            window.config_path = Path(directory) / "config.json"
            window.config = {
                "launcher_groups": [{"buttons": [button_config]}],
            }
            window.window_list_signature = ((20, "Chat", "telegramdesktop", False),)
            window._update_window_list = Mock()

            menu = window._build_window_context_menu(button_config=button_config)
            item = menu.get_children()[1]
            self.assertEqual(item.get_label(), "Rimuovi dalla barra")
            item.emit("activate")

            saved = json.loads(window.config_path.read_text(encoding="utf-8"))

        self.assertEqual(saved["launcher_groups"][0]["buttons"], [])
        self.assertEqual(window.window_list_signature, ())
        window._update_window_list.assert_called_once_with()
        menu.destroy()

    def test_pinned_launcher_context_menu_can_open_a_new_instance(self):
        button_config = {
            "label": "Firefox",
            "command": ["firefox"],
            "maximized": True,
        }
        window = AiBarWindow.__new__(AiBarWindow)
        window._launch = Mock()

        menu = window._build_window_context_menu(button_config=button_config)
        item = menu.get_children()[0]
        self.assertEqual(item.get_label(), "Apri nuova istanza")
        item.emit("activate")

        window._launch.assert_called_once_with(["firefox"], maximized=True)
        menu.destroy()

    def test_pinned_window_command_prefers_a_matching_desktop_launcher(self):
        firefox = Mock()
        firefox.get_id.return_value = "firefox.desktop"
        firefox.get_executable.return_value = "firefox"

        with (
            patch("ai_bar.app.os.readlink", return_value="/usr/lib/firefox/firefox"),
            patch("ai_bar.app.Gio.AppInfo.get_all", return_value=[firefox]),
        ):
            command = pinned_window_command("firefox", 123)

        self.assertEqual(command, ["gtk-launch", "firefox.desktop"])

    def test_terminal_launcher_matches_its_server_window(self):
        self.assertTrue(
            application_ids_match("gnome-terminal", "gnome-terminal-server")
        )
        self.assertTrue(application_ids_match("nautilus", "org-gnome-nautilus"))
        self.assertFalse(application_ids_match("code", "codex"))

    def test_maximized_launcher_requests_a_maximized_window(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._launch = Mock()
        button = window._build_launcher_button(
            {
                "label": "Firefox",
                "command": ["firefox"],
                "maximized": True,
            }
        )

        button.emit("clicked")

        window._launch.assert_called_once_with(["firefox"], maximized=True)
        button.destroy()

    def test_window_launcher_uses_embedded_window_switch(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._switch_embedded_window = Mock()
        window.launcher_buttons = {}
        button = window._build_launcher_button(
            {"label": "Caja", "command": ["caja"], "target": "window"}
        )

        button.emit("clicked")

        window._switch_embedded_window.assert_called_once_with(["caja"], "Caja")
        button.destroy()

    def test_command_launcher_runs_on_every_click_without_a_page(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._launch = Mock()
        window.launcher_buttons = {}
        button = window._build_launcher_button(
            {"label": "Voice", "command": ["voice-launcher"], "target": "command"}
        )

        button.emit("clicked")
        button.emit("clicked")

        self.assertEqual(window._launch.call_count, 2)
        window._launch.assert_called_with(["voice-launcher"], maximized=False)
        self.assertEqual(window.launcher_buttons, {})
        button.destroy()

    def test_url_launcher_uses_webview_switch(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._switch_webview = Mock()
        window._apply_favicon = Mock()
        window.launcher_buttons = {}
        button = window._build_launcher_button(
            {"label": "Chat", "url": "https://example.com", "target": "url"}
        )

        button.emit("clicked")

        window._switch_webview.assert_called_once_with("https://example.com", "Chat")
        button.destroy()

    def test_url_launcher_prefers_the_configured_icon(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._switch_webview = Mock()
        window._apply_favicon = Mock()
        window.launcher_buttons = {}
        button = window._build_launcher_button(
            {
                "label": "Meteo",
                "icon": "weather-few-clouds-symbolic",
                "url": "https://example.com",
                "target": "url",
            }
        )

        image = button.get_child().get_children()[0]
        self.assertEqual(image.get_icon_name()[0], "weather-few-clouds-symbolic")
        window._apply_favicon.assert_not_called()
        button.destroy()

    def test_url_launcher_without_an_icon_uses_the_favicon(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._switch_webview = Mock()
        window._apply_favicon = Mock()
        window.launcher_buttons = {}
        button = window._build_launcher_button(
            {"label": "Chat", "url": "https://example.com", "target": "url"}
        )

        image = button.get_child().get_children()[0]
        self.assertIsInstance(image, Gtk.Image)
        window._apply_favicon.assert_called_once_with(image, "https://example.com")
        button.destroy()

    def test_gui_menu_launcher_uses_configured_command(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._switch_embedded_window = Mock()
        window.launcher_buttons = {}
        button = window._build_launcher_button(
            {
                "label": "App",
                "icon": "view-app-grid-symbolic",
                "command": ["menugui"],
                "target": "window",
            }
        )

        button.emit("clicked")

        window._switch_embedded_window.assert_called_once_with(["menugui"], "App")
        button.destroy()

    def test_window_launcher_restarts_after_its_stop_command_finishes(self):
        window = AiBarWindow.__new__(AiBarWindow)
        launch = ["chatgpt", "https://example.test/"]
        stop = ["stop-chatgpt"]
        key = "window:" + command_to_shell_line(launch)
        window.launcher_buttons = {}
        window.embedded = {key: Mock()}
        window.detached = {key: Mock()}
        window._switch_embedded_window = Mock()
        socket = window.embedded[key]
        detached = window.detached[key]
        button = window._build_launcher_button({
            "label": "Betty", "command": launch, "target": "window",
            "app_id": "Chatgpt", "stop_command": stop,
        })
        self.addCleanup(button.destroy)

        with patch("ai_bar.app.Gio.Subprocess.new") as start:
            button.emit("clicked")
            button.emit("clicked")
            start.assert_called_once_with(stop, Gio.SubprocessFlags.NONE)
            self.assertFalse(button.get_sensitive())
            window._switch_embedded_window.assert_not_called()
            socket.destroy.assert_not_called()
            process = start.return_value
            process.wait_check_async.call_args.args[1](process, Mock())

        self.assertTrue(button.get_sensitive())
        socket.destroy.assert_called_once_with()
        detached.destroy.assert_called_once_with()
        self.assertNotIn(key, window.detached)
        window._switch_embedded_window.assert_called_once_with(
            launch, "Betty", app_id="Chatgpt", reuse_existing=False,
        )

    def test_window_launcher_keeps_its_page_if_the_stop_command_fails(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.launcher_buttons = {}
        window.embedded = {"window:chatgpt": Mock()}
        window._switch_embedded_window = Mock()
        window._show_error = Mock()
        button = window._build_launcher_button({
            "label": "Betty", "command": ["chatgpt"], "target": "window",
            "stop_command": ["stop-chatgpt"],
        })
        self.addCleanup(button.destroy)

        with patch("ai_bar.app.Gio.Subprocess.new") as start:
            button.emit("clicked")
            process = start.return_value
            process.wait_check_finish.side_effect = GLib.Error("Stop failed")
            process.wait_check_async.call_args.args[1](process, Mock())

        self.assertTrue(button.get_sensitive())
        window.embedded["window:chatgpt"].destroy.assert_not_called()
        window._switch_embedded_window.assert_not_called()
        window._show_error.assert_called_once()

    def test_bottom_session_row_excludes_reload_and_preserves_shutdown_order(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {"session_buttons": [
            {"label": "Reload", "action": "reload"},
            {"label": "Freeze", "command": ["systemctl", "hibernate"]},
            {"label": "Shutdown", "command": ["systemctl", "poweroff"]},
        ]}
        row = window._build_session_buttons()
        self.assertEqual([b.get_tooltip_text() for b in row.get_children()], ["Freeze", "Shutdown"])
        row.destroy()

    def test_legacy_reboot_button_requests_authorization(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._launch_session_action = Mock()
        button = window._build_session_button(
            {
                "label": "Reboot",
                "command": ["systemctl", "reboot"],
            }
        )

        button.emit("clicked")

        window._launch_session_action.assert_called_once_with("reboot")
        button.destroy()

    def test_legacy_powerdown_button_requests_authorization(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._launch_session_action = Mock()
        button = window._build_session_button(
            {
                "label": "Powerdown",
                "command": ["systemctl", "poweroff"],
            }
        )

        button.emit("clicked")

        window._launch_session_action.assert_called_once_with("poweroff")
        button.destroy()

    def test_session_action_reports_supervisor_failure(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._show_error = Mock()

        with tempfile.TemporaryDirectory() as temporary_directory:
            result_path = Path(temporary_directory) / "ai-bar-session-result-1234"

            def write_failure(_pid, _signal):
                result_path.write_text("1\nAccess denied\n", encoding="utf-8")

            with (
                patch.dict(
                    os.environ,
                    {
                        "AI_BAR_SESSION_SUPERVISOR_PID": "1234",
                        "AI_BAR_SESSION_RESULT": str(result_path),
                        "AI_BAR_SESSION_RESULT_DIR": temporary_directory,
                        "XDG_RUNTIME_DIR": temporary_directory,
                    },
                ),
                patch("ai_bar.app.os.getppid", return_value=1234),
                patch("ai_bar.app.os.kill", side_effect=write_failure) as kill,
                patch("ai_bar.app.GLib.idle_add", side_effect=lambda fn, *args: fn(*args)),
            ):
                window._run_session_action("reboot")

        kill.assert_called_once_with(1234, signal.SIGUSR1)
        window._show_error.assert_called_once_with(
            "Comando non riuscito (1): systemctl reboot\nAccess denied"
        )

    def test_power_actions_without_supervisor_do_not_prompt_or_override_inhibitors(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._run_session_command = Mock()

        with patch.dict(os.environ, {}, clear=True):
            for action in ("reboot", "poweroff"):
                with self.subTest(action=action):
                    window._run_session_action(action)
                    window._run_session_command.assert_called_with(
                        ["/usr/bin/systemctl", "--no-ask-password", "--check-inhibitors=yes", action]
                    )

    def test_failed_session_command_shows_its_error(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window._show_error = Mock()
        completed = SimpleNamespace(returncode=1, stdout="", stderr="Not authorized\n")

        with (
            patch("ai_bar.app.subprocess.run", return_value=completed),
            patch("ai_bar.app.GLib.idle_add", side_effect=lambda fn, *args: fn(*args)),
        ):
            window._run_session_command(["pkexec", "/usr/bin/systemctl", "reboot"])

        window._show_error.assert_called_once_with(
            "Comando non riuscito (1): pkexec /usr/bin/systemctl reboot\nNot authorized"
        )

    def test_webview_ctrl_plus_zooms_in(self):
        window = AiBarWindow.__new__(AiBarWindow)
        webview = Mock()
        webview.get_zoom_level.return_value = 1.0
        event = Mock(state=Gdk.ModifierType.CONTROL_MASK, keyval=Gdk.KEY_plus)

        self.assertTrue(window._on_webview_key_press(webview, event))
        webview.set_zoom_level.assert_called_once_with(1.1)

    def test_webview_ctrl_minus_zooms_out(self):
        window = AiBarWindow.__new__(AiBarWindow)
        webview = Mock()
        webview.get_zoom_level.return_value = 1.0
        event = Mock(state=Gdk.ModifierType.CONTROL_MASK, keyval=Gdk.KEY_minus)

        self.assertTrue(window._on_webview_key_press(webview, event))
        webview.set_zoom_level.assert_called_once_with(0.9)

    def test_launcher_group_uses_an_adaptive_flowbox(self):
        window = AiBarWindow.__new__(AiBarWindow)

        group = window._build_launcher_group(
            {
                "title": "",
                "buttons": [
                    {"label": "One", "command": ["one"], "target": "command"},
                    {"label": "Two", "command": ["two"], "target": "command"},
                    {"label": "Three", "command": ["three"], "target": "command"},
                ],
            }
        )

        flow = group.get_children()[0]
        self.assertIsInstance(flow, Gtk.FlowBox)
        self.assertTrue(flow.get_homogeneous())
        self.assertEqual(flow.get_min_children_per_line(), 1)
        self.assertEqual(flow.get_max_children_per_line(), 3)
        self.assertEqual(len(flow.get_children()), 3)
        for child in flow.get_children():
            button = child.get_child()
            self.assertTrue(button.get_hexpand())
            self.assertTrue(button.get_style_context().has_class("icon-only-launcher"))
            self.assertFalse(
                any(isinstance(widget, Gtk.Label) for widget in button.get_child().get_children())
            )

        group.destroy()

    def test_tools_header_shows_and_refreshes_resource_usage(self):
        window = AiBarWindow.__new__(AiBarWindow)
        with (
            patch("ai_bar.app.Path.open", mock_open(
                read_data="cpu 30 0 10 60 0 0 0 0 5 0\n"
            )) as stat,
            patch("ai_bar.app.Path.read_text",
                  return_value="MemTotal: 20971520 kB\nMemAvailable: 12582912 kB\n") as meminfo,
            patch("ai_bar.app.shutil.disk_usage",
                  return_value=(440 << 30, 300 << 30, 100 << 30)) as disk_usage,
            patch("ai_bar.app.os.cpu_count", return_value=8),
            patch("ai_bar.app.GLib.timeout_add_seconds", return_value=42) as timeout,
            patch("ai_bar.app.GLib.source_remove") as remove,
        ):
            group = window._build_launcher_group({"title": "Tools"})
            try:
                header = group.get_children()[0]
                title, cpu, ram, disk = header.get_children()
                self.assertEqual([label.get_text() for label in (title, cpu, ram, disk)],
                                 ["Tools", "CPU —", "RAM 40% · 8.0\xa0GiB",
                                  "DISC 75% · 300.0\xa0GiB"])
                self.assertTrue(ram.get_style_context().has_class("resource-low"))
                self.assertTrue(disk.get_style_context().has_class("resource-medium"))
                interval, refresh = timeout.call_args.args
                self.assertEqual(interval, 2)
                stat.return_value.readline.return_value = "cpu 45 0 15 135 5 0 0 0 10 0\n"
                meminfo.return_value = "MemTotal: 20971520 kB\nMemAvailable: 7340032 kB\n"
                disk_usage.return_value = (440 << 30, 360 << 30, 40 << 30)
                self.assertTrue(refresh())
                self.assertEqual([label.get_text() for label in (cpu, ram, disk)],
                                 ["CPU 20% · 1.6 core", "RAM 65% · 13.0\xa0GiB",
                                  "DISC 90% · 360.0\xa0GiB"])
                self.assertTrue(cpu.get_style_context().has_class("resource-low"))
                self.assertTrue(ram.get_style_context().has_class("resource-medium"))
                self.assertFalse(ram.get_style_context().has_class("resource-low"))
                self.assertTrue(disk.get_style_context().has_class("resource-high"))
                self.assertFalse(disk.get_style_context().has_class("resource-medium"))
                disk_usage.assert_called_with("/")
            finally:
                group.destroy()
            remove.assert_called_once_with(42)

    def test_titled_launcher_group_keeps_button_labels(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.launcher_buttons = {}

        group = window._build_launcher_group(
            {
                "title": "Tools",
                "buttons": [
                    {
                        "label": "Codex",
                        "icon": "utilities-terminal-symbolic",
                        "command": ["codex"],
                        "target": "terminal",
                    },
                ],
            }
        )

        flow = group.get_children()[1]
        button = flow.get_children()[0].get_child()
        self.assertFalse(button.get_style_context().has_class("icon-only-launcher"))
        self.assertTrue(
            any(isinstance(widget, Gtk.Label) for widget in button.get_child().get_children())
        )

        group.destroy()

    def test_external_launchers_are_not_repeated_below_the_window_dock(self):
        window = AiBarWindow.__new__(AiBarWindow)
        tool = {
            "label": "Codex",
            "command": ["codex"],
            "target": "terminal",
        }
        window.config = {
            "panel": {"side": "left", "resizable": False},
            "launcher_groups": [
                {
                    "title": "Apps",
                    "buttons": [
                        {"label": "Firefox", "command": ["firefox"]},
                        tool,
                    ],
                }
            ],
            "terminal": {},
        }
        window.terminals = {}
        window.embedded = {}
        window.launcher_buttons = {}
        window.detached = {}
        window.detach_button = None
        window.reload_button = None
        window._build_clock = lambda: Gtk.Label()
        window._build_tray_row = lambda: Gtk.Label()
        window._build_terminal = lambda _command: Gtk.Label()
        window._build_detach_bar = lambda: Gtk.Label()
        window._build_session_buttons = lambda: Gtk.Label()

        root = window._build_content()

        content = root.get_children()[0].get_child().get_child()
        flow = content.get_children()[3].get_children()[-1]
        self.assertEqual(
            [child.get_child().get_tooltip_text() for child in flow.get_children()],
            ["Codex"],
        )
        root.destroy()

    def test_webkit_cookie_storage_path_uses_xdg_data_home(self):
        with patch.dict(os.environ, {"XDG_DATA_HOME": "/tmp/xdg-data"}):
            self.assertEqual(
                webkit_cookie_storage_path(),
                Path("/tmp/xdg-data/ai-bar/webkit/cookies.sqlite"),
            )

    @patch("ai_bar.app.WebKit2")
    def test_webview_persistence_uses_a_persistent_site_data_manager(self, webkit2):
        with patch.dict(os.environ, {
            "XDG_DATA_HOME": "/tmp/xdg-data",
            "XDG_CACHE_HOME": "/tmp/xdg-cache",
        }):
            expected_path = Path("/tmp/xdg-data/ai-bar/webkit/cookies.sqlite")

            context = Mock()
            data_manager = Mock()
            cookie_manager = Mock()
            webkit2.WebsiteDataManager.return_value = data_manager
            webkit2.WebContext.new_with_website_data_manager.return_value = context
            data_manager.get_cookie_manager.return_value = cookie_manager

            window = AiBarWindow.__new__(AiBarWindow)
            window.web_context = None
            window._configure_webkit_persistence()

            webkit2.WebsiteDataManager.assert_called_once_with(
                base_data_directory="/tmp/xdg-data/ai-bar",
                base_cache_directory="/tmp/xdg-cache/ai-bar",
            )
            webkit2.WebContext.new_with_website_data_manager.assert_called_once_with(
                data_manager
            )
            cookie_manager.set_persistent_storage.assert_called_once_with(
                str(expected_path),
                webkit2.CookiePersistentStorage.SQLITE,
            )
            self.assertIs(window.web_context, context)

    def test_webkit_cache_directory_uses_xdg_cache_home(self):
        with patch.dict(os.environ, {"XDG_CACHE_HOME": "/tmp/xdg-cache"}):
            self.assertEqual(
                webkit_cache_directory(),
                Path("/tmp/xdg-cache/ai-bar"),
            )

    @patch("ai_bar.app.WebKit2")
    def test_url_launcher_reuses_the_shared_webkit_context(self, webkit2):
        webview = Mock()
        webkit2.WebView.return_value = webview
        context = Mock()

        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {}
        window.web_context = context
        window.embedded = {}
        window.detached = {}
        window.favicon_targets = {}
        window.terminal_notebook = Mock()
        window.present = Mock()
        window._switch_webview("https://example.com", "Chat")

        # La vista si costruisce per proprieta' e non con new_with_context,
        # perche' il gestore dei contenuti si puo' passare solo alla nascita.
        # Cio' che conta resta il contesto condiviso: e' quello che tiene i
        # cookie, e senza di lui ogni scheda ripartirebbe dal login.
        webkit2.WebView.assert_called_once()
        self.assertIs(webkit2.WebView.call_args.kwargs["web_context"], context)
        webview.load_uri.assert_called_once_with("https://example.com")
        window.terminal_notebook.append_page.assert_called_once()

    @patch("ai_bar.app.WebKit2")
    def test_url_launcher_renders_without_accelerated_compositing(self, webkit2):
        # Su driver dove l'allocazione del buffer GBM fallisce WebKit non
        # ripiega da solo: la scheda resta vuota invece di rendere in software.
        webview = Mock()
        settings = Mock()
        webview.get_settings.return_value = settings
        webkit2.WebView.return_value = webview

        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {}
        window.web_context = Mock()
        window.embedded = {}
        window.detached = {}
        window.terminal_notebook = Mock()
        window.present = Mock()
        window._switch_webview("https://example.com", "Chat")

        settings.set_hardware_acceleration_policy.assert_called_once_with(
            webkit2.HardwareAccelerationPolicy.NEVER
        )
        webview.set_settings.assert_called_once_with(settings)

    @patch("ai_bar.app.WebKit2")
    def test_the_acceleration_policy_can_be_configured(self, webkit2):
        # Chi ha una scheda che funziona rimette il comportamento originale di
        # WebKit senza toccare il codice.
        for wanted, expected in (
            ("never", "NEVER"),
            ("on-demand", "ON_DEMAND"),
            ("always", "ALWAYS"),
        ):
            with self.subTest(wanted=wanted):
                webview = Mock()
                settings = Mock()
                webview.get_settings.return_value = settings
                webkit2.WebView.return_value = webview

                window = AiBarWindow.__new__(AiBarWindow)
                window.config = {"webview": {"hardware_acceleration": wanted}}
                window.web_context = Mock()
                window.embedded = {}
                window.detached = {}
                window.terminal_notebook = Mock()
                window.present = Mock()
                window._switch_webview("https://example.com", "Chat")

                settings.set_hardware_acceleration_policy.assert_called_once_with(
                    getattr(webkit2.HardwareAccelerationPolicy, expected)
                )

    @patch("ai_bar.app.WebKit2")
    def test_an_unset_acceleration_policy_stays_off(self, webkit2):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {}

        self.assertIs(window._webview_acceleration_policy(),
                      webkit2.HardwareAccelerationPolicy.NEVER)

    def test_tool_notebook_does_not_propagate_page_width(self):
        notebook = ToolNotebook()
        page = Gtk.DrawingArea()
        page.set_size_request(1200, 100)
        notebook.append_page(page, None)
        notebook.show_all()
        self.assertEqual(notebook.get_preferred_width().minimum_width, 0)
        notebook.destroy()

    def test_tool_notebook_does_not_propagate_page_height(self):
        notebook = ToolNotebook()
        page = Gtk.DrawingArea()
        page.set_size_request(300, 2000)
        notebook.append_page(page, None)
        notebook.show_all()
        self.assertEqual(notebook.get_preferred_height().minimum_height, 0)
        self.assertEqual(notebook.get_preferred_height_for_width(300).minimum_height, 0)
        notebook.destroy()

    def test_embedded_client_does_not_overlap_bottom_controls(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.embedded = {}
        host = Gtk.Window()
        self.addCleanup(host.destroy)
        host.set_default_size(400, 500)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.set_border_width(10)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.add(content)
        host.add(scroller)
        notebook = ToolNotebook()
        notebook.set_show_tabs(False)
        notebook.append_page(Gtk.Label(label="Terminal"), None)
        socket = window._build_embedded_socket("window:test")
        notebook.append_page(socket, None)
        content.pack_start(notebook, True, True, 0)
        footer = Gtk.Button(label="Session controls")
        content.pack_start(footer, False, False, 0)
        host.show_all()
        notebook.set_current_page(1)
        plug = Gtk.Plug.new(socket.get_id())
        self.addCleanup(plug.destroy)
        client = Gtk.DrawingArea()
        client.set_size_request(300, 2000)
        plug.add(client)
        plug.show_all()

        for height in (500, 400):
            with self.subTest(height=height):
                host.resize(400, height)
                loop = GLib.MainLoop()
                GLib.timeout_add(100, lambda: (loop.quit(), False)[1])
                loop.run()
                self.assertTrue(plug.get_embedded())
                bounds = socket.get_allocation()
                self.assertLessEqual(bounds.y + bounds.height, footer.get_allocation().y)
                self.assertLessEqual(
                    footer.get_allocation().y + footer.get_allocated_height(),
                    host.get_allocated_height(),
                )
                self.assertEqual(scroller.get_vadjustment().get_upper(),
                                 scroller.get_vadjustment().get_page_size())

    def test_a_click_on_the_content_asks_for_keyboard_focus(self):
        # Il pannello e' un DOCK: senza richiesta esplicita i campi di testo
        # restano non editabili finche' non si cambia scheda.
        window = AiBarWindow.__new__(AiBarWindow)
        window.is_active = Mock(return_value=False)
        window.present = Mock()
        window.get_window = Mock(return_value=Mock())
        widget = Mock()

        handled = window._on_content_click(widget, Mock())

        window.get_window().focus.assert_called_once()
        widget.grab_focus.assert_called_once()
        # False: il clic deve comunque arrivare al contenuto.
        self.assertFalse(handled)

    @patch("ai_bar.app.focus_x11_window")
    def test_a_click_restores_keyboard_focus_even_if_panel_reports_active(self, focus):
        window = AiBarWindow.__new__(AiBarWindow)
        window.is_active = Mock(return_value=True)
        window.get_window = Mock(return_value=Mock())
        window.get_window().get_xid.return_value = 123
        widget = Mock()
        event = Mock(time=456)

        self.assertFalse(window._on_content_click(widget, event))

        window.get_window().focus.assert_called_once_with(456)
        focus.assert_called_once_with(123)
        widget.grab_focus.assert_called_once_with()

    def test_maximize_launched_window_ignores_windows_present_before_launch(self):
        class Window:
            def __init__(self, xid):
                self.xid = xid
                self.maximized = False

            def get_xid(self):
                return self.xid

            def maximize(self):
                self.maximized = True

        old_window = Window(10)
        new_window = Window(20)

        self.assertTrue(maximize_launched_window([old_window, new_window], {10}, None, None, 99))
        self.assertFalse(old_window.maximized)
        self.assertTrue(new_window.maximized)

    def test_maximize_launched_window_accepts_a_newly_activated_existing_window(self):
        class Window:
            def __init__(self, xid):
                self.xid = xid
                self.maximized = False

            def get_xid(self):
                return self.xid

            def maximize(self):
                self.maximized = True

        browser_window = Window(10)

        self.assertTrue(maximize_launched_window([browser_window], {10}, browser_window, 99, 99))
        self.assertTrue(browser_window.maximized)

    @patch("ai_bar.app.XEmbedTrayHost")
    @patch("ai_bar.app.XAppStatusIconHost")
    def test_status_and_tray_flows_are_left_aligned(self, xapp_host, xembed_host):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {
            "panel": {"side": "left"},
            "tray": {"items": [], "icon_size": 24, "xembed": True},
        }
        window.status_labels = []
        window.battery_statuses = []
        window.volume_controls = []
        window.tray_host = None
        window.xapp_tray_host = None

        status_area = window._build_tray_row()
        status_flow, tray_row, _separator, _window_flow = status_area.get_children()
        tray_flow = tray_row.get_children()[0]

        self.assertEqual(status_flow.get_direction(), Gtk.TextDirection.LTR)
        self.assertEqual(tray_flow.get_direction(), Gtk.TextDirection.LTR)
        xapp_host.assert_called_once_with(tray_flow, 24, "left", window._activate_tray_window)
        xembed_host.assert_called_once_with(tray_flow, 24, window._activate_tray_window)

        status_area.destroy()

    def test_status_button_icon_only_omits_the_label(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.status_labels = []

        button = window._build_status_button(
            {
                "type": "display",
                "label": "Display",
                "icon": "preferences-desktop-display-symbolic",
                "command": ["mate-display-properties"],
                "icon_only": True,
            }
        )

        children = button.get_child().get_children()
        self.assertEqual(len(children), 1)
        self.assertIsInstance(children[0], Gtk.Image)
        button.destroy()

    def test_status_button_without_icon_only_shows_icon_and_label(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.status_labels = []

        button = window._build_status_button(
            {
                "type": "display",
                "label": "Display",
                "icon": "preferences-desktop-display-symbolic",
                "command": ["mate-display-properties"],
            }
        )

        children = button.get_child().get_children()
        self.assertEqual(len(children), 2)
        self.assertIsInstance(children[0], Gtk.Image)
        self.assertIsInstance(children[1], Gtk.Label)
        button.destroy()

    def test_terminal_argv_runs_commands_through_user_shell(self):
        with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
            self.assertEqual(terminal_argv(["hermes"]), ["/bin/bash", "-lc", "hermes"])
            self.assertEqual(terminal_argv(["codex", "my project"]), ["/bin/bash", "-lc", "codex 'my project'"])
            self.assertEqual(terminal_argv(None), ["/bin/bash"])

    def test_terminal_argv_passes_panel_width(self):
        with patch.dict(os.environ, {"SHELL": "/bin/bash"}):
            self.assertEqual(
                terminal_argv(["fish"], width_px=511),
                ["env", "AI_BAR_TERMINAL_WIDTH_PX=511", "/bin/bash", "-lc", "fish"],
            )

    def test_terminal_session_key_reuses_the_same_tool_session(self):
        self.assertEqual(terminal_session_key(["hermes"]), terminal_session_key(["hermes"]))
        self.assertNotEqual(terminal_session_key(["hermes"]), terminal_session_key(["codex"]))

    def test_switch_terminal_reuses_an_existing_session(self):
        window = AiBarWindow.__new__(AiBarWindow)
        hermes = Mock()
        window.terminals = {terminal_session_key(["hermes"]): hermes}
        window.detached = {}
        window.terminal_notebook = Mock()
        window.terminal_notebook.page_num.return_value = 2
        window._build_terminal = Mock()
        window.present = Mock()

        window._switch_terminal(["hermes"])

        window._build_terminal.assert_not_called()
        window.terminal_notebook.set_current_page.assert_called_once_with(2)
        hermes.grab_focus.assert_called_once_with()
        self.assertIs(window.terminal, hermes)

    def test_switch_embedded_window_focuses_the_child_x11_window(self):
        # Il solo grab_focus sul Gtk.Socket non inoltra la tastiera a una
        # normale Gtk.Window incorporata, come menugui.
        window = AiBarWindow.__new__(AiBarWindow)
        socket = Mock()
        key = "window:" + command_to_shell_line(["menugui"])
        window.terminals = {}
        window.embedded = {key: socket}
        window.embedded_window_xids = {key: 20}
        window.detached = {}
        window.terminal_notebook = Mock()
        window.terminal_notebook.page_num.return_value = 2
        window.present = Mock()
        window.wnck_screen = Mock()

        with (
            patch("ai_bar.app.GLib.idle_add") as idle_add,
            patch("ai_bar.app.focus_x11_window") as focus_x11_window,
        ):
            window._switch_embedded_window(["menugui"], "Menu")
            focus_callback = idle_add.call_args.args
            self.assertFalse(focus_callback[0](*focus_callback[1:]))

        window.terminal_notebook.set_current_page.assert_called_once_with(2)
        socket.grab_focus.assert_called_once_with()
        focus_x11_window.assert_called_once_with(20)

    def test_delayed_embedded_focus_does_not_focus_a_hidden_page(self):
        window = AiBarWindow.__new__(AiBarWindow)
        socket = Mock()
        socket.get_mapped.return_value = False
        window.terminals = {}
        window.embedded = {"window:app": socket}
        window.embedded_window_xids = {"window:app": 20}

        with patch("ai_bar.app.focus_x11_window") as focus:
            self.assertFalse(window._focus_embedded_window(socket))
        focus.assert_not_called()

    @patch("ai_bar.app.focus_x11_window")
    @patch("ai_bar.app.x11_pointer_inside_window")
    def test_click_on_embedded_window_restores_keyboard_focus(self, inside, focus):
        window = AiBarWindow.__new__(AiBarWindow)
        socket = Mock()
        socket.get_mapped.return_value = True
        window.embedded = {"window:chatgpt": socket}
        window.embedded_window_xids = {"window:chatgpt": 20}
        inside.return_value = True

        self.assertFalse(window._focus_clicked_embedded_window())

        inside.assert_called_once_with(20)
        focus.assert_called_once_with(20)

    @patch("ai_bar.app.focus_x11_window")
    @patch("ai_bar.app.x11_pointer_inside_window", return_value=False)
    def test_click_outside_embedded_window_does_not_steal_focus(self, inside, focus):
        window = AiBarWindow.__new__(AiBarWindow)
        socket = Mock()
        socket.get_mapped.return_value = True
        window.embedded = {"window:chatgpt": socket}
        window.embedded_window_xids = {"window:chatgpt": 20}

        self.assertFalse(window._focus_clicked_embedded_window())
        focus.assert_not_called()

    def test_fast_window_is_not_mistaken_for_one_existing_before_launch(self):
        window = AiBarWindow.__new__(AiBarWindow)
        key = "window:" + command_to_shell_line(["menugui"])
        old_window = Mock()
        old_window.get_xid.return_value = 10
        launched_window = Mock()
        launched_window.get_xid.return_value = 20
        launched_window.is_skip_tasklist.return_value = False
        launched = False
        window.wnck_screen = Mock()
        window.wnck_screen.get_windows_stacked.side_effect = (
            lambda: [old_window, launched_window] if launched else [old_window]
        )
        window.own_xid = 99
        window.terminals = {}
        window.embedded = {}
        window.embedded_window_xids = {}
        window.detached = {}
        window.terminal_notebook = Mock()
        window.terminal_notebook.append_page.return_value = 1
        window.present = Mock()
        socket = Mock()

        def launch(*_args, **_kwargs):
            nonlocal launched
            launched = True

        with (
            patch("ai_bar.app.EmbeddedSocket", return_value=socket),
            patch("ai_bar.app.subprocess.Popen", side_effect=launch),
            patch("ai_bar.app.GLib.timeout_add") as timeout_add,
            patch("ai_bar.app.release_x11_window", return_value=True),
        ):
            window._switch_embedded_window(["menugui"], "App")
            realize_call = socket.connect.call_args.args
            realize_call[1](socket, *realize_call[2:])
            timeout_add.call_args.args[1]()

        socket.add_id.assert_called_once_with(20)
        self.assertEqual(window.embedded_window_xids[key], 20)

    def test_existing_single_instance_window_is_embedded_without_relaunch(self):
        window = AiBarWindow.__new__(AiBarWindow)
        existing = Mock()
        existing.get_xid.return_value = 20
        existing.get_class_group_name.return_value = "Chatgpt"
        existing.is_skip_tasklist.return_value = False
        window.wnck_screen = Mock()
        window.wnck_screen.get_windows_stacked.return_value = [existing]
        window.own_xid = 99
        window.terminals = {}
        window.embedded = {}
        window.embedded_window_xids = {}
        window.detached = {}
        window.terminal_notebook = Mock()
        window.terminal_notebook.append_page.return_value = 1
        window.present = Mock()
        socket = Mock()

        with (
            patch("ai_bar.app.EmbeddedSocket", return_value=socket),
            patch("ai_bar.app.subprocess.Popen") as launch,
            patch("ai_bar.app.GLib.timeout_add") as timeout_add,
            patch("ai_bar.app.release_x11_window", return_value=True),
        ):
            window._switch_embedded_window(["chatgpt"], "ChatGPT")
            realize = socket.connect.call_args.args
            realize[1](socket, *realize[2:])
            timeout_add.call_args.args[1]()

        launch.assert_not_called()
        socket.add_id.assert_called_once_with(20)
        self.assertEqual(window.embedded_window_xids["window:chatgpt"], 20)

    def test_deep_link_is_delivered_and_existing_application_window_is_embedded(self):
        window = AiBarWindow.__new__(AiBarWindow)
        existing = Mock()
        existing.get_xid.return_value = 20
        existing.get_class_group_name.return_value = "Chatgpt"
        cmd = ["/usr/bin/chatgpt", "https://example.test/dots?id=example"]
        existing.is_skip_tasklist.return_value = False
        window.wnck_screen = Mock()
        window.wnck_screen.get_windows_stacked.return_value = [existing]
        window.own_xid = 99
        window.terminals = {}
        window.embedded = {}
        window.embedded_window_xids = {}
        window.detached = {}
        window.terminal_notebook = Mock()
        window.terminal_notebook.append_page.return_value = 1
        window.present = Mock()
        socket = Mock()

        with (
            patch("ai_bar.app.EmbeddedSocket", return_value=socket),
            patch("ai_bar.app.subprocess.Popen") as launch,
            patch("ai_bar.app.GLib.timeout_add") as timeout_add,
            patch("ai_bar.app.release_x11_window", return_value=True),
        ):
            window._switch_embedded_window(cmd, "Betty", app_id="Chatgpt")
            realize = socket.connect.call_args.args
            realize[1](socket, *realize[2:])
            timeout_add.call_args.args[1]()

        launch.assert_called_once_with(cmd, start_new_session=True)
        socket.add_id.assert_called_once_with(20)
        self.assertEqual(window.embedded_window_xids["window:" + command_to_shell_line(cmd)], 20)

    def test_slow_first_launch_is_still_embedded_after_thirty_seconds(self):
        window = AiBarWindow.__new__(AiBarWindow)
        socket = Mock()
        key = "window:chrome --app=https://chatgpt.com"
        launched_window = Mock()
        launched_window.get_xid.return_value = 20
        launched_window.is_skip_tasklist.return_value = False
        window.wnck_screen = Mock()
        window.wnck_screen.get_windows_stacked.return_value = []
        window.own_xid = 99
        window.terminals = {}
        window.embedded = {key: socket}
        window.embedded_window_xids = {}

        with (
            patch("ai_bar.app.GLib.timeout_add") as timeout_add,
            patch("ai_bar.app.GLib.idle_add") as idle_add,
            patch("ai_bar.app.release_x11_window", side_effect=[False, True]),
        ):
            window._embed_launched_window(socket, set())
            self.assertEqual(timeout_add.call_args.args[0], EMBED_POLL_INTERVAL_MS)
            poll = timeout_add.call_args.args[1]
            for _ in range(30_000 // EMBED_POLL_INTERVAL_MS):
                self.assertTrue(poll())
            socket.add_id.assert_not_called()
            window.wnck_screen.get_windows_stacked.return_value = [launched_window]
            self.assertTrue(poll())
            socket.add_id.assert_not_called()
            self.assertFalse(poll())

        socket.add_id.assert_called_once_with(20)
        self.assertEqual(window.embedded_window_xids[key], 20)
        idle_add.assert_called_once_with(window._focus_embedded_window, socket)

    def test_window_manager_releases_window_before_it_is_embedded(self):
        window = AiBarWindow.__new__(AiBarWindow)
        socket = Mock()
        key = "window:chrome --app=https://chatgpt.com"
        launched_window = Mock()
        launched_window.get_xid.return_value = 20
        launched_window.is_skip_tasklist.return_value = False
        window.wnck_screen = Mock()
        window.wnck_screen.get_windows_stacked.side_effect = ([launched_window], [])
        window.own_xid = 99
        window.terminals = {}
        window.embedded = {key: socket}
        window.embedded_window_xids = {}

        with (
            patch("ai_bar.app.GLib.timeout_add") as timeout_add,
            patch("ai_bar.app.GLib.idle_add") as idle_add,
            patch(
                "ai_bar.app.release_x11_window",
                side_effect=[False, True],
                create=True,
            ) as release,
        ):
            window._embed_launched_window(socket, set())
            poll = timeout_add.call_args.args[1]
            self.assertTrue(poll())
            socket.add_id.assert_not_called()
            self.assertNotIn(key, window.embedded_window_xids)
            self.assertFalse(poll())

        self.assertEqual(release.call_count, 2)
        release.assert_called_with(20)
        socket.add_id.assert_called_once_with(20)
        self.assertEqual(window.embedded_window_xids[key], 20)
        idle_add.assert_called_once_with(window._focus_embedded_window, socket)

    @unittest.skipIf(X is None, "python-xlib not available")
    def test_x11_window_release_waits_for_withdrawal_acknowledgement(self):
        display = xlib_display.Display()
        self.addCleanup(display.close)
        root = display.screen().root
        root.change_attributes(event_mask=X.SubstructureNotifyMask)
        client = root.create_window(
            0, 0, 10, 10, 0, X.CopyFromParent, override_redirect=True,
        )
        self.addCleanup(client.destroy)
        state = display.intern_atom("WM_STATE")
        client.change_property(state, state, 32, [1, 0])
        client.map()
        display.sync()

        self.assertFalse(release_x11_window(client.id))
        self.assertEqual(client.get_attributes().map_state, X.IsUnmapped)
        events = []
        while display.pending_events():
            events.append(display.next_event())
        self.assertTrue(any(
            event.type == X.UnmapNotify
            and event.send_event
            and event.window.id == client.id
            for event in events
        ))
        client.delete_property(state)
        display.sync()
        self.assertTrue(release_x11_window(client.id))

    @unittest.skipIf(X is None, "python-xlib not available")
    def test_embedded_window_is_restored_to_desktop_before_reload(self):
        display = xlib_display.Display()
        self.addCleanup(display.close)
        root = display.screen().root
        parent = root.create_window(0, 0, 100, 100, 0, X.CopyFromParent)
        self.addCleanup(parent.destroy)
        client = parent.create_window(0, 0, 10, 10, 0, X.CopyFromParent)
        self.addCleanup(client.destroy)
        parent.map()
        client.map()
        display.sync()

        restore_x11_window(client.id)
        display.sync()
        self.assertEqual(client.query_tree().parent.id, root.id)
        self.assertEqual(client.get_attributes().map_state, X.IsViewable)

    def test_app_id_rejects_an_unrelated_window_opened_at_the_same_time(self):
        window = AiBarWindow.__new__(AiBarWindow)
        socket = Mock()
        socket.launcher_app_id = "Chatgpt"
        key = "window:betty"
        wrong_window, native_window = Mock(), Mock()
        wrong_window.get_xid.return_value = 10
        wrong_window.get_class_group_name.return_value = "Something else"
        native_window.get_xid.return_value = 20
        native_window.get_class_group_name.return_value = "Chatgpt"
        wrong_window.is_skip_tasklist.return_value = native_window.is_skip_tasklist.return_value = False
        window.wnck_screen = Mock()
        window.wnck_screen.get_windows_stacked.return_value = [wrong_window, native_window]
        window.own_xid = 99
        window.terminals = {}
        window.embedded = {key: socket}
        window.embedded_window_xids = {}
        with (
            patch("ai_bar.app.GLib.timeout_add") as timeout_add,
            patch("ai_bar.app.release_x11_window", return_value=True) as release,
        ):
            window._embed_launched_window(socket, set())
            timeout_add.call_args.args[1]()

        release.assert_called_once_with(20)
        socket.add_id.assert_called_once_with(20)

    def test_destroyed_socket_stops_waiting_for_window_release(self):
        window = AiBarWindow.__new__(AiBarWindow)
        socket = Mock()
        key = "window:chrome"
        launched_window = Mock()
        launched_window.get_xid.return_value = 20
        launched_window.is_skip_tasklist.return_value = False
        window.wnck_screen = Mock()
        window.wnck_screen.get_windows_stacked.return_value = [launched_window]
        window.own_xid = 99
        window.terminals = {}
        window.embedded = {key: socket}
        window.embedded_window_xids = {}

        with (
            patch("ai_bar.app.GLib.timeout_add") as timeout_add,
            patch("ai_bar.app.release_x11_window", return_value=False) as release,
        ):
            window._embed_launched_window(socket, set())
            poll = timeout_add.call_args.args[1]
            self.assertTrue(poll())
            window._on_embedded_window_destroyed(socket, key)
            self.assertFalse(poll())

        release.assert_called_once_with(20)
        socket.add_id.assert_not_called()

    def test_pending_window_tools_do_not_embed_the_same_window(self):
        window = AiBarWindow.__new__(AiBarWindow)
        first_launched_window = Mock()
        first_launched_window.get_xid.return_value = 20
        first_launched_window.is_skip_tasklist.return_value = False
        second_launched_window = Mock()
        second_launched_window.get_xid.return_value = 30
        second_launched_window.is_skip_tasklist.return_value = False
        visible_windows = [first_launched_window]
        window.wnck_screen = Mock()
        window.wnck_screen.get_windows_stacked.side_effect = lambda: visible_windows
        window.own_xid = 99
        first_socket = Mock()
        second_socket = Mock()
        first_key = "window:first"
        second_key = "window:second"
        window.terminals = {}
        window.embedded = {first_key: first_socket, second_key: second_socket}
        window.embedded_window_xids = {}

        with (
            patch("ai_bar.app.GLib.timeout_add") as timeout_add,
            patch("ai_bar.app.release_x11_window", return_value=True),
        ):
            window._embed_launched_window(first_socket, set())
            first_poll = timeout_add.call_args.args[1]
            window._embed_launched_window(second_socket, set())
            second_poll = timeout_add.call_args.args[1]

            self.assertFalse(first_poll())
            self.assertTrue(second_poll())
            visible_windows.append(second_launched_window)
            self.assertFalse(second_poll())
        first_socket.add_id.assert_called_once_with(20)
        second_socket.add_id.assert_called_once_with(30)
        self.assertEqual(
            window.embedded_window_xids,
            {first_key: 20, second_key: 30},
        )

    def test_pending_withdrawals_do_not_embed_the_same_window(self):
        window = AiBarWindow.__new__(AiBarWindow)
        first_window, second_window = Mock(), Mock()
        first_window.get_xid.return_value = 20
        second_window.get_xid.return_value = 30
        first_window.is_skip_tasklist.return_value = False
        second_window.is_skip_tasklist.return_value = False
        window.wnck_screen = Mock()
        window.wnck_screen.get_windows_stacked.return_value = [first_window]
        window.own_xid = 99
        first_socket, second_socket = Mock(), Mock()
        window.terminals = {}
        window.embedded = {"window:first": first_socket, "window:second": second_socket}
        window.embedded_window_xids = {}

        with (
            patch("ai_bar.app.GLib.timeout_add") as timeout_add,
            patch("ai_bar.app.GLib.idle_add"),
            patch("ai_bar.app.release_x11_window", side_effect=[False, False, True, True]),
        ):
            window._embed_launched_window(first_socket, set())
            first_poll = timeout_add.call_args.args[1]
            window._embed_launched_window(second_socket, set())
            second_poll = timeout_add.call_args.args[1]
            self.assertTrue(first_poll())
            self.assertTrue(second_poll())
            self.assertFalse(first_poll())
            window.wnck_screen.get_windows_stacked.return_value = [second_window]
            self.assertFalse(second_poll())

        first_socket.add_id.assert_called_once_with(20)
        second_socket.add_id.assert_called_once_with(30)

    def test_destroyed_window_tool_is_not_reused(self):
        window = AiBarWindow.__new__(AiBarWindow)
        socket = Mock()
        key = "window:menugui"
        window.embedded = {key: socket}
        window.embedded_window_xids = {key: 20}

        window._on_embedded_window_destroyed(socket, key)

        self.assertNotIn(key, window.embedded)
        self.assertNotIn(key, window.embedded_window_xids)

    def test_switch_terminal_keeps_other_tool_sessions_alive(self):
        window = AiBarWindow.__new__(AiBarWindow)
        hermes = Mock()
        codex = Mock()
        window.terminals = {terminal_session_key(["hermes"]): hermes}
        window.detached = {}
        window.terminal_notebook = Mock()
        window.terminal_notebook.append_page.return_value = 1
        window._build_terminal = Mock(return_value=codex)
        window.present = Mock()
        window.panel_width = 400

        window._switch_terminal(["codex"])

        self.assertIs(window.terminals[terminal_session_key(["hermes"])], hermes)
        self.assertIs(window.terminals[terminal_session_key(["codex"])], codex)
        hermes.destroy.assert_not_called()

    def test_new_terminal_is_shown_before_becoming_visible_child(self):
        window = AiBarWindow.__new__(AiBarWindow)
        terminal = Mock()
        calls = []
        terminal.show_all.side_effect = lambda: calls.append("show")
        window.terminals = {}
        window.detached = {}
        window.terminal_notebook = Mock()
        window.terminal_notebook.append_page.return_value = 1
        window.terminal_notebook.set_current_page.side_effect = lambda _page: calls.append("select")
        window._build_terminal = Mock(return_value=terminal)
        window.present = Mock()
        window.panel_width = 400

        window._switch_terminal(["codex"])

        self.assertEqual(calls, ["show", "select"])

    def test_switch_terminal_creates_a_named_tab_for_the_tool(self):
        window = AiBarWindow.__new__(AiBarWindow)
        terminal = Mock()
        window.terminals = {}
        window.detached = {}
        window.terminal_notebook = Mock()
        window.terminal_notebook.append_page.return_value = 0
        window._build_terminal = Mock(return_value=terminal)
        window.present = Mock()
        window.panel_width = 400

        window._switch_terminal(["ds-code"])

        tab_label = window.terminal_notebook.append_page.call_args.args[1]
        self.assertEqual(tab_label.get_text(), "DS Code")
        tab_label.destroy()

    def test_terminal_copy_and_paste_shortcuts(self):
        window = AiBarWindow.__new__(AiBarWindow)
        terminal = Mock()
        copy_event = Mock(state=Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK, keyval=Gdk.KEY_c)
        paste_event = Mock(state=Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK, keyval=Gdk.KEY_v)

        self.assertTrue(window._on_terminal_key_press(terminal, copy_event))
        self.assertTrue(window._on_terminal_key_press(terminal, paste_event))

        terminal.copy_clipboard_format.assert_called_once_with(Vte.Format.TEXT)
        terminal.paste_clipboard.assert_called_once_with()

    @patch("ai_bar.app.Vte.Terminal")
    def test_terminal_uses_gray_background_and_readable_blue_palette(self, terminal_class):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {
            "terminal": {
                "command": None,
                "working_directory": "/tmp",
                "font": None,
                "scrollback_lines": 100,
            }
        }

        window._build_terminal()

        foreground, background, palette = terminal_class.return_value.set_colors.call_args.args
        self.assertEqual(foreground.to_string(), "rgb(242,242,238)")
        self.assertEqual(background.to_string(), "rgb(43,47,50)")
        self.assertEqual(palette[4].to_string(), "rgb(108,182,255)")
        self.assertEqual(palette[12].to_string(), "rgb(165,214,255)")

    def test_panel_x_for_state_slides_off_screen(self):
        self.assertEqual(panel_x_for_state("left", 0, 1920, 400, False), 5)
        self.assertEqual(panel_x_for_state("left", 0, 1920, 400, True), -400)
        self.assertEqual(panel_x_for_state("right", 1920, 1080, 400, False), 2595)
        self.assertEqual(panel_x_for_state("right", 0, 1920, 400, True), 1920)

    def test_clean_window_title_collapses_whitespace(self):
        self.assertEqual(clean_window_title("  Terminale   - fish  "), "Terminale - fish")
        self.assertEqual(clean_window_title("   "), "Finestra")

    def test_super_toggle_triggers_only_when_super_is_tapped_alone(self):
        callback = Mock()
        toggle = X11SuperToggle(callback, Mock())
        toggle.keycodes = {133}

        with patch("ai_bar.app.GLib.idle_add", side_effect=lambda fn: fn()):
            toggle._handle_event(Mock(type=X.KeyPress, detail=133))
            toggle._handle_event(Mock(type=X.KeyRelease, detail=133))

        callback.assert_called_once_with()

    def test_super_toggle_ignores_super_combinations(self):
        callback = Mock()
        toggle = X11SuperToggle(callback, Mock())
        toggle.keycodes = {133}

        with patch("ai_bar.app.GLib.idle_add", side_effect=lambda fn: fn()):
            toggle._handle_event(Mock(type=X.KeyPress, detail=133))
            toggle._handle_event(Mock(type=X.KeyPress, detail=23))
            toggle._handle_event(Mock(type=X.KeyRelease, detail=133))

        callback.assert_not_called()

    def test_super_x_requests_powerdown_once_without_toggling_panel(self):
        panel_callback = Mock()
        powerdown_callback = Mock()
        toggle = X11SuperToggle(panel_callback, powerdown_callback)
        toggle.keycodes = {133}
        toggle.powerdown_keycode = 53

        with patch("ai_bar.app.GLib.idle_add", side_effect=lambda fn: fn()):
            toggle._handle_event(Mock(type=X.KeyPress, detail=133, state=0))
            toggle._handle_event(Mock(type=X.KeyPress, detail=53, state=X.Mod4Mask))
            toggle._handle_event(Mock(type=X.KeyPress, detail=53, state=X.Mod4Mask))
            toggle._handle_event(Mock(type=X.KeyRelease, detail=133, state=X.Mod4Mask))

        powerdown_callback.assert_called_once_with()
        panel_callback.assert_not_called()

    def test_super_x_ignores_extra_modifiers(self):
        powerdown_callback = Mock()
        toggle = X11SuperToggle(Mock(), powerdown_callback)
        toggle.keycodes = {133}
        toggle.powerdown_keycode = 53

        with patch("ai_bar.app.GLib.idle_add", side_effect=lambda fn: fn()):
            toggle._handle_event(Mock(type=X.KeyPress, detail=133, state=0))
            toggle._handle_event(
                Mock(type=X.KeyPress, detail=53, state=X.Mod4Mask | X.ControlMask)
            )

        powerdown_callback.assert_not_called()

    def test_super_toggle_parses_record_events_with_protocol_display(self):
        toggle = X11SuperToggle(Mock(), Mock())
        toggle.display = Mock()
        toggle.display.display = object()
        event = Mock()
        parser = Mock()
        parser.parse_binary_value.return_value = (event, b"")
        reply = Mock(category=1, client_swapped=False, data=b"event")

        with (
            patch("ai_bar.app.record.FromServer", 1),
            patch("ai_bar.app.rq.EventField", return_value=parser),
            patch.object(toggle, "_handle_event") as handle_event,
        ):
            toggle._handle_record_reply(reply)

        parser.parse_binary_value.assert_called_once_with(
            b"event", toggle.display.display, None, None
        )
        handle_event.assert_called_once_with(event)

    def test_tray_color_hint_uses_four_rgb_triplets(self):
        self.assertEqual(len(TRAY_BACKGROUND_RGB), 3)
        self.assertTrue(all(0 <= value <= 65535 for value in TRAY_BACKGROUND_RGB))
        self.assertLess(max(TRAY_BACKGROUND_RGB), 32768)
        self.assertEqual(len(TRAY_COLOR_VALUES), 12)
        self.assertTrue(all(0 <= value <= 65535 for value in TRAY_COLOR_VALUES))
        self.assertGreater(TRAY_COLOR_VALUES[0], 32768)

    def test_realize_marks_session_ready_after_starting_tray_hosts(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.get_window = Mock(return_value=Mock())
        window._apply_panel_geometry = Mock()
        window._apply_strut = Mock()
        window._start_window_list = Mock()
        window._focus_terminal = Mock()
        window._launch_session_action = Mock()
        window.xapp_tray_host = Mock()
        window.tray_host = Mock()
        events = []
        window.xapp_tray_host.start.side_effect = lambda: events.append("xapp")
        window.tray_host.start.side_effect = lambda: events.append("xembed")
        window.xapp_tray_host.is_registered.side_effect = [False, True]
        ready_callbacks = []

        with tempfile.TemporaryDirectory() as temporary_directory:
            ready_file = Path(temporary_directory) / "tray-ready"
            with (
                patch.dict(os.environ, {"AI_BAR_READY_FILE": str(ready_file)}),
                patch("ai_bar.app.GdkX11.X11Window.get_xid", return_value=42),
                patch("ai_bar.app.X11SuperToggle") as super_toggle,
                patch("ai_bar.app.GLib.idle_add"),
                patch(
                    "ai_bar.app.GLib.timeout_add",
                    side_effect=lambda _interval, callback: ready_callbacks.append(callback),
                ),
            ):
                window._on_realize(None)
                self.assertEqual(super_toggle.call_args.args[0], window._toggle_panel_visibility)
                super_toggle.call_args.args[1]()
                window._launch_session_action.assert_called_once_with("poweroff")
                self.assertEqual(events, ["xapp", "xembed"])
                self.assertFalse(ready_file.exists())
                self.assertTrue(ready_callbacks[0]())
                self.assertFalse(ready_file.exists())
                self.assertFalse(ready_callbacks[0]())
                self.assertTrue(ready_file.exists())

    def test_realize_does_not_request_an_xid_for_a_wayland_window(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.get_window = Mock(return_value=object())
        window.own_xid = None
        window._apply_panel_geometry = Mock()
        window._apply_strut = Mock()
        window._start_window_list = Mock()
        window._focus_terminal = Mock()
        window.xapp_tray_host = None
        window.tray_host = None

        with (
            patch.dict(os.environ, {}, clear=False),
            patch("ai_bar.app.GdkX11.X11Window.get_xid") as get_xid,
            patch("ai_bar.app.X11SuperToggle"),
            patch("ai_bar.app.GLib.idle_add"),
        ):
            os.environ.pop("AI_BAR_READY_FILE", None)
            window._on_realize(None)

        get_xid.assert_not_called()
        self.assertIsNone(window.own_xid)

    def test_volume_status_from_wpctl(self):
        self.assertEqual(volume_status_from_wpctl("Volume: 0.40"), "40%")
        self.assertEqual(volume_status_from_wpctl("Volume: 1.23"), "123%")
        self.assertEqual(volume_status_from_wpctl("Volume: 0.40 [MUTED]"), "Mute")

    def test_volume_status_from_pactl_uses_loudest_channel(self):
        output = "Volume: front-left: 26291 /  40% / -23.80 dB, front-right: 80609 / 123% / 5.41 dB"
        self.assertEqual(volume_status_from_pactl(output), "123%")

    def test_volume_state_keeps_level_while_muted(self):
        wpctl_state = volume_state_from_wpctl("Volume: 0.40 [MUTED]")
        self.assertEqual((wpctl_state.percent, wpctl_state.muted), (40, True))

        pactl_state = volume_state_from_pactl("Volume: mono: 32768 / 50% / -18.00 dB", "Mute: yes")
        self.assertEqual((pactl_state.percent, pactl_state.muted), (50, True))

    def test_volume_icon_matches_level_and_mute(self):
        self.assertEqual(volume_icon_name(80, True), "audio-volume-muted-symbolic")
        self.assertEqual(volume_icon_name(0, False), "audio-volume-muted-symbolic")
        self.assertEqual(volume_icon_name(20, False), "audio-volume-low-symbolic")
        self.assertEqual(volume_icon_name(55, False), "audio-volume-medium-symbolic")
        self.assertEqual(volume_icon_name(80, False), "audio-volume-high-symbolic")

    @patch("ai_bar.app.run_system_command", side_effect=[False, True])
    def test_set_volume_clamps_and_falls_back_to_pactl(self, run_command):
        self.assertTrue(set_system_volume(120))
        self.assertEqual(
            [call.args[0] for call in run_command.call_args_list],
            [
                ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "100%"],
                ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "100%"],
            ],
        )

    @patch("ai_bar.app.run_system_command", return_value=True)
    def test_set_muted_uses_wpctl(self, run_command):
        self.assertTrue(set_system_muted(True))
        run_command.assert_called_once_with(
            ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"]
        )

    def _panel_window(self, side):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {"panel": {"side": side, "height": "screen"}}
        window.panel_width = 300
        window.panel_hidden = False
        # 2560x1440 monitor with a 37 pixel panel at the bottom and a taskbar
        # on the right, so work area and geometry differ on both axes.
        window._monitor_geometry = lambda: SimpleNamespace(
            x=0, y=240, width=2560, height=1440)
        window._monitor_workarea = lambda: SimpleNamespace(
            x=0, y=240, width=2523, height=1403)
        window.set_default_size = Mock()
        window.resize = Mock()
        window.move = Mock()
        return window

    def test_panel_geometry_stops_at_the_work_area(self):
        window = self._panel_window("left")

        window._apply_panel_geometry()

        window.resize.assert_called_once_with(300, 1393)
        window.move.assert_called_once_with(5, 245)

    def test_right_panel_is_inset_from_the_monitor_edge(self):
        # The horizontal placement must keep using the monitor geometry: the
        # work area width already excludes the strut the panel reserves, so
        # a right-hand panel would creep inwards on every reapply.
        window = self._panel_window("right")

        window._apply_panel_geometry()

        window.move.assert_called_once_with(2255, 245)

    def test_panel_width_leaves_room_for_both_margins(self):
        window = self._panel_window("left")
        window.panel_width = 3000

        window._apply_panel_geometry()

        window.resize.assert_called_once_with(2550, 1393)

    def test_panel_uses_the_margins_already_reserved_by_openbox(self):
        window = self._panel_window("left")
        window._monitor_workarea = lambda: SimpleNamespace(
            x=5, y=245, width=2550, height=1430)

        window._apply_panel_geometry()

        window.resize.assert_called_once_with(300, 1430)
        window.move.assert_called_once_with(5, 245)

    def test_show_animation_arrives_at_the_same_inset_as_initial_placement(self):
        window = self._panel_window("left")
        window.get_position = Mock(side_effect=[(-90, 245), (3, 245)])
        window._apply_strut = Mock()

        with patch("ai_bar.app.GLib.idle_add"):
            self.assertTrue(window._animate_panel_to(window._target_panel_x()))
            self.assertFalse(window._animate_panel_to(window._target_panel_x()))

        self.assertEqual(window.move.call_args_list, [call(-59, 245), call(5, 245)])
        window._apply_strut.assert_called_once()

    def test_panel_content_scrolls_instead_of_growing_past_the_screen(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {
            "panel": {"side": "left", "resizable": False},
            "launcher_groups": [],
            "terminal": {},
        }
        window.terminals = {}
        window.embedded = {}
        window.launcher_buttons = {}
        window.detached = {}
        window.detach_button = None
        window.reload_button = None
        window._build_clock = lambda: Gtk.Label()
        window._build_tray_row = lambda: Gtk.Label()
        window._build_terminal = lambda _command: Gtk.Label()
        window._build_detach_bar = lambda: Gtk.Label()
        window._build_session_buttons = lambda: Gtk.Label()

        root = window._build_content()
        scroller = root.get_children()[0]

        self.assertIsInstance(scroller, Gtk.ScrolledWindow)
        self.assertEqual(
            scroller.get_policy(),
            (Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC),
        )
        root.destroy()

    def test_panel_span_stops_at_a_reserved_bottom_panel(self):
        # A desktop panel at the bottom shrinks the work area: 1440 pixels of
        # monitor, 37 reserved, so the panel gets 1403 and must not cover them.
        workarea = SimpleNamespace(x=0, y=240, width=2560, height=1403)
        monitor = SimpleNamespace(x=0, y=240, width=2560, height=1440)

        self.assertEqual(panel_vertical_span(workarea, monitor, "screen"), (245, 1393))

    def test_panel_span_honours_an_explicit_height(self):
        workarea = SimpleNamespace(x=0, y=240, width=2560, height=1403)

        self.assertEqual(panel_vertical_span(workarea, workarea, 900), (245, 900))
        self.assertEqual(panel_vertical_span(workarea, workarea, "900"), (245, 900))
        self.assertEqual(panel_vertical_span(workarea, workarea, 1440), (245, 1393))

    def test_panel_span_is_inset_on_a_bare_monitor(self):
        monitor = SimpleNamespace(x=0, y=0, width=1920, height=1080)

        self.assertEqual(panel_vertical_span(monitor, monitor, "screen"), (5, 1070))

    def _display(self, *monitors):
        return SimpleNamespace(
            get_n_monitors=lambda: len(monitors),
            get_monitor=lambda index: monitors[index],
        )

    def test_apply_strut_clears_space_for_a_right_panel_not_on_the_screen_edge(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {"panel": {"side": "right", "reserve_space": True}}
        window.panel_hidden = False
        window.panel_width = 400
        window._monitor_geometry = lambda: SimpleNamespace(
            x=0, y=0, width=1920, height=1080
        )
        window._clear_strut = Mock()
        window._set_strut_values = Mock()
        left = self._display(
            SimpleNamespace(
                get_geometry=lambda: SimpleNamespace(x=0, y=0, width=1920, height=1080)
            ),
            SimpleNamespace(
                get_geometry=lambda: SimpleNamespace(x=1920, y=0, width=1080, height=1920)
            ),
        )

        with patch("ai_bar.app.Gdk.Display.get_default", return_value=left):
            window._apply_strut()

        window._clear_strut.assert_called_once()
        window._set_strut_values.assert_not_called()

    def test_apply_strut_keeps_space_for_a_right_panel_on_the_screen_edge(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {"panel": {"side": "right", "reserve_space": True}}
        window.panel_hidden = False
        window.panel_width = 400
        window._monitor_geometry = lambda: SimpleNamespace(
            x=1920, y=0, width=1080, height=1920
        )
        window._clear_strut = Mock()
        window._set_strut_values = Mock()
        display = self._display(
            SimpleNamespace(
                get_geometry=lambda: SimpleNamespace(x=0, y=0, width=1920, height=1080)
            ),
            SimpleNamespace(
                get_geometry=lambda: SimpleNamespace(x=1920, y=0, width=1080, height=1920)
            ),
        )

        with patch("ai_bar.app.Gdk.Display.get_default", return_value=display):
            window._apply_strut()

        window._clear_strut.assert_not_called()
        window._set_strut_values.assert_called_once_with(
            [0, 410, 0, 0, 0, 0, 0, 1919, 0, 0, 0, 0]
        )

    @patch.dict(os.environ, {"XDG_SESSION_TYPE": "wayland"})
    def test_apply_strut_skips_wayland(self):
        window = self._panel_window("left")
        window._set_strut_values = Mock()

        window._apply_strut()

        window._set_strut_values.assert_not_called()

    def _fake_window(self):
        class Window:
            def __init__(self):
                self.calls = []

            def get_geometry(self):
                return (0, 0, 800, 600)

            def unmaximize(self):
                self.calls.append("unmaximize")

            def set_geometry(self, gravity, mask, x, y, width, height):
                self.calls.append(("set_geometry", x, y))

            def maximize(self):
                self.calls.append("maximize")

        return Window()

    def _monitor(self, x, y, width, height):
        area = SimpleNamespace(x=x, y=y, width=width, height=height)
        return SimpleNamespace(get_workarea=lambda: area,
                               get_geometry=lambda: area)

    def _window_with_monitors(self, launch_monitor, panel_monitor=None):
        window = AiBarWindow.__new__(AiBarWindow)
        window.config = {"panel": {"monitor": panel_monitor,
                                   "launch_monitor": launch_monitor}}
        window.launch_monitor_warning_shown = False
        window.monitor_warning_shown = False
        primary = self._monitor(0, 240, 2560, 1403)
        secondary = self._monitor(2560, 0, 1050, 1680)
        window._primary_monitor = lambda: primary
        window._find_monitor = lambda wanted: {"DVI-D-0": primary,
                                               "DP-1": secondary}.get(wanted)
        window._resolve_monitor = lambda: (
            secondary if panel_monitor == "DP-1" else primary)
        return window

    def test_find_monitor_matches_connector_names_from_xrandr(self):
        window = AiBarWindow.__new__(AiBarWindow)
        primary = self._monitor(0, 240, 2560, 1403)
        secondary = self._monitor(2560, 0, 1050, 1680)
        display = SimpleNamespace(
            get_n_monitors=lambda: 2,
            get_monitor=lambda index: (primary, secondary)[index],
        )
        xrandr_output = (
            "Screen 0: minimum 320 x 200, current 3610 x 1680, maximum 16384 x 16384\n"
            "DVI-D-0 connected primary 2560x1403+0+240 (normal left inverted right x axis y axis) 0mm x 0mm\n"
            "DP-1 connected 1050x1680+2560+0 (normal left inverted right x axis y axis) 0mm x 0mm\n"
        )

        with patch("ai_bar.app.Gdk.Display.get_default", return_value=display), patch(
            "ai_bar.app.run_text_command",
            return_value=xrandr_output,
        ):
            self.assertIs(window._find_monitor("DP-1"), secondary)

    def test_cruscotto_targets_rightmost_monitor_by_position_not_index(self):
        window = self._window_with_monitors(None)
        window._launch = Mock()
        left = self._monitor(0, 0, 1920, 1080)
        right = self._monitor(1920, 299, 1080, 1920)
        with patch("ai_bar.app.Gdk.Display.get_default",
                   return_value=self._display(right, left)):
            window._launch_cruscotto()
        window._launch.assert_called_once_with(
            ["cruscotto-pc"], maximized=True,
            area=right.get_workarea(), window_title="Cruscotto PC")

    def test_cruscotto_works_on_single_monitor(self):
        window = self._window_with_monitors(None)
        window._launch = Mock()
        only = self._monitor(0, 0, 1920, 1080)
        with patch("ai_bar.app.Gdk.Display.get_default",
                   return_value=self._display(only)):
            window._launch_cruscotto()
        window._launch.assert_called_once_with(
            ["cruscotto-pc"], maximized=True,
            area=only.get_workarea(), window_title="Cruscotto PC")

    def test_targeted_launch_ignores_unrelated_windows_and_accepts_existing(self):
        dashboard = Mock()
        dashboard.get_name.return_value = "Cruscotto PC"
        dashboard.get_xid.return_value = 10
        unrelated = Mock()
        unrelated.get_name.return_value = "Other app"
        unrelated.get_xid.return_value = 20
        with patch("ai_bar.app.place_window") as place:
            self.assertFalse(maximize_launched_window(
                [unrelated], {10}, unrelated, 99, 99,
                window_title="Cruscotto PC"))
            place.assert_not_called()
            self.assertTrue(maximize_launched_window(
                [dashboard, unrelated], {10}, unrelated, 99, 99,
                window_title="Cruscotto PC"))
            place.assert_called_once_with(dashboard, None, True)

    def test_launch_area_is_off_by_default(self):
        # Unset means the window manager keeps deciding, so existing setups
        # are not silently changed by an upgrade.
        self.assertIsNone(self._window_with_monitors(None).\
                          _launch_area())

    def test_launch_area_auto_targets_the_primary_monitor(self):
        window = self._window_with_monitors("auto", panel_monitor="DP-1")

        area = window._launch_area()

        self.assertEqual((area.x, area.y), (0, 240))

    def test_launch_area_auto_does_nothing_when_the_panel_is_already_there(self):
        # Panel on the primary: moving windows to the primary would be pointless.
        window = self._window_with_monitors("auto")

        self.assertIsNone(window._launch_area())

    def test_launch_area_accepts_an_explicit_connector(self):
        window = self._window_with_monitors("DVI-D-0", panel_monitor="DP-1")

        area = window._launch_area()

        self.assertEqual((area.x, area.y), (0, 240))

    def test_launch_area_ignores_a_monitor_that_is_not_there(self):
        window = self._window_with_monitors("HDMI-9", panel_monitor="DP-1")

        self.assertIsNone(window._launch_area())

    def test_centered_position_centers_inside_the_area(self):
        area = SimpleNamespace(x=2560, y=0, width=1050, height=1680)

        self.assertEqual(centered_position(area, 800, 600), (2685, 540))

    def test_centered_position_keeps_oversized_windows_on_screen(self):
        area = SimpleNamespace(x=2560, y=0, width=1050, height=1680)

        self.assertEqual(centered_position(area, 2000, 2000), (2560, 0))

    def test_place_window_moves_before_maximizing(self):
        # Order matters: the window manager maximizes onto the monitor the
        # window sits on, so maximizing first would expand it on the wrong one.
        window = self._fake_window()

        with patch("ai_bar.app.Wnck", SimpleNamespace(
                WindowGravity=SimpleNamespace(CURRENT=0),
                WindowMoveResizeMask=SimpleNamespace(X=1, Y=2))):
            place_window(window, SimpleNamespace(x=0, y=240, width=2560, height=1403), True)

        self.assertEqual(window.calls,
                         ["unmaximize", ("set_geometry", 0, 240), "maximize"])

    def test_place_window_centers_when_not_maximizing(self):
        window = self._fake_window()

        with patch("ai_bar.app.Wnck", SimpleNamespace(
                WindowGravity=SimpleNamespace(CURRENT=0),
                WindowMoveResizeMask=SimpleNamespace(X=1, Y=2))):
            place_window(window, SimpleNamespace(x=0, y=240, width=2560, height=1403), False)

        self.assertNotIn("maximize", window.calls)
        self.assertIn(("set_geometry", 880, 641), window.calls)

    def test_place_window_without_an_area_only_maximizes(self):
        window = self._fake_window()

        place_window(window, None, True)

        self.assertEqual(window.calls, ["maximize"])

    def test_animation_step_never_overshoots_the_target(self):
        for distance in range(-40, 41):
            self.assertLessEqual(panel_animation_step(distance), abs(distance))

    def test_animation_reaches_the_target_for_every_panel_width(self):
        for width in range(120, 1400):
            for start, target in ((-width, 0), (0, -width)):
                position = start
                for _step in range(500):
                    distance = target - position
                    if abs(distance) <= 3:
                        break
                    step = panel_animation_step(distance)
                    position += step if distance > 0 else -step
                else:
                    self.fail(f"animation did not converge for panel width {width}")


class ActiveLauncherTests(unittest.TestCase):
    def test_page_key_matches_the_key_each_switch_registers(self):
        # Se queste due chiavi divergessero il bottone non si accenderebbe mai.
        self.assertEqual(
            launcher_page_key({"target": "terminal", "command": ["claude"]}),
            terminal_session_key(["claude"]))
        self.assertEqual(
            launcher_page_key({"target": "window", "command": ["caja"]}),
            "window:caja")
        self.assertEqual(
            launcher_page_key({"target": "url", "url": "https://example.com"}),
            "url:https://example.com")

    def test_a_plain_launcher_has_no_page_of_its_own(self):
        # Un bottone che lancia e basta non apre nessuna scheda.
        self.assertIsNone(launcher_page_key({"command": ["firefox"]}))

    def _window(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.terminals = {}
        window.detached = {}
        window.embedded = {}
        window.detached = {}
        window.launcher_buttons = {}
        return window

    def test_only_the_button_of_the_shown_page_stays_lit(self):
        window = self._window()
        claude, shell = Gtk.Button(), Gtk.Button()
        claude_page, shell_page = Gtk.Box(), Gtk.Box()
        window.terminals = {"claude": claude_page, "bash": shell_page}
        window.launcher_buttons = {"claude": claude, "bash": shell}

        window._highlight_launcher(claude_page)
        self.assertTrue(claude.get_style_context().has_class("active-launcher"))
        self.assertFalse(shell.get_style_context().has_class("active-launcher"))

        window._highlight_launcher(shell_page)
        self.assertFalse(claude.get_style_context().has_class("active-launcher"))
        self.assertTrue(shell.get_style_context().has_class("active-launcher"))

    def test_an_embedded_page_lights_its_button_too(self):
        window = self._window()
        chat = Gtk.Button()
        chat_page = Gtk.Box()
        window.embedded = {"url:https://example.com": chat_page}
        window.launcher_buttons = {"url:https://example.com": chat}

        window._highlight_launcher(chat_page)

        self.assertTrue(chat.get_style_context().has_class("active-launcher"))

    def test_a_page_without_a_button_leaves_them_all_dark(self):
        # La scheda iniziale del pannello non e' stata aperta da un bottone.
        window = self._window()
        claude = Gtk.Button()
        claude.get_style_context().add_class("active-launcher")
        window.terminals = {"claude": Gtk.Box()}
        window.launcher_buttons = {"claude": claude}

        window._highlight_launcher(Gtk.Box())

        self.assertFalse(claude.get_style_context().has_class("active-launcher"))


class DetachTests(unittest.TestCase):
    def _window(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.terminals = {}
        window.embedded = {}
        window.embedded_window_xids = {}
        window.detached = {}
        window.launcher_buttons = {}
        window.detach_button = None
        window.reload_button = None
        window.config = {"quick_launchers": []}
        return window

    @unittest.skipUnless(isinstance(Gdk.Display.get_default(), GdkX11.X11Display),
                         "requires X11")
    @patch("ai_bar.app.WebKit2")
    @patch("ai_bar.app.focus_x11_window")
    def test_tool_buttons_give_the_panel_keyboard_focus(self, focus, _webkit2):
        window = self._window()
        Gtk.Window.__init__(window)
        self.addCleanup(window.destroy)
        window.set_type_hint(Gdk.WindowTypeHint.DOCK)
        window._build_terminal = Mock(return_value=Gtk.Entry())
        window.panel_width = 400
        notebook = Gtk.Notebook()
        window.terminal_notebook = notebook
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        window.add(box)
        terminal, webview = window._build_terminal.return_value, Gtk.Entry()
        url = "https://example.com"
        window.embedded[f"url:{url}"] = webview
        notebook.append_page(webview, Gtk.Label(label="Chat"))
        tools = (
            ({"label": "Terminal", "command": ["test-terminal"], "target": "terminal"}, terminal),
            ({"label": "Chat", "url": url, "target": "url", "icon": "web-browser"}, webview),
        )
        buttons = [(window._build_launcher_button(config), page) for config, page in tools]
        for button, _page in buttons:
            box.pack_start(button, False, False, 0)
        box.pack_start(notebook, True, True, 0)
        window.show_all()

        for button, page in (*buttons, buttons[0]):
            with self.subTest(tool=button.get_tooltip_text()):
                focus.reset_mock()
                button.grab_focus()
                button.emit("clicked")

                self.assertIs(notebook.get_nth_page(notebook.get_current_page()), page)
                self.assertIs(window.get_focus(), page)
                focus.assert_called_once_with(window.get_window().get_xid())

        window._build_terminal.assert_called_once_with(["test-terminal"], width_px=400)

    def test_terminal_tool_tabs_are_independent_and_first_is_protected(self):
        window = self._window()
        notebook = Gtk.Notebook()
        self.addCleanup(notebook.destroy)
        window.terminal_notebook = notebook
        window.panel_width = 400
        window._focus_tool_page = Mock(return_value=False)
        base, second, third, other, replacement = [Gtk.Box() for _ in range(5)]
        window.terminals = {"codex": base, "fish": other}
        window.launcher_buttons = {"codex": Gtk.Button(), "fish": Gtk.Button()}
        window._build_terminal = Mock(side_effect=[second, third, replacement])
        notebook.append_page(base, Gtk.Label(label="Codex"))
        notebook.append_page(other, Gtk.Label(label="Fish"))
        notebook.connect("switch-page", window._on_terminal_page_switched)
        actions = window._build_detach_bar()
        self.addCleanup(actions.destroy)
        actions.show_all()
        notebook.show_all()
        notebook.set_current_page(0)
        window._refresh_launcher_states()
        actions.show_all()
        self.assertEqual(
            [button for button in actions.get_children() if button.get_visible()],
            [window.cycle_tab_button, window.new_tab_button,
             window.reload_button, window.detach_button],
        )
        self.assertEqual(
            window.close_tab_button.get_child().get_icon_name()[0],
            "window-close-symbolic",
        )
        self.assertFalse(window.close_tab_button.get_sensitive())
        self.assertFalse(window.cycle_tab_button.get_sensitive())
        self.assertTrue(window.reload_button.get_sensitive())
        with patch.object(window, "_reload_page") as reload_page:
            window.reload_button.emit("clicked")
        reload_page.assert_called_once_with(base)
        self.assertEqual(notebook.get_n_pages(), 2)

        window.new_tab_button.emit("clicked")
        window.new_tab_button.emit("clicked")
        self.assertIs(window._current_tool_page(), third)
        third_key = window._page_key(third)
        self.assertEqual(len(window.terminals), 4)
        self.assertTrue(window.launcher_buttons["codex"].get_style_context().has_class("active-launcher"))
        window.cycle_tab_button.emit("clicked")
        self.assertIs(window._current_tool_page(), base)
        window.cycle_tab_button.emit("clicked")
        self.assertIs(window._current_tool_page(), second)
        window._reload_current_page()
        self.assertIs(window._current_tool_page(), replacement)
        self.assertTrue(window.close_tab_button.get_sensitive())
        window.close_tab_button.emit("clicked")
        self.assertEqual(window.terminals, {"codex": base, "fish": other, third_key: third})
        self.assertEqual(notebook.get_n_pages(), 3)
        self.assertIs(window._current_tool_page(), base)
        self.assertEqual(window._build_terminal.call_args_list, [
            unittest.mock.call("codex", width_px=400),
            unittest.mock.call("codex", width_px=400),
            unittest.mock.call("codex", width_px=400),
        ])
        window._switch_terminal("fish")
        window._switch_terminal("codex")
        window._cycle_terminal_tab()
        self.assertIs(window._current_tool_page(), third)

        web = Gtk.Box()
        window.embedded["url:test"] = web
        web.show_all()
        index = notebook.append_page(web, Gtk.Label(label="Web"))
        notebook.set_current_page(index)
        self.assertEqual(
            [button for button in actions.get_children() if button.get_visible()],
            [window.reload_button, window.detach_button],
        )

    def test_detaching_one_terminal_tab_keeps_its_siblings_reachable(self):
        window = self._window()
        notebook = Gtk.Notebook()
        self.addCleanup(notebook.destroy)
        window.terminal_notebook = notebook
        window.panel_width = 400
        window._focus_tool_page = Mock()
        window._place_detached = Mock()
        window.present = Mock()
        first, extra = Gtk.Box(), Gtk.Box()
        window.terminals = {"codex": first}
        window.launcher_buttons = {"codex": Gtk.Button()}
        window._build_terminal = Mock(return_value=extra)
        notebook.append_page(first, Gtk.Label(label="Codex"))
        notebook.show_all()
        window._new_terminal_tab()
        extra_key = window._page_key(extra)
        notebook.set_current_page(notebook.page_num(first))
        window._detach_current_page()
        detached = window.detached["codex"]
        self.assertIs(detached.get_child(), first)
        window._switch_terminal("codex")
        self.assertIs(window._current_tool_page(), extra)
        window._reattach("codex", detached)
        self.assertIs(window._current_tool_page(), first)
        window._cycle_terminal_tab()
        self.assertIs(window._current_tool_page(), extra)
        self.assertIs(window.terminals[extra_key], extra)

    def test_the_first_tab_is_detachable_too(self):
        # Con terminal.command uguale al comando di un bottone, la prima scheda
        # e' anche la sua: escluderla renderebbe quel bottone inspiegabilmente
        # diverso dagli altri.
        window = self._window()

        self.assertTrue(window._detachable_page(Gtk.Box()))
        self.assertFalse(window._detachable_page(None))

    def test_page_actions_include_reload_for_the_current_tool(self):
        window = self._window()
        window._reload_current_page = Mock()

        bar = window._build_detach_bar()

        reload_button = next(
            child for child in bar.get_children()
            if child.get_tooltip_text() == "Ricarica il tool corrente"
        )
        detach_button = next(
            child for child in bar.get_children()
            if child.get_tooltip_text()
            == "Porta il tool sul desktop"
        )
        self.assertTrue(
            reload_button.get_style_context().has_class("page-action-button")
        )
        self.assertTrue(
            detach_button.get_style_context().has_class("page-action-button")
        )
        icon = detach_button.get_child().get_gicon()[0]
        self.assertEqual(icon.get_file().get_basename(), "tool-to-desktop-symbolic.svg")
        loaded = Gtk.IconTheme.get_default().lookup_by_gicon(icon, 16, 0).load_icon()
        self.assertEqual((loaded.get_width(), loaded.get_height()), (16, 16))
        reload_button.emit("clicked")

        window._reload_current_page.assert_called_once_with()
        bar.destroy()

    def test_quick_launchers_keep_configured_order_and_actions(self):
        window = self._window()
        window.config["quick_launchers"] = [
            {"label": "AnyDesk", "icon": "anydesk", "command": ["anydesk"]},
            {
                "label": "LocalSend",
                "icon": "localsend_app",
                "command": ["localsend_app"],
                "integrated": True,
            },
        ]
        window._launch = Mock()
        window._switch_embedded_window = Mock()

        bar = window._build_quick_launcher_bar()
        self.addCleanup(bar.destroy)
        actions = window._build_detach_bar()
        self.addCleanup(actions.destroy)
        *launchers, _tools = bar.get_children()
        self.assertEqual(
            [child.get_tooltip_text() for child in launchers],
            ["AnyDesk", "LocalSend"],
        )
        buttons = {
            child.get_tooltip_text(): child
            for child in launchers
        }
        buttons["AnyDesk"].emit("clicked")
        buttons["LocalSend"].emit("clicked")

        icon_sizes = {
            label: button.get_child().get_pixel_size()
            for label, button in buttons.items()
        }
        detach_icon_size = window.detach_button.get_child().get_pixel_size()
        self.assertGreater(detach_icon_size, 0)
        self.assertEqual(set(icon_sizes.values()), {detach_icon_size})
        self.assertEqual(
            window._launch.call_args_list,
            [unittest.mock.call(["anydesk"])],
        )
        window._switch_embedded_window.assert_called_once_with(
            ["localsend_app"],
            "LocalSend",
        )
        self.assertEqual(
            buttons["AnyDesk"].get_child().get_icon_name()[0],
            "anydesk",
        )
        self.assertEqual(
            buttons["LocalSend"].get_child().get_icon_name()[0],
            "localsend_app",
        )

    def test_quick_launcher_row_has_tools_on_the_right_above_the_tools_group(self):
        window = self._window()
        window.config = default_config()
        window.config["panel"]["resizable"] = False
        window.config["launcher_groups"] = [{
            "title": "Tools",
            "buttons": [{"label": "Shell", "command": ["sh"], "target": "terminal"}],
        }]
        window._build_clock = lambda: Gtk.Label(label="Clock")
        window._build_tray_row = lambda: Gtk.Label(label="Tray")
        window._build_terminal = lambda _command: Gtk.Box()
        window._build_session_buttons = lambda: Gtk.Label(label="Session")
        window._reload_current_page = Mock()
        window._detach_current_page = Mock()

        root = window._build_content()
        self.addCleanup(root.destroy)
        content = root.get_children()[0].get_child().get_child()
        children = content.get_children()
        quick_bar = children[2]
        *launchers, quick_tools = quick_bar.get_children()
        self.assertEqual(quick_bar.get_orientation(), Gtk.Orientation.HORIZONTAL)
        self.assertEqual(quick_bar.get_direction(), Gtk.TextDirection.LTR)
        self.assertEqual(quick_bar.get_halign(), Gtk.Align.END)
        self.assertEqual(
            [child.get_tooltip_text() for child in launchers],
            [button["label"] for button in window.config["quick_launchers"]],
        )
        self.assertEqual(
            [child.get_tooltip_text() for child in quick_tools.get_children()],
            [
                "Registra lo schermo",
                "Scrivi su disco le modifiche pendenti",
                "Seleziona una finestra da chiudere con xkill",
            ],
        )
        tools = children[3]
        tools_header = tools.get_children()[0]
        self.assertEqual(tools_header.get_children()[0].get_text(), "Tools")
        tool_area = children[-2]
        self.assertIsInstance(tool_area, Gtk.Overlay)
        self.assertIs(tool_area.get_child(), window.terminal_notebook)
        actions = window.reload_button.get_parent()
        self.assertIs(actions.get_parent(), tool_area)
        self.assertEqual(actions.get_halign(), Gtk.Align.END)
        self.assertEqual(actions.get_valign(), Gtk.Align.START)
        root.show_all()
        window._refresh_launcher_states()
        self.assertEqual(
            [button for button in actions.get_children() if button.get_visible()],
            [window.reload_button, window.detach_button],
        )
        self.assertTrue(window.reload_button.get_sensitive())
        self.assertTrue(window.detach_button.get_sensitive())
        window.reload_button.emit("clicked")
        window.detach_button.emit("clicked")
        window._reload_current_page.assert_called_once_with()
        window._detach_current_page.assert_called_once_with()

    def test_tools_remain_available_when_quick_launchers_are_empty(self):
        window = self._window()
        window.config = default_config()
        window.config["panel"]["resizable"] = False
        window.config["quick_launchers"] = []
        window.config["launcher_groups"] = []
        window._build_clock = lambda: Gtk.Label()
        window._build_tray_row = lambda: Gtk.Label()
        window._build_terminal = lambda _command: Gtk.Box()
        window._build_session_buttons = lambda: Gtk.Label()

        root = window._build_content()
        self.addCleanup(root.destroy)
        content = root.get_children()[0].get_child().get_child()
        self.assertEqual(len(content.get_children()), 5)
        quick_tools, = content.get_children()[2].get_children()
        self.assertEqual(len(quick_tools.get_children()), 3)

    def test_detaching_the_last_tab_leaves_the_area_empty(self):
        # Nessuna scheda di rimpiazzo: le linguette sono nascoste, quindi una
        # scheda che nessun pulsante possiede sarebbe un processo invisibile
        # che nessuno potrebbe piu' raggiungere ne' chiudere.
        window = self._window()
        notebook = Gtk.Notebook()
        window.terminal_notebook = notebook
        page = Gtk.Box()
        window.terminals = {"zsh": page}
        notebook.append_page(page, Gtk.Label(label="Zsh"))
        # Un notebook sceglie solo pagine visibili: senza questo la scheda
        # corrente resta -1 e il test proverebbe il ramo sbagliato.
        notebook.show_all()
        notebook.set_current_page(0)
        window._place_detached = Mock()

        window._detach_current_page()

        self.assertEqual(notebook.get_n_pages(), 0)
        self.assertEqual(list(window.detached), ["zsh"])

    def test_detach_button_in_the_new_window_reattaches_the_tab(self):
        window = self._window()
        window.present = Mock()
        notebook = Gtk.Notebook()
        window.terminal_notebook = notebook
        page = Gtk.Box()
        window.terminals = {"zsh": page}
        notebook.append_page(page, Gtk.Label(label="Zsh"))
        notebook.show_all()
        notebook.set_current_page(0)
        window._place_detached = Mock()
        window._reload_page = Mock()

        window._detach_current_page()

        detached = window.detached["zsh"]
        self.assertFalse(detached.get_titlebar().get_show_close_button())
        self.assertEqual(
            sum(isinstance(child, Gtk.Button)
                for child in detached.get_titlebar().get_children()),
            2,
        )
        reload_button = next(
            child for child in detached.get_titlebar().get_children()
            if child.get_tooltip_text() == "Ricarica il tool corrente"
        )
        reattach_button = next(
            child for child in detached.get_titlebar().get_children()
            if child.get_tooltip_text() == "Riporta il tool in AI-bar"
        )
        self.assertTrue(
            reload_button.get_style_context().has_class("page-action-button")
        )
        self.assertTrue(
            reattach_button.get_style_context().has_class("page-action-button")
        )
        self.assertGreater(reload_button.get_child().get_pixel_size(), 0)
        self.assertEqual(
            reload_button.get_child().get_pixel_size(),
            reattach_button.get_child().get_pixel_size(),
        )
        icon = reattach_button.get_child().get_gicon()[0]
        self.assertEqual(icon.get_file().get_basename(), "tool-to-bar-symbolic.svg")
        loaded = Gtk.IconTheme.get_default().lookup_by_gicon(icon, 16, 0).load_icon()
        self.assertEqual((loaded.get_width(), loaded.get_height()), (16, 16))
        reload_button.emit("clicked")
        reattach_button.emit("clicked")

        window._reload_page.assert_called_once_with(page)
        self.assertEqual(window.detached, {})
        self.assertEqual(notebook.get_n_pages(), 1)
        self.assertIs(notebook.get_nth_page(0), page)

    def test_reload_button_restarts_the_current_terminal(self):
        window = self._window()
        notebook = Gtk.Notebook()
        window.terminal_notebook = notebook
        background = Gtk.Box()
        previous = Gtk.Box()
        replacement = Gtk.Box()
        window.terminals = {"codex": previous}
        window.panel_width = 400
        window._build_terminal = Mock(return_value=replacement)
        notebook.append_page(background, Gtk.Label(label="Menu"))
        notebook.append_page(previous, Gtk.Label(label="Codex"))
        notebook.show_all()
        notebook.set_current_page(1)

        window._reload_current_page()

        window._build_terminal.assert_called_once_with("codex", width_px=400)
        self.assertIs(window.terminals["codex"], replacement)
        self.assertIs(notebook.get_nth_page(1), replacement)
        self.assertIs(notebook.get_nth_page(notebook.get_current_page()), replacement)
        self.assertEqual(notebook.get_tab_label_text(replacement), "Codex")

    def test_terminal_reload_restores_focus_in_panel_and_detached_window(self):
        for detached in (False, True):
            with self.subTest(detached=detached):
                window = self._window()
                Gtk.Window.__init__(window)
                self.addCleanup(window.destroy)
                notebook = Gtk.Notebook()
                window.add(notebook)
                window.terminal_notebook = notebook
                previous = Gtk.Entry()
                replacement = Gtk.Entry()
                window.terminals = {"codex": previous}
                window.panel_width = 400
                window._build_terminal = Mock(return_value=replacement)
                host = window
                if detached:
                    host = Gtk.Window()
                    self.addCleanup(host.destroy)
                    host.add(previous)
                    window.detached["codex"] = host
                else:
                    notebook.append_page(previous, Gtk.Label(label="Codex"))
                host.show_all()
                window._reload_page(previous)
                loop = GLib.MainLoop()
                GLib.timeout_add(30, lambda: (loop.quit(), False)[1])
                loop.run()
                self.assertIs(host.get_focus(), replacement)
                self.assertTrue(replacement.get_mapped())
                self.assertIs(window.terminals["codex"], replacement)

    def test_reload_button_reloads_the_current_web_app(self):
        window = self._window()
        host = Gtk.Window()
        self.addCleanup(host.destroy)
        webview = Gtk.Entry()
        webview.reload = Mock()
        host.add(webview)
        host.show_all()
        window.embedded = {"url:https://example.com": webview}

        window._reload_page(webview)

        webview.reload.assert_called_once_with()
        loop = GLib.MainLoop()
        GLib.timeout_add(20, lambda: (loop.quit(), False)[1])
        loop.run()
        self.assertIs(host.get_focus(), webview)

    def test_window_reload_uses_the_configured_stop_command(self):
        window = self._window()
        config = {"target": "window", "label": "Betty",
                  "command": ["chatgpt", "https://example.test/"],
                  "app_id": "Chatgpt", "stop_command": ["stop-chatgpt"]}
        key = "window:" + command_to_shell_line(config["command"])
        window.config["launcher_groups"] = [{"buttons": [config]}]
        button = Gtk.Button()
        self.addCleanup(button.destroy)
        window.launcher_buttons[key] = button
        socket = window._build_embedded_socket(key)
        self.addCleanup(socket.destroy)
        window.embedded[key] = socket
        window._restart_embedded_window = Mock()
        window._reload_page(socket)
        window._restart_embedded_window.assert_called_once_with(button, config)
        self.assertIs(window.embedded[key], socket)

    def test_reload_button_restarts_the_current_window_tool(self):
        window = self._window()
        notebook = Gtk.Notebook()
        window.terminal_notebook = notebook
        key = "window:menugui"
        socket = window._build_embedded_socket(key)
        window.embedded = {key: socket}
        window.embedded_window_xids = {key: 20}
        window._switch_embedded_window = Mock()
        notebook.append_page(socket, Gtk.Label(label="Menu"))
        notebook.show_all()

        self.assertTrue(window._reloadable_page(socket))
        window._reload_page(socket)

        self.assertNotIn(key, window.embedded)
        self.assertNotIn(key, window.embedded_window_xids)
        self.assertEqual(notebook.page_num(socket), -1)
        window._switch_embedded_window.assert_called_once_with("menugui", "Menu")

    def test_a_returning_tab_is_reachable_from_its_button_again(self):
        window = self._window()
        window.present = Mock()
        notebook = Gtk.Notebook()
        window.terminal_notebook = notebook
        page = Gtk.Box()
        window.terminals = {"zsh": page}
        detached = Gtk.Window(title="Zsh \u2014 ai-bar")
        detached.add(page)
        window.detached = {"zsh": detached}

        window._on_detached_closed(detached, None, "zsh")

        self.assertEqual(notebook.get_n_pages(), 1)
        self.assertIs(window.terminals["zsh"], page)
        self.assertEqual(window.detached, {})

    def test_an_embedded_window_can_be_detached_after_it_is_attached(self):
        window = self._window()
        socket = Gtk.Socket()
        key = "window:menugui"
        window.embedded = {key: socket}
        window.embedded_window_xids = {key: 20}

        self.assertTrue(window._detachable_page(socket))

    @unittest.skipIf(X is None, "python-xlib unavailable")
    def test_embedded_window_survives_detach_and_return_without_restart(self):
        # GTK failures can terminate the process, so exercise real X11 windows
        # in a child rather than taking down the entire test runner.
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("embedded_lifecycle.py"))],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_page_key_is_found_among_both_kinds_of_tab(self):
        window = self._window()
        terminal, chat, stranger = Gtk.Box(), Gtk.Box(), Gtk.Box()
        window.terminals = {"claude": terminal}
        window.embedded = {"url:https://example.com": chat}

        self.assertEqual(window._page_key(terminal), "claude")
        self.assertEqual(window._page_key(chat), "url:https://example.com")
        self.assertIsNone(window._page_key(stranger))

    def test_clicking_a_detached_tool_raises_its_window(self):
        # Senza questo page_num tornerebbe -1 e set_current_page(-1)
        # selezionerebbe l'ultima scheda, in silenzio.
        window = self._window()
        window.terminal_notebook = Mock()
        detached = Mock()
        window.detached = {terminal_session_key(["claude"]): detached}

        window._switch_terminal(["claude"], "Claude")

        detached.maximize.assert_called_once_with()
        detached.present.assert_called_once()
        detached.get_child.return_value.grab_focus.assert_called_once_with()
        window.terminal_notebook.set_current_page.assert_not_called()
        window.terminal_notebook.append_page.assert_not_called()

    def test_clicking_a_detached_window_tool_raises_its_window(self):
        window = self._window()
        key = "window:menugui"
        socket = Mock()
        detached = Mock()
        window.embedded = {key: socket}
        window.embedded_window_xids = {key: 20}
        window.detached = {key: detached}
        window.terminal_notebook = Mock()
        window.wnck_screen = Mock()

        with patch("ai_bar.app.GLib.idle_add") as idle_add:
            window._switch_embedded_window("menugui", "Menu")

        detached.maximize.assert_called_once_with()
        detached.present.assert_called_once_with()
        window.terminal_notebook.set_current_page.assert_not_called()
        idle_add.assert_called_once_with(window._focus_embedded_window, socket)

    @patch("ai_bar.app.WebKit2")
    def test_clicking_a_detached_web_app_raises_its_window(self, _webkit2):
        window = self._window()
        window.terminal_notebook = Mock()
        detached = Mock()
        window.detached = {"url:https://example.com": detached}

        window._switch_webview("https://example.com", "Chat")

        detached.maximize.assert_called_once_with()
        detached.present.assert_called_once()
        detached.get_child.return_value.grab_focus.assert_called_once_with()
        window.terminal_notebook.set_current_page.assert_not_called()

    def test_a_detached_tool_is_marked_on_its_button(self):
        window = self._window()
        claude, shell = Gtk.Button(), Gtk.Button()
        window.launcher_buttons = {"claude": claude, "bash": shell}
        window.terminal_notebook = None
        window.detached = {"claude": Mock()}

        window._refresh_launcher_states()

        self.assertTrue(claude.get_style_context().has_class("detached-launcher"))
        self.assertFalse(shell.get_style_context().has_class("detached-launcher"))

        window.detached = {}
        window._refresh_launcher_states()
        self.assertFalse(claude.get_style_context().has_class("detached-launcher"))

    def test_the_switched_page_wins_over_the_notebook_state(self):
        # Durante switch-page il notebook non ha ancora aggiornato la propria
        # pagina corrente: chiederglielo darebbe quella di prima, e il pulsante
        # "stacca" resterebbe spento sulla scheda appena aperta.
        window = self._window()
        window.home_page = Gtk.Box()
        window.detach_button = Gtk.Button()
        socket = Gtk.Socket()
        stale_socket = Gtk.Socket()
        window.embedded = {"window:menugui": socket}
        window.embedded_window_xids = {"window:menugui": 20}
        notebook = Mock()
        notebook.get_current_page.return_value = 0
        notebook.get_nth_page.return_value = stale_socket
        window.terminal_notebook = notebook

        window._refresh_launcher_states(Gtk.Box())
        self.assertTrue(window.detach_button.get_sensitive())

        window._refresh_launcher_states()
        self.assertFalse(window.detach_button.get_sensitive())

    def test_closing_a_detached_window_puts_the_tab_back(self):
        window = self._window()
        window.present = Mock()
        notebook = Gtk.Notebook()
        window.terminal_notebook = notebook
        page = Gtk.Box()
        detached = Gtk.Window(title="Claude \u2014 ai-bar")
        detached.add(page)
        window.detached = {"claude": detached}

        handled = window._on_detached_closed(detached, None, "claude")

        # True: la finestra la distruggiamo noi, dopo aver messo al sicuro
        # il contenuto.
        self.assertTrue(handled)
        self.assertEqual(window.detached, {})
        self.assertEqual(notebook.get_n_pages(), 1)
        self.assertIs(notebook.get_nth_page(0), page)
        self.assertEqual(notebook.get_tab_label_text(page), "Claude")


class FaviconTests(unittest.TestCase):
    def _window(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.favicon_targets = {}
        window.favicon_fetched = set()
        return window

    def test_same_origin_accepts_the_same_site(self):
        self.assertTrue(same_origin("https://www.example.net/app/login.php",
                                    "https://www.example.net/app/"))

    def test_same_origin_rejects_a_different_host_or_scheme(self):
        self.assertFalse(same_origin("https://evil.example.com/icon.svg",
                                     "https://www.example.net/app/"))
        self.assertFalse(same_origin("http://www.example.net/app/",
                                     "https://www.example.net/app/"))
        self.assertFalse(same_origin("https://www.example.net:8443/app/",
                                     "https://www.example.net/app/"))

    def test_same_origin_rejects_junk(self):
        for value in ("", "about:blank", "not a url"):
            with self.subTest(value=value):
                self.assertFalse(same_origin(value, "https://www.example.net/app/"))

    def test_cache_path_is_stable_and_specific_to_the_site(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"XDG_DATA_HOME": directory}):
                first = favicon_cache_path("https://a.example.net/")
                again = favicon_cache_path("https://a.example.net/")
                other = favicon_cache_path("https://b.example.net/")

        self.assertEqual(first, again)
        self.assertNotEqual(first, other)
        self.assertEqual(first.suffix, ".png")
        self.assertEqual(first.parent.name, "icons")

    def test_download_refuses_an_icon_from_another_origin(self):
        # L'indirizzo dell'icona arriva dalla pagina: dopo un redirect altrove
        # non deve diventare una richiesta verso un sito qualsiasi.
        window = self._window()

        with patch("ai_bar.app.threading.Thread") as thread:
            window._download_favicon(Mock(), "https://www.example.net/app/",
                                     "https://evil.example.com/icon.svg")

        thread.assert_not_called()
        self.assertEqual(window.favicon_fetched, set())

    def test_download_happens_once_per_icon(self):
        # favicon-changed puo' ripetersi a ogni caricamento della pagina.
        window = self._window()
        icon = "https://www.example.net/favicon.svg"

        with patch("ai_bar.app.threading.Thread") as thread:
            for _ in range(3):
                window._download_favicon(Mock(), "https://www.example.net/app/", icon)

        self.assertEqual(thread.call_count, 1)
        self.assertEqual(window.favicon_fetched, {icon})

    def test_download_ignores_a_missing_icon_address(self):
        window = self._window()

        with patch("ai_bar.app.threading.Thread") as thread:
            window._download_favicon(Mock(), "https://www.example.net/app/", None)

        thread.assert_not_called()

    def test_a_changed_favicon_reaches_the_button_of_the_same_site(self):
        # La pagina che porta l'icona e' quella effettiva (il login sta spesso
        # altrove): conta l'origine, non l'indirizzo esatto.
        window = self._window()
        window._apply_favicon = Mock()
        image = Mock()
        window.favicon_targets["https://www.example.net/app/"] = image

        window._on_favicon_changed(None, "https://www.example.net/app/login.php",
                                   "https://www.example.net/favicon.svg")
        window._apply_favicon.assert_called_once_with(
            image, "https://www.example.net/app/",
            "https://www.example.net/app/login.php",
            "https://www.example.net/favicon.svg")

        window._apply_favicon.reset_mock()
        window._on_favicon_changed(None, "https://other.example.com/",
                                   "https://other.example.com/favicon.ico")
        window._apply_favicon.assert_not_called()


class KeyringLoginTests(unittest.TestCase):
    def _window(self, credentials=None):
        window = AiBarWindow.__new__(AiBarWindow)
        window._web_credentials = Mock(return_value=credentials)
        return window

    def test_login_is_filled_on_the_site_it_was_saved_for(self):
        window = self._window(("ada", "hunter2"))
        view = Mock()
        view.get_uri.return_value = "https://www.example.net/app/login.php"

        window._fill_login(view, "https://www.example.net/app/")

        view.evaluate_javascript.assert_called_once()
        script = view.evaluate_javascript.call_args.args[0]
        self.assertIn('"ada"', script)

    def test_login_is_not_filled_after_a_redirect_elsewhere(self):
        # Il caso che conta: riempire il form su un'altra origine vorrebbe dire
        # consegnare la password a qualcun altro.
        window = self._window(("ada", "hunter2"))
        view = Mock()
        view.get_uri.return_value = "https://evil.example.com/login"

        window._fill_login(view, "https://www.example.net/app/")

        view.evaluate_javascript.assert_not_called()

    def test_nothing_is_filled_without_a_stored_login(self):
        # La voce nel portachiavi fa da interruttore: senza, la compilazione
        # automatica semplicemente non avviene.
        window = self._window(None)
        view = Mock()
        view.get_uri.return_value = "https://www.example.net/app/"

        window._fill_login(view, "https://www.example.net/app/")

        view.evaluate_javascript.assert_not_called()

    def test_a_submitted_login_is_offered_for_saving(self):
        window = self._window(None)
        window._store_credentials = Mock()
        with patch("ai_bar.app.Gtk.MessageDialog") as dialog_class:
            dialog = dialog_class.return_value
            dialog.run.return_value = Gtk.ResponseType.YES
            window._on_login_submitted(
                "https://www.example.net/app/",
                '{"username": "ada", "password": "hunter2"}')

        window._store_credentials.assert_called_once_with(
            "https://www.example.net/app/", "ada", "hunter2")

    def test_a_refused_login_is_not_stored(self):
        window = self._window(None)
        window._store_credentials = Mock()
        with patch("ai_bar.app.Gtk.MessageDialog") as dialog_class:
            dialog_class.return_value.run.return_value = Gtk.ResponseType.NO
            window._on_login_submitted(
                "https://www.example.net/app/",
                '{"username": "ada", "password": "hunter2"}')

        window._store_credentials.assert_not_called()

    def test_an_unchanged_login_is_not_asked_about_again(self):
        # Senza questo la domanda tornerebbe a ogni accesso.
        window = self._window(("ada", "hunter2"))
        window._store_credentials = Mock()
        with patch("ai_bar.app.Gtk.MessageDialog") as dialog_class:
            window._on_login_submitted(
                "https://www.example.net/app/",
                '{"username": "ada", "password": "hunter2"}')

        dialog_class.assert_not_called()
        window._store_credentials.assert_not_called()

    def test_an_incomplete_submission_is_ignored(self):
        window = self._window(None)
        window._store_credentials = Mock()
        with patch("ai_bar.app.Gtk.MessageDialog") as dialog_class:
            for payload in ("", "not json", "{}",
                            '{"username": "ada", "password": ""}'):
                with self.subTest(payload=payload):
                    window._on_login_submitted("https://www.example.net/app/", payload)

        dialog_class.assert_not_called()
        window._store_credentials.assert_not_called()

if __name__ == "__main__":
    unittest.main()
