import os
import runpy
import select
import signal
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ai-bar-stop-chatgpt"


class StopChatGPTTests(unittest.TestCase):
    def process(self, pid, *, uid=None, name="ChatGPT", child=False):
        process = Mock()
        process.name = str(pid)
        process.stat.return_value = SimpleNamespace(st_uid=os.getuid() if uid is None else uid)
        files = {"comm": Mock(), "cmdline": Mock(), "exe": Mock()}
        files["comm"].read_text.return_value = name + "\n"
        files["cmdline"].read_bytes.return_value = (
            b"/usr/lib/chatgpt/ChatGPT\0--type=renderer\0" if child
            else b"/usr/lib/chatgpt/ChatGPT\0https://example.test/\0"
        )
        process.__truediv__ = Mock(side_effect=files.__getitem__)
        return process

    def run_script(self, processes, events=(), executable="/usr/lib/chatgpt/ChatGPT"):
        with ExitStack() as stack:
            proc = stack.enter_context(patch("pathlib.Path"))
            proc.return_value.glob.return_value = processes
            self.open_pid = stack.enter_context(patch("os.pidfd_open", side_effect=lambda pid: pid + 100))
            self.close_pid = stack.enter_context(patch("os.close"))
            stack.enter_context(patch("os.readlink", return_value=executable))
            self.send = stack.enter_context(patch("signal.pidfd_send_signal"))
            poll = stack.enter_context(patch("select.poll"))
            self.poll = poll.return_value
            self.poll.poll.side_effect = events
            runpy.run_path(str(SCRIPT), run_name="__main__")

    def test_only_the_current_users_main_chatgpt_process_is_stopped_and_awaited(self):
        self.run_script([
            self.process(10), self.process(20, child=True),
            self.process(30, uid=os.getuid() + 1), self.process(40, name="chrome"),
        ], events=[[(110, select.POLLIN)]])
        self.send.assert_called_once_with(110, signal.SIGTERM)
        self.poll.register.assert_called_once_with(110, select.POLLIN)
        self.poll.unregister.assert_called_once_with(110)
        self.assertEqual(self.close_pid.call_args_list, [call(120), call(110)])

    def test_already_closed_app_succeeds_without_waiting(self):
        self.run_script([])
        self.send.assert_not_called()
        self.poll.poll.assert_not_called()

    def test_another_executable_with_the_same_process_name_is_untouched(self):
        self.run_script([self.process(10)], executable="/tmp/ChatGPT")
        self.send.assert_not_called()
        self.poll.poll.assert_not_called()
        self.close_pid.assert_called_once_with(110)

    def test_waits_until_all_instances_exit(self):
        self.run_script([self.process(10), self.process(20)], events=[
            [(110, select.POLLIN)], [(120, select.POLLIN)],
        ])
        self.assertEqual(self.poll.unregister.call_args_list, [call(110), call(120)])
        self.assertEqual(self.poll.poll.call_count, 2)

    def test_process_exiting_during_discovery_is_harmless(self):
        process = self.process(10)
        process.stat.side_effect = FileNotFoundError
        self.run_script([process])
        self.send.assert_not_called()

    def test_timeout_fails_instead_of_allowing_a_duplicate_launch(self):
        with self.assertRaisesRegex(SystemExit, "10 secondi"):
            self.run_script([self.process(10)], events=[[]])
        self.close_pid.assert_called_once_with(110)


if __name__ == "__main__":
    unittest.main()
