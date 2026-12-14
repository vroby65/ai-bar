import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from ai_bar.power import read_power_state, set_power_profile


class PowerTests(unittest.TestCase):
    @patch("ai_bar.power.Gio.bus_get_sync")
    def test_reports_ultra_only_when_every_policy_and_daemon_match(self, bus):
        properties = Mock()
        properties.unpack.return_value = ({"ActiveProfile": "power-saver", "Profiles": [
            {"Profile": "power-saver"}, {"Profile": "balanced"}, {"Profile": "performance"}]},)
        bus.return_value.call_sync.return_value = properties
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            helper = root / "helper"
            helper.touch()
            (root / "boost").write_text("0")
            for index in range(2):
                policy = root / f"policy{index}"
                policy.mkdir()
                for name, value in {"boost": "0", "scaling_max_freq": "1600000",
                                    "scaling_governor": "powersave", "energy_performance_preference": "power"}.items():
                    (policy / name).write_text(value)
            state = read_power_state(root, helper)
            self.assertEqual(state.profile, "ultra")
            self.assertEqual(state.max_ghz, 1.6)
            self.assertFalse(state.turbo)
            self.assertTrue(state.helper_available)
            self.assertIn("performance", state.available_profiles)
            (root / "policy1/scaling_max_freq").write_text("4600000")
            self.assertEqual(read_power_state(root, helper).profile, "power-saver")
            (root / "policy1/scaling_max_freq").write_text("1600000")
            (root / "policy1/energy_performance_preference").write_text("performance")
            self.assertEqual(read_power_state(root, helper).profile, "power-saver")

    @patch("ai_bar.power.Gio.bus_get_sync", side_effect=RuntimeError("No service"))
    def test_missing_service_and_controls_disable_profiles(self, bus):
        with tempfile.TemporaryDirectory() as directory:
            state = read_power_state(Path(directory), Path(directory) / "absent")
        self.assertEqual(state.available_profiles, ())
        self.assertIsNone(state.max_ghz)
        self.assertIsNone(state.turbo)
        self.assertFalse(state.helper_available)

    @patch("ai_bar.power.subprocess.run")
    def test_profile_changes_use_existing_system_helper(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with tempfile.TemporaryDirectory() as directory:
            helper = Path(directory) / "helper"
            helper.touch()
            set_power_profile("ultra", helper)
            self.assertEqual(run.call_args.args[0], ["/usr/bin/pkexec", str(helper), "ultra"])
            run.return_value = subprocess.CompletedProcess([], 1, stdout="", stderr=json.dumps({"error": "Rejected"}))
            with self.assertRaisesRegex(RuntimeError, "Rejected"):
                set_power_profile("performance", helper)

    @patch("ai_bar.power.subprocess.run")
    def test_standard_profiles_work_without_helper(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with tempfile.TemporaryDirectory() as directory:
            helper = Path(directory) / "absent"
            set_power_profile("balanced", helper)
            self.assertEqual(run.call_args.args[0], ["/usr/bin/powerprofilesctl", "set", "balanced"])
            run.reset_mock()
            with self.assertRaises(RuntimeError):
                set_power_profile("ultra", helper)
            with self.assertRaises(ValueError):
                set_power_profile("arbitrary", helper)
            run.assert_not_called()
