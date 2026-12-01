from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, TextIO


ONE_SHOT_COMMANDS = {"opencode", "hermes", "picoclaw"}


def preferences_path() -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME")
    if config_home:
        return Path(config_home) / "ai-bar" / "config-assistant.json"
    return Path.home() / ".config" / "ai-bar" / "config-assistant.json"


def load_saved_command(path: Path) -> str | None:
    try:
        preferences = json.loads(path.read_text(encoding="utf-8"))
        saved = preferences.get("command") or preferences.get("agent")
    except (OSError, AttributeError, json.JSONDecodeError):
        return None
    if isinstance(saved, str) and saved.strip():
        return saved.strip()
    return None


def save_command(path: Path, command: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"command": command}, indent=2) + "\n", encoding="utf-8")


def ask_command(
    saved_command: str | None,
    *,
    input_fn: Callable[[str], str] = input,
    output: TextIO = sys.stdout,
    which: Callable[[str], str | None] = shutil.which,
) -> str:
    default = saved_command or "codex"
    while True:
        answer = input_fn(
            f"Command [{default}] ('edit' to open the configuration): "
        ).strip()
        command = answer or default
        if command.casefold() == "edit":
            return "edit"
        try:
            argv = shlex.split(command)
        except ValueError as exc:
            print(f"Invalid command: {exc}", file=output)
            continue
        if not argv:
            print("Invalid command.", file=output)
        elif which(argv[0]) is None:
            print(f"{argv[0]} was not found on PATH.", file=output)
        else:
            return command


def assistant_prompt(config_path: Path) -> str:
    return f"""You are the AI-bar configuration assistant.
Work only on the JSON file {config_path.resolve()}. Leave the source code and other files untouched.
Read the configuration first, then ask the user what behavior they want to fix and discuss it with them. State any relevant assumptions before editing.
Preserve existing customizations and change only the necessary keys. Refer to `python3 -m ai_bar --print-default-config` and `ai_bar.config.load_config` for the supported format.
Before finishing, validate the file with `ai_bar.config.load_config` and summarize the changes."""


def command_name(command: str) -> str:
    return Path(shlex.split(command)[0]).name.casefold()


def agent_command_argv(command: str, prompt: str) -> list[str]:
    argv = shlex.split(command)
    name = Path(argv[0]).name.casefold()
    if name == "opencode":
        return [argv[0], "run", *argv[1:], prompt]
    if name == "ag":
        return [*argv, "--prompt-interactive", prompt]
    if name == "hermes":
        return [argv[0], "chat", *argv[1:], "--query", prompt]
    if name == "picoclaw":
        return [argv[0], "agent", *argv[1:], "--message", prompt]
    return [*argv, prompt]


def editor_argv(config_path: Path, editor: str | None = None) -> list[str]:
    editor_command = editor or os.environ.get("VISUAL") or os.environ.get("EDITOR")
    argv = shlex.split(editor_command) if editor_command else ["sensible-editor"]
    return [*argv, str(config_path.resolve())]


def run_dialogue(
    command: str,
    initial_prompt: str,
    *,
    input_fn: Callable[[str], str] = input,
    output: TextIO = sys.stdout,
    run_command: Callable[..., object] = subprocess.run,
) -> int:
    conversation = initial_prompt
    while True:
        try:
            completed = run_command(
                agent_command_argv(command, conversation),
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError as exc:
            print(f"Could not start {command}: {exc}", file=output)
            return 1

        response = (completed.stdout or completed.stderr or "").strip()
        if response:
            print(f"\n{command_name(command)}: {response}\n", file=output)
        if completed.returncode != 0:
            print(f"{command} exited with status {completed.returncode}.", file=output)
            return int(completed.returncode)

        answer = input_fn("You (/exit to quit): ").strip()
        if answer.casefold() in {"/fine", "/esci", "/exit"}:
            return 0
        if not answer:
            continue
        conversation += (
            f"\n\nAssistant: {response}\nUser: {answer}"
            "\nContinue the conversation and apply only the agreed changes to the file."
        )


def run(
    config_path: Path,
    *,
    preferences_file: Path | None = None,
    input_fn: Callable[[str], str] = input,
    output: TextIO = sys.stdout,
    which: Callable[[str], str | None] = shutil.which,
    execvp: Callable[[str, list[str]], object] = os.execvp,
) -> int:
    saved_path = preferences_file or preferences_path()
    command = ask_command(
        load_saved_command(saved_path),
        input_fn=input_fn,
        output=output,
        which=which,
    )
    if command == "edit":
        argv = editor_argv(config_path)
        execvp(argv[0], argv)
        return 0

    save_command(saved_path, command)
    print(f"\nStarting {command}...\n", file=output)
    prompt = assistant_prompt(config_path)
    if command_name(command) in ONE_SHOT_COMMANDS:
        return run_dialogue(command, prompt, input_fn=input_fn, output=output)
    argv = agent_command_argv(command, prompt)
    execvp(argv[0], argv)
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Interactive configuration assistant for AI-bar")
    parser.add_argument("--config", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return run(args.config)
    except (EOFError, KeyboardInterrupt):
        print("\nSelection canceled.")
        return 130
    except (OSError, RuntimeError) as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
