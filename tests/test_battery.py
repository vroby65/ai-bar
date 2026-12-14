import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_bar.app import AiBarWindow, BatteryState, battery_icon_name, read_battery_state
from ai_bar.power import PowerState


class BatteryTests(unittest.TestCase):
    def battery_window(self):
        window = AiBarWindow.__new__(AiBarWindow)
        window.battery_statuses = []
        window.status_labels = []
        window.volume_controls = []
        button = window._build_battery_status()
        window.battery_power_state = PowerState("ultra", ("power-saver", "balanced", "performance"), 1.6, False, True)
        window.battery_state = BatteryState(73, "Discharging", 12.0, 2.5)
        return window, button

    def test_reads_battery_power_and_estimate_from_current_and_voltage(self):
        with tempfile.TemporaryDirectory() as directory:
            battery = Path(directory) / "BAT0"
            battery.mkdir()
            for name, value in {"type": "Battery", "capacity": 50, "status": "Discharging",
                                "current_now": 800000, "voltage_now": 15000000,
                                "charge_now": 2000000}.items():
                (battery / name).write_text(str(value))
            self.assertEqual(read_battery_state(Path(directory)), BatteryState(50, "Discharging", 12.0, 2.5))
            (battery / "status").write_text("Charging")
            self.assertEqual(read_battery_state(Path(directory)), BatteryState(50, "Charging"))

    def test_battery_button_opens_power_menu(self):
        window, button = self.battery_window()
        try:
            with patch.object(window, "_on_battery_clicked") as clicked:
                button.emit("clicked")
            clicked.assert_called_once_with(button)
        finally:
            button.destroy()

    def test_menu_shows_actual_profile_and_battery_measurements(self):
        window, button = self.battery_window()
        try:
            menu = window._build_battery_power_menu()
            self.assertTrue(window.battery_power_choices["ultra"].get_active())
            self.assertIn("Ultra risparmio", window.battery_power_heading.get_label())
            self.assertIn("12.0 W", window.battery_power_summary.get_label())
            self.assertIn("2h 30m", window.battery_power_summary.get_label())
            self.assertIn("1.60 GHz", window.battery_power_detail.get_label())
            self.assertTrue(window.battery_power_choices["performance"].get_sensitive())
            window.battery_power_state = PowerState("balanced", ("balanced", "power-saver"), None, None, False)
            window._sync_battery_power_menu()
            self.assertTrue(window.battery_power_choices["balanced"].get_active())
            self.assertFalse(window.battery_power_choices["ultra"].get_sensitive())
            self.assertFalse(window.battery_power_choices["performance"].get_sensitive())
            menu.destroy()
        finally:
            button.destroy()

    @patch("ai_bar.app.GLib.idle_add")
    @patch("ai_bar.app.threading.Thread")
    @patch("ai_bar.app.set_power_profile")
    def test_profile_selection_runs_in_worker_and_refreshes_after_success(self, apply, thread, idle):
        window, button = self.battery_window()
        try:
            menu = window._build_battery_power_menu()
            window.battery_power_choices["performance"].set_active(True)
            self.assertTrue(window.battery_power_changing)
            self.assertFalse(window.battery_power_choices["ultra"].get_sensitive())
            apply.assert_not_called()
            thread.call_args.kwargs["target"]()
            apply.assert_called_once_with("performance")
            callback, error = idle.call_args.args
            self.assertIsNone(error)
            with patch.object(window, "_refresh_battery_power") as refresh:
                callback(error)
            refresh.assert_called_once_with()
            self.assertFalse(window.battery_power_changing)
            menu.destroy()
        finally:
            button.destroy()

    @patch("ai_bar.app.GLib.idle_add")
    @patch("ai_bar.app.threading.Thread")
    @patch("ai_bar.app.set_power_profile", side_effect=RuntimeError("Kernel error"))
    def test_profile_failure_keeps_actual_selection_and_shows_error(self, apply, thread, idle):
        window, button = self.battery_window()
        try:
            menu = window._build_battery_power_menu()
            window.battery_power_choices["performance"].set_active(True)
            thread.call_args.kwargs["target"]()
            callback, error = idle.call_args.args
            with patch.object(window, "_refresh_battery_power"), patch.object(window, "_show_error") as show:
                callback(error)
            show.assert_called_once()
            self.assertIn("Kernel error", show.call_args.args[0])
            self.assertEqual(window.battery_power_state.profile, "ultra")
            self.assertTrue(window.battery_power_choices["ultra"].get_active())
            self.assertTrue(window.battery_power_choices["performance"].get_sensitive())
            menu.destroy()
        finally:
            button.destroy()

    def test_closed_window_ignores_pending_power_callback(self):
        window, button = self.battery_window()
        window.battery_power_closed = True
        try:
            with patch.object(window, "_sync_battery_power_menu") as sync:
                window._show_battery_power_state(PowerState("performance", ("performance",), 4.6, True, True))
            sync.assert_not_called()
            self.assertEqual(window.battery_power_state.profile, "ultra")
        finally:
            button.destroy()

    def test_read_started_before_profile_change_cannot_overwrite_new_state(self):
        window, button = self.battery_window()
        window.battery_power_generation = 2
        window.battery_power_loading = True
        try:
            window._show_battery_power_state(PowerState("performance", ("performance",), 4.6, True, True), 1)
            self.assertEqual(window.battery_power_state.profile, "ultra")
            self.assertTrue(window.battery_power_loading)
        finally:
            button.destroy()

    def test_missing_battery_is_not_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(read_battery_state(Path(directory)))
            self.assertIsNone(read_battery_state(Path(directory) / "missing"))

    def test_reads_battery_and_ignores_ac_supply(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, kind in (("AC", "Mains"), ("BAT0", "Battery")):
                supply = root / name
                supply.mkdir()
                (supply / "type").write_text(kind)
            (root / "BAT0/capacity").write_text("73\n")
            (root / "BAT0/status").write_text("Discharging\n")
            self.assertEqual(read_battery_state(root), BatteryState(73, "Discharging"))

    def test_icons_distinguish_charging_and_full(self):
        self.assertEqual(battery_icon_name(BatteryState(73, "Discharging")),
                         "battery-level-70-symbolic")
        self.assertEqual(battery_icon_name(BatteryState(73, "Charging")),
                         "battery-level-70-charging-symbolic")
        self.assertEqual(battery_icon_name(BatteryState(100, "Full")),
                         "battery-level-100-charged-symbolic")

    @patch("ai_bar.app.read_battery_state")
    @patch.object(AiBarWindow, "_refresh_battery_power")
    def test_widget_updates_and_hides_when_battery_is_absent(self, refresh, read_state):
        window = AiBarWindow.__new__(AiBarWindow)
        window.battery_statuses = []
        window.status_labels = []
        window.volume_controls = []
        button = window._build_battery_status()
        try:
            read_state.return_value = BatteryState(73, "Charging")
            window._update_status_items()
            self.assertTrue(button.get_visible())
            self.assertEqual(window.battery_statuses[0][1].get_text(), "73%")
            self.assertIn("in carica", button.get_tooltip_text())
            read_state.return_value = None
            window._update_status_items()
            self.assertFalse(button.get_visible())
        finally:
            button.destroy()
