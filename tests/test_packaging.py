import configparser
import json
import shlex
import shutil
import sys
import os
import subprocess
import tempfile
import textwrap
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def setUp(self):
        bus = patch.dict(os.environ, {
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent-ai-bar-test-bus",
        })
        bus.start()
        self.addCleanup(bus.stop)

    def test_pyproject_installs_ai_bar_command(self):
        with (ROOT / "pyproject.toml").open("rb") as handle:
            pyproject = tomllib.load(handle)

        self.assertEqual(pyproject["project"]["scripts"]["ai-bar"], "ai_bar.app:main")

    def test_sshserver_is_installed_from_a_pinned_github_revision(self):
        with (ROOT / "pyproject.toml").open("rb") as handle:
            pyproject = tomllib.load(handle)
        dependency, = (item for item in pyproject["project"]["dependencies"]
                       if item.startswith("sshserver @ "))
        self.assertRegex(dependency,
                         r"^sshserver @ git\+https://github\.com/vroby65/sshserver\.git@[0-9a-f]{40}$")
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        packages = installer.split("APT_PACKAGES=(", 1)[1].split(")", 1)[0].split()
        self.assertIn("git", packages)

    def test_installer_uses_an_editable_install_for_testing(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")

        self.assertIn("pipx install --editable", installer)

    def test_installer_links_commands_in_usr_local_bin(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")

        self.assertIn(
            'ln -sfn -- "$AI_BAR_BIN" /usr/local/bin/ai-bar',
            installer,
        )
        self.assertIn(
            'ln -sfn -- "$PROJECT_DIR/scripts/ai-bar-openbox-session" '
            "/usr/local/bin/ai-bar-openbox-session",
            installer,
        )
        self.assertIn(
            'ln -sfn -- "$PROJECT_DIR/scripts/ai-bar-askpass" '
            "/usr/local/bin/ai-bar-askpass",
            installer,
        )
        self.assertIn(
            'ln -sfn -- "$PROJECT_DIR/scripts/ai-bar-stop-chatgpt" '
            "/usr/local/bin/ai-bar-stop-chatgpt",
            installer,
        )

    def test_installer_provides_the_graphical_askpass_dependency(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")

        self.assertIn("    yad\n", installer)

    def test_installer_provides_screen_recording_dependency(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("    ffmpeg\n", installer)

    def test_installer_provides_xkill(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("    x11-utils\n", installer)

    def test_installer_provides_mate_display_settings(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")

        self.assertIn("    mate-control-center\n", installer)

    def test_installer_applies_mintupdate_tray_fix_when_installed(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")

        self.assertIn(
            'if [ -f /usr/lib/linuxmint/mintUpdate/mintUpdate.py ]; then\n'
            '    sudo /usr/bin/python3 "$PROJECT_DIR/scripts/patch-mintupdate.py"\n'
            'fi',
            installer,
        )

    def test_installer_enables_gnome_keyring_for_lightdm(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")

        self.assertIn("    gnome-keyring\n", installer)
        self.assertIn("    libpam-gnome-keyring\n", installer)
        self.assertIn(
            "systemctl --user unmask gnome-keyring-daemon.service "
            "gnome-keyring-daemon.socket",
            installer,
        )
        self.assertIn(
            "systemctl --user enable gnome-keyring-daemon.socket",
            installer,
        )

    def test_installer_ships_the_current_user_configuration(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        start_marker = 'cat > "$CONFIG_FILE" <<\'AI_BAR_CONFIG_EOF\'\n'
        end_marker = "AI_BAR_CONFIG_EOF"

        self.assertIn(start_marker, installer)
        start = installer.index(start_marker) + len(start_marker)
        end = installer.index(end_marker, start)
        shipped_config = json.loads(installer[start:end])

        self.assertEqual(shipped_config["panel"]["side"], "left")
        self.assertEqual(
            shipped_config["tray"]["items"][1]["command"], ["mate-display-properties"]
        )
        self.assertEqual(
            shipped_config["tray"]["items"][2]["command"],
            ["/usr/bin/mate-screenshot", "--area"],
        )
        self.assertEqual(shipped_config["launcher_groups"][1]["title"], "Tools")
        self.assertIn(
            "or-codex",
            [button["label"] for button in shipped_config["launcher_groups"][1]["buttons"]],
        )

    def test_installer_includes_picom_and_the_window_profile(self):
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("    picom\n", installer)
        self.assertIn('python3 "$PROJECT_DIR/scripts/install-picom.py"', installer)
        for edge in ("top", "bottom", "left", "right"):
            self.assertIn(f"<{edge}>5</{edge}>", installer)
        theme = (ROOT / "packaging/themes/Aura Midnight/openbox-3/themerc").read_text()
        self.assertIn("border.width: 2\n", theme)
        self.assertIn("window.active.border.color: #b0b0b0", theme)
        self.assertIn("window.inactive.border.color: #808080", theme)

    def test_picom_profile_installs_for_another_user_and_preserves_originals(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            config_home = Path(temporary_directory) / 'config with spaces and "quotes"'
            config_home.mkdir()
            config = config_home / "picom.conf"
            config.write_text("vsync = true;\n")
            environment = dict(os.environ, XDG_CONFIG_HOME=str(config_home))
            command = [sys.executable, ROOT / "scripts/install-picom.py"]
            subprocess.run(command, env=environment, check=True)

            contents = config.read_text()
            self.assertIn('backend = "glx";', contents)
            self.assertIn("corner-radius = 14;", contents)
            for state in ("MAXIMIZED_VERT", "MAXIMIZED_HORZ"):
                self.assertNotIn("_NET_WM_STATE_" + state, contents)
            self.assertIn("_NET_WM_STATE_FULLSCREEN", contents)
            shader = config_home / "picom/csd-border.glsl"
            self.assertEqual(shader.read_bytes(), (ROOT / "packaging/picom/csd-border.glsl").read_bytes())
            self.assertIn(json.dumps(str(shader))[1:-1], contents)
            self.assertNotIn("/home/user", contents)
            self.assertNotIn("@SHADER_PATH@", contents)
            self.assertEqual(config.with_name("picom.conf.ai-bar.bak").read_text(), "vsync = true;\n")

            autostart = configparser.ConfigParser(interpolation=None)
            autostart.read(config_home / "autostart/picom.desktop")
            self.assertEqual(autostart["Desktop Entry"]["Exec"], "picom")
            self.assertEqual(autostart["Desktop Entry"]["OnlyShowIn"], "OPENBOX;")
            subprocess.run(command, env=environment, check=True)
            self.assertEqual(config.read_text(), contents)
            self.assertEqual(config.with_name("picom.conf.ai-bar.bak").read_text(), "vsync = true;\n")

    def test_clickable_installer_runs_from_a_checkout_with_spaces(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            checkout = Path(temporary_directory) / "checkout with spaces"
            checkout.mkdir()
            launcher = checkout / "Installa AI-bar.desktop"
            shutil.copyfile(ROOT / launcher.name, launcher)
            marker = checkout / "installer-ran"
            (checkout / "install.sh").write_text(
                '#!/usr/bin/env bash\nprintf done > "$(dirname -- "$0")/installer-ran"\n'
            )
            desktop = configparser.ConfigParser(interpolation=None)
            desktop.read(launcher)
            self.assertEqual(desktop["Desktop Entry"]["Terminal"], "true")
            argv = shlex.split(desktop["Desktop Entry"]["Exec"])
            argv = [str(launcher) if arg == "%k" else arg for arg in argv]
            subprocess.run(argv, input="\n", text=True, capture_output=True, check=True)
            self.assertEqual(marker.read_text(), "done")

    def test_installer_and_session_launcher_have_valid_shell_syntax(self):
        for path in (
            ROOT / "install.sh",
            ROOT / "scripts" / "ai-bar-openbox-session",
            ROOT / "scripts" / "ai-bar-askpass",
        ):
            subprocess.run(["bash", "-n", path], check=True)

    def test_session_launcher_uses_installed_command(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            openbox = temporary / "openbox-session"
            openbox.write_text("#!/usr/bin/env bash\nsleep 0.2\n", encoding="utf-8")
            openbox.chmod(0o755)

            arguments_file = temporary / "ai-bar-arguments"
            ai_bar = temporary / "ai-bar"
            ai_bar.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env bash
                    if [[ "${1:-}" == "--print-default-config" ]]; then
                        printf '{}\n'
                        exit 0
                    fi
                    printf '%s\n' "$*" > "$AI_BAR_TEST_ARGUMENTS"
                    sleep 5
                    """
                ),
                encoding="utf-8",
            )
            ai_bar.chmod(0o755)

            config_home = temporary / "config"
            environment = os.environ.copy()
            environment.update(
                {
                    "AI_BAR_BIN": str(ai_bar),
                    "AI_BAR_START_DELAY": "0",
                    "AI_BAR_TEST_ARGUMENTS": str(arguments_file),
                    "HOME": str(temporary),
                    "OPENBOX_SESSION": str(openbox),
                    "PYTHON_BIN": "/bin/false",
                    "XDG_CONFIG_HOME": str(config_home),
                }
            )

            subprocess.run(
                ["bash", ROOT / "scripts" / "ai-bar-openbox-session"],
                check=True,
                env=environment,
                timeout=5,
            )

            config_file = config_home / "ai-bar" / "config.json"
            self.assertEqual(config_file.read_text(encoding="utf-8"), "{}\n")
            self.assertEqual(
                arguments_file.read_text(encoding="utf-8").strip(),
                f"--config {config_file}",
            )

    def test_session_refreshes_portals_with_current_display_before_starting_apps(self):
        for update_status, restart_status in ((0, 0), (1, 0), (0, 1)):
            with self.subTest(update_status=update_status, restart_status=restart_status), \
                    tempfile.TemporaryDirectory() as temporary_directory:
                temporary = Path(temporary_directory)
                events = temporary / "events"
                config = temporary / "config/ai-bar"
                config.mkdir(parents=True)
                (config / "config.json").write_text("{}\n")
                scripts = {
                    "dbus-update-activation-environment": (
                        'printf "environment:%s:%s:%s:%s:%s:%s\\n" "$DISPLAY" "$XAUTHORITY" '
                        '"$XDG_CURRENT_DESKTOP" "$XDG_SESSION_DESKTOP" "$DESKTOP_SESSION" '
                        '"$*" >> "$EVENTS"\nexit "$UPDATE_STATUS"\n'
                    ),
                    "systemctl": (
                        'printf "systemctl:%s\\n" "$*" >> "$EVENTS"\n'
                        'if [ "$2" != "--no-block" ]; then exec sleep 15; fi\n'
                        'exit "$RESTART_STATUS"\n'
                    ),
                    "ai-bar": 'echo ai-bar >> "$EVENTS"\ntouch "$AI_BAR_READY_FILE"\nsleep 5\n',
                    "openbox-session": 'echo openbox >> "$EVENTS"\nsleep 0.1\n',
                }
                for name, body in scripts.items():
                    executable = temporary / name
                    executable.write_text("#!/usr/bin/env bash\n" + body)
                    executable.chmod(0o755)
                authority = temporary / "authority with spaces"
                environment = dict(
                    os.environ, PATH=f"{temporary}:/usr/bin:/bin", HOME=str(temporary),
                    DISPLAY=":42", XAUTHORITY=str(authority), XDG_SESSION_TYPE="x11",
                    XDG_CURRENT_DESKTOP="old-desktop", XDG_CONFIG_HOME=str(temporary / "config"),
                    XDG_RUNTIME_DIR=str(temporary), EVENTS=str(events),
                    UPDATE_STATUS=str(update_status), RESTART_STATUS=str(restart_status),
                    AI_BAR_BIN=str(temporary / "ai-bar"), AI_BAR_READY_TIMEOUT="2",
                    OPENBOX_SESSION=str(temporary / "openbox-session"),
                    SYSTEMCTL_BIN=str(temporary / "systemctl"), POLKIT_AUTH_AGENT="/bin/true",
                )
                subprocess.run(
                    ["bash", ROOT / "scripts/ai-bar-openbox-session"],
                    env=environment, check=True, timeout=5,
                )
                expected = [
                    f"environment::42:{authority}:Openbox:ai-bar-openbox:ai-bar-openbox:"
                    "--systemd DISPLAY XAUTHORITY DESKTOP_SESSION XDG_CURRENT_DESKTOP "
                    "XDG_SESSION_DESKTOP XDG_SESSION_TYPE",
                ]
                if update_status == 0:
                    expected.append(
                        "systemctl:--user --no-block restart xdg-desktop-portal-gtk.service "
                        "xdg-desktop-portal.service"
                    )
                self.assertEqual(events.read_text().splitlines(), expected + ["ai-bar", "openbox"])

    def test_session_starts_openbox_only_after_ai_bar_tray_is_ready(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            startup_order = temporary / "startup-order"

            openbox = temporary / "openbox-session"
            openbox.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env bash
                    if [[ -n "${AI_BAR_READY_FILE:-}" && -e "$AI_BAR_READY_FILE" ]]; then
                        printf 'tray-ready\n' > "$AI_BAR_TEST_STARTUP_ORDER"
                    else
                        printf 'openbox-first\n' > "$AI_BAR_TEST_STARTUP_ORDER"
                    fi
                    sleep 0.1
                    """
                ),
                encoding="utf-8",
            )
            openbox.chmod(0o755)

            ai_bar = temporary / "ai-bar"
            ai_bar.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env bash
                    if [[ "${1:-}" == "--print-default-config" ]]; then
                        printf '{}\n'
                        exit 0
                    fi
                    sleep 0.1
                    touch "$AI_BAR_READY_FILE"
                    sleep 5
                    """
                ),
                encoding="utf-8",
            )
            ai_bar.chmod(0o755)

            environment = os.environ.copy()
            environment.update(
                {
                    "AI_BAR_BIN": str(ai_bar),
                    "AI_BAR_READY_TIMEOUT": "2",
                    "AI_BAR_TEST_STARTUP_ORDER": str(startup_order),
                    "HOME": str(temporary),
                    "OPENBOX_SESSION": str(openbox),
                    "XDG_CONFIG_HOME": str(temporary / "config"),
                    "XDG_RUNTIME_DIR": str(temporary),
                }
            )

            subprocess.run(
                ["bash", ROOT / "scripts" / "ai-bar-openbox-session"],
                check=True,
                env=environment,
                timeout=5,
            )

            self.assertEqual(startup_order.read_text(encoding="utf-8"), "tray-ready\n")

    def test_session_launcher_uses_source_checkout_when_requested(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            openbox = temporary / "openbox-session"
            openbox.write_text("#!/usr/bin/env bash\nsleep 0.2\n", encoding="utf-8")
            openbox.chmod(0o755)

            source_dir = temporary / "source"
            (source_dir / "ai_bar").mkdir(parents=True)
            (source_dir / "ai_bar" / "__main__.py").write_text(
                "raise SystemExit(0)\n",
                encoding="utf-8",
            )

            arguments_file = temporary / "python-arguments"
            python = temporary / "python"
            python.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env bash
                    printf '%s\n' "$*" > "$AI_BAR_TEST_ARGUMENTS"
                    printf '%s\n' "$PYTHONPATH" > "$AI_BAR_TEST_PYTHONPATH"
                    sleep 0.1
                    """
                ),
                encoding="utf-8",
            )
            python.chmod(0o755)

            environment = os.environ.copy()
            environment.update(
                {
                    "AI_BAR_SOURCE_DIR": str(source_dir),
                    "AI_BAR_START_DELAY": "0",
                    "AI_BAR_TEST_ARGUMENTS": str(arguments_file),
                    "AI_BAR_TEST_PYTHONPATH": str(temporary / "pythonpath"),
                    "HOME": str(temporary),
                    "OPENBOX_SESSION": str(openbox),
                    "PYTHON_BIN": str(python),
                    "XDG_CONFIG_HOME": str(temporary / "config"),
                }
            )

            subprocess.run(
                ["bash", ROOT / "scripts" / "ai-bar-openbox-session"],
                check=True,
                env=environment,
                timeout=5,
            )

            self.assertEqual(
                arguments_file.read_text(encoding="utf-8").strip(),
                "-m ai_bar --config {}/ai-bar/config.json".format(temporary / "config"),
            )
            self.assertTrue((temporary / "pythonpath").read_text(encoding="utf-8").startswith(str(source_dir)))

    def test_session_launcher_restarts_ai_bar_after_crash(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            openbox = temporary / "openbox-session"
            openbox.write_text("#!/usr/bin/env bash\nsleep 1.3\n", encoding="utf-8")
            openbox.chmod(0o755)

            starts_file = temporary / "ai-bar-starts"
            ai_bar = temporary / "ai-bar"
            ai_bar.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env bash
                    if [[ "${1:-}" == "--print-default-config" ]]; then
                        printf '{}\n'
                        exit 0
                    fi
                    printf 'start\n' >> "$AI_BAR_TEST_STARTS"
                    if [[ "$(wc -l < "$AI_BAR_TEST_STARTS")" -eq 1 ]]; then
                        exit 1
                    fi
                    sleep 5
                    """
                ),
                encoding="utf-8",
            )
            ai_bar.chmod(0o755)

            environment = os.environ.copy()
            environment.update(
                {
                    "AI_BAR_BIN": str(ai_bar),
                    "AI_BAR_START_DELAY": "0",
                    "AI_BAR_TEST_STARTS": str(starts_file),
                    "HOME": str(temporary),
                    "OPENBOX_SESSION": str(openbox),
                    "XDG_CONFIG_HOME": str(temporary / "config"),
                }
            )

            subprocess.run(
                ["bash", ROOT / "scripts" / "ai-bar-openbox-session"],
                check=True,
                env=environment,
                timeout=5,
            )

            self.assertGreaterEqual(
                starts_file.read_text(encoding="utf-8").count("start\n"),
                2,
            )

    def test_session_launcher_starts_a_polkit_agent_when_available(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            openbox = temporary / "openbox-session"
            openbox.write_text(
                '#!/usr/bin/env bash\ncat /proc/self/cgroup > "$OPENBOX_CGROUP_LOG"\nsleep 0.2\n',
                encoding="utf-8",
            )
            openbox.chmod(0o755)

            agent_log = temporary / "polkit-agent.log"
            agent = temporary / "polkit-agent"
            agent.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env bash
                    printf 'started\n' >> "$POLKIT_AGENT_TEST_LOG"
                    cat /proc/self/cgroup > "$POLKIT_CGROUP_LOG"
                    sleep 5
                    """
                ),
                encoding="utf-8",
            )
            agent.chmod(0o755)

            ai_bar = temporary / "ai-bar"
            ai_bar.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env bash
                    if [[ "${1:-}" == "--print-default-config" ]]; then
                        printf '{}\n'
                        exit 0
                    fi
                    sleep 5
                    """
                ),
                encoding="utf-8",
            )
            ai_bar.chmod(0o755)

            environment = os.environ.copy()
            environment.update(
                {
                    "AI_BAR_BIN": str(ai_bar),
                    "AI_BAR_START_DELAY": "0",
                    "HOME": str(temporary),
                    "OPENBOX_SESSION": str(openbox),
                    "POLKIT_AUTH_AGENT": str(agent),
                    "POLKIT_AGENT_TEST_LOG": str(agent_log),
                    "POLKIT_CGROUP_LOG": str(temporary / "polkit-cgroup"),
                    "OPENBOX_CGROUP_LOG": str(temporary / "openbox-cgroup"),
                    "XDG_CONFIG_HOME": str(temporary / "config"),
                }
            )

            subprocess.run(
                ["bash", ROOT / "scripts" / "ai-bar-openbox-session"],
                check=True,
                env=environment,
                timeout=5,
            )

            self.assertEqual(agent_log.read_text(encoding="utf-8"), "started\n")
            session_cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8")
            self.assertEqual((temporary / "polkit-cgroup").read_text(), session_cgroup)
            self.assertEqual((temporary / "openbox-cgroup").read_text(), session_cgroup)

    def test_session_launcher_handles_reboot_inside_the_login_session(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            runtime = temporary / "runtime"
            runtime.mkdir()

            openbox = temporary / "openbox-session"
            openbox.write_text("#!/usr/bin/env bash\nsleep 0.5\n", encoding="utf-8")
            openbox.chmod(0o755)

            action_log = temporary / "systemctl-action"
            systemctl = temporary / "systemctl"
            systemctl.write_text(
                "#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > \"$ACTION_LOG\"\nprintf 'Access denied\\n' >&2\nexit 7\n",
                encoding="utf-8",
            )
            systemctl.chmod(0o755)

            result_log = temporary / "session-result"
            ai_bar = temporary / "ai-bar"
            ai_bar.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env bash
                    if [[ "${1:-}" == "--print-default-config" ]]; then
                        printf '{}\n'
                        exit 0
                    fi
                    kill -USR1 "$AI_BAR_SESSION_SUPERVISOR_PID"
                    for _attempt in {1..50}; do
                        if [[ -s "$AI_BAR_SESSION_RESULT" ]]; then
                            cp "$AI_BAR_SESSION_RESULT" "$RESULT_LOG"
                            sleep 5
                            exit 0
                        fi
                        sleep 0.01
                    done
                    exit 1
                    """
                ),
                encoding="utf-8",
            )
            ai_bar.chmod(0o755)

            environment = os.environ.copy()
            environment.update(
                {
                    "ACTION_LOG": str(action_log),
                    "AI_BAR_BIN": str(ai_bar),
                    "AI_BAR_START_DELAY": "0",
                    "HOME": str(temporary),
                    "OPENBOX_SESSION": str(openbox),
                    "RESULT_LOG": str(result_log),
                    "SYSTEMCTL_BIN": str(systemctl),
                    "XDG_CONFIG_HOME": str(temporary / "config"),
                    "XDG_RUNTIME_DIR": str(runtime),
                }
            )

            subprocess.run(
                ["bash", ROOT / "scripts" / "ai-bar-openbox-session"],
                check=True,
                env=environment,
                timeout=5,
            )

            self.assertEqual(
                action_log.read_text(encoding="utf-8"),
                "--no-ask-password\n--check-inhibitors=yes\nreboot\n",
            )
            self.assertEqual(result_log.read_text(encoding="utf-8"), "7\nAccess denied\n")


if __name__ == "__main__":
    unittest.main()
