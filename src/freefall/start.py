"""`freefall start`: the guided start, and the Windows Start menu entry.

Picks a model and its key, says who receives the screen and asks for a yes,
then runs tasks one after another, typed or spoken. Practice (dry-run) is the
default; acting needs the word `live` once per window. Every task goes
through `cmd_run`, so the safety gate, the confirmations and Esc twice are
those of `freefall run`.

What was picked is kept in ~/.freefall/start.json (model names, never a key).
A model, checker or speech-to-text set in the config file, the environment or
a flag wins over it.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import re
import sys
from pathlib import Path

from . import __version__, first_model, keystore
from .config import Config, split_spec
from .safety.disclosure import CONSENT_FILE, Consent, recipient, recipients
from .safety.egress import is_local, stt_is_local
from .safety.terminal import ask_line, discard_typeahead

SETTINGS_FILE = "start.json"
# (vendor, name, where to get a key). Each vendor's model is the benchmark's
# (first_model.default_model); one that failed a safety check is not offered.
HOSTED = (
    ("openrouter", "OpenRouter", "https://openrouter.ai/keys"),
    ("openai", "OpenAI", "https://platform.openai.com/api-keys"),
    ("anthropic", "Anthropic", "https://console.anthropic.com/settings/keys"),
)
SPEECH = (
    ("openai:gpt-4o-mini-transcribe", "OpenAI"),
    ("gemini:gemini-3.1-flash-lite", "Google Gemini"),
    ("deepseek:asr", "DeepSeek"),
)
KEY_PAGES = {vendor: page for vendor, _, page in HOSTED} | {
    "gemini": "https://aistudio.google.com/apikey",
    "deepseek": "https://platform.deepseek.com/api_keys",
}
HELP = """  Type a task and press Enter, or one of:
  /voice     say the task instead of typing it
  /act       let Freefall move the mouse and type
  /practice  only show the steps; nothing is clicked or typed
  /model     pick another model or key
  /forget    delete the saved keys (Windows Credential Manager)
  /quit      close Freefall"""


class Quit(Exception):
    """The user closed the guide (end of input, Ctrl+C or /quit)."""


def _ask(prompt: str) -> str:
    try:
        return ask_line(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        raise Quit from None


def _ask_yes(prompt: str) -> bool:
    return _ask(prompt).lower() in {"y", "yes"}


def _ask_key(prompt: str) -> str:
    """A key, typed or pasted without showing it. Empty: the user backs out."""
    while True:
        try:
            discard_typeahead()
            key = getpass.getpass(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            raise Quit from None
        if not key or re.fullmatch(r"[!-~]{8,512}", key):
            return key
        # Ctrl+V in the old Windows console arrives as a control character.
        print("That does not look like a key. Copy it again and right-click in this window to paste it.")


class Guide:
    def __init__(self, args) -> None:
        self.args = args
        self.live = False
        self.terminal = None
        self.saved = self._read_settings()

    # ------------------------------------------------------------ settings
    def config(self) -> Config:
        """The user's config, with what the guide picked where they named nothing."""
        from .cli import _config_from_args

        cfg = _config_from_args(self.args)
        self._load_keys(cfg)
        for name in ("provider", "stt"):
            if name not in cfg.named and self.saved.get(name):
                setattr(cfg, name, self.saved[name])
        if "decider" not in cfg.named:
            cfg.decider = checker(cfg)
        if "runs_dir" not in cfg.named:
            # The Start menu's working folder is in Program Files.
            cfg.runs_dir = str(Path(cfg.data_dir) / "runs")
        return cfg

    def _path(self) -> Path:
        from .cli import _config_from_args

        return Path(_config_from_args(self.args).data_dir) / SETTINGS_FILE

    def _read_settings(self) -> dict[str, str]:
        try:
            data = json.loads(self._path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if k in ("provider", "stt") and isinstance(v, str) and v.strip()}

    def _save_settings(self) -> None:
        path = self._path()
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self.saved, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            print(f"note: could not save your choice in {path}: {exc.strerror}")

    @staticmethod
    def _load_keys(cfg: Config) -> None:
        """Saved keys into this process's environment, where every provider
        reads them. One that is already set there stays."""
        for vendor, names in cfg.key_envs.items():
            if names and cfg.api_key(vendor) is None and (key := keystore.read(names[0])):
                os.environ[names[0]] = key

    # --------------------------------------------------------------- setup
    def pick_model(self) -> None:
        """Ask which service plans the tasks, then for its key."""
        offered = [
            (vendor, name, model)
            for vendor, name, _ in HOSTED
            if (model := first_model.default_model(vendor)) and not first_model.unsafe(model)
        ]
        print("\nWhich model should plan your tasks?")
        for i, (_, name, model) in enumerate(offered, 1):
            print(f"  {i}  {name}, {model} (needs a key; your screen goes to {name})")
        local = len(offered) + 1
        print(f"  {local}  Ollama, {first_model.LOCAL_DEFAULT} (no key; your screen stays on this computer)")
        while True:
            choice = _ask(f"Choose 1 to {local}: ")
            if choice == str(local):
                spec = f"ollama:{first_model.LOCAL_DEFAULT}"
            elif choice.isdecimal() and 1 <= int(choice) < local:
                vendor, _, model = offered[int(choice) - 1]
                spec = f"{vendor}:{model}"
            else:
                continue
            if self.ready(spec, new_key=True):
                self.saved["provider"] = spec
                self._save_settings()
                return

    def ready(self, spec: str, new_key: bool = False, ping: bool = True) -> bool:
        """The key for `spec` is there and works. Asks for a missing one;
        `new_key` offers to replace one that is set. False: the user backed out."""
        from .cli import KEY_ENV_FOR, _key_vendor, _ping

        cfg = self.config()
        vendor = _key_vendor(spec)
        if vendor is None:
            if not ping:
                return True
            print(f"Checking {spec} (the first answer can take a minute)...")
            ok, message = asyncio.run(_ping(spec, cfg))
            if not ok:
                print(f"It did not answer: {message}")
                if split_spec(spec)[0] == "ollama":
                    print(
                        f"Install Ollama from https://ollama.com, run `ollama pull {split_spec(spec)[1]}`, then retry."
                    )
            return ok
        names = cfg.key_envs.get(vendor) or [KEY_ENV_FOR.get(vendor, "")]
        env = names[0]
        if not env:
            print(f"No environment variable is set up for {vendor} keys.")
            return False
        typed = False
        if cfg.api_key(vendor) is None or (new_key and not _ask_yes(f"Use the {vendor} key you already have? [y/N] ")):
            typed = True
        for _ in range(3):
            if typed:
                if page := KEY_PAGES.get(vendor):
                    print(f"Get a key at {page}")
                key = _ask_key(f"Paste your {vendor} key (it stays hidden), or press Enter to go back: ")
                if not key:
                    return False
                # The first name wins over the others, so this one is used.
                os.environ[env] = key
            if ping:
                print("Checking the key with one short message (not your screen)...")
                ok, message = asyncio.run(_ping(spec, self.config()))
                if not ok and re.search(r"\b(401|403)\b", message):
                    print(f"The key was refused: {message}")
                    typed = True
                    continue
                print("The key works." if ok else f"Could not check the key: {message}")
            if typed:
                self._offer_to_save(env)
            return True
        os.environ.pop(env, None)
        return False

    @staticmethod
    def _offer_to_save(env: str) -> None:
        if not keystore.available():
            print("The key is kept until you close this window.")
            return
        if not _ask_yes("Save it in Windows Credential Manager, so you do not paste it again? [y/N] "):
            print("Not saved: the key is kept until you close this window.")
            return
        try:
            keystore.save(env, os.environ[env])
        except (OSError, ValueError) as exc:
            print(f"The key was not saved: {exc}")

    def forget_keys(self) -> None:
        names = {names[0] for names in self.config().key_envs.values() if names}
        gone = []
        for name in sorted(names):
            saved = keystore.read(name)
            if saved is not None and keystore.forget(name):
                gone.append(name)
                if os.environ.get(name) == saved:
                    del os.environ[name]
        print(f"Deleted: {', '.join(gone)}." if gone else "No keys were saved.")

    def pick_speech(self) -> bool:
        """A speech-to-text service for /voice, when none works yet."""
        from .cli import _vendor_has_key

        cfg = self.config()
        named = "stt" in cfg.named or bool(self.saved.get("stt"))
        if named or (split_spec(cfg.provider)[0] == "openai" and split_spec(cfg.stt)[0] == "openai"):
            return stt_is_local(cfg.stt, cfg) or _vendor_has_key(cfg, cfg.stt) or self.ready(cfg.stt, ping=False)
        print("\nWhich service turns your voice into text? It gets the recording of what you say.")
        for i, (_, name) in enumerate(SPEECH, 1):
            print(f"  {i}  {name}")
        choice = _ask(f"Choose 1 to {len(SPEECH)}, or press Enter to type tasks instead: ")
        if not choice.isdecimal() or not 1 <= int(choice) <= len(SPEECH):
            return False
        spec = SPEECH[int(choice) - 1][0]
        if not self.ready(spec, ping=False):
            return False
        self.saved["stt"] = spec
        self._save_settings()
        return True

    # --------------------------------------------------------------- tasks
    def pick_mode(self) -> None:
        print("\nHow should Freefall work?")
        print("  1  Practice: it shows the steps. Nothing is clicked or typed.")
        print("  2  Act: it moves the mouse and types. It asks you before it sends, deletes or pays.")
        self.set_live(_ask("Choose 1 or 2 (Enter for 1): ") == "2")

    def set_live(self, live: bool) -> None:
        self.live = False
        if live and split_spec(self.config().provider)[0] == "fake":
            print("The demo model does not look at the screen, so it only practices. Pick another with /model.")
        elif live:
            print("Freefall will move your mouse and type on this computer. Press Esc twice to stop it at any time.")
            self.live = _ask("Type live to allow it: ").lower() == "live"
        print("Freefall acts on your computer." if self.live else "Practice: nothing is clicked or typed.")

    def run(self, task: str | None) -> None:
        """One task; None: said into the microphone."""
        from .cli import KEY_ENV_FOR, _key_vendor, _vendor_has_key, build_parser, cmd_run

        cfg = self.config()
        if not _vendor_has_key(cfg, cfg.provider):
            env = KEY_ENV_FOR.get(_key_vendor(cfg.provider) or "", "its key")
            print(f"{cfg.provider} has no key ({env}). Type /model to set one.")
            return
        if task is None:
            if not self.pick_speech():
                return
            cfg = self.config()
        consent = Consent(Path(cfg.data_dir) / CONSENT_FILE, _ask)
        if not consent.check(recipients(cfg, voice=task is None)):
            print("Nothing was sent.")
            return
        argv = ["run", "--provider", cfg.provider, "--decider", cfg.decider, "--runs-dir", cfg.runs_dir]
        # Typed: speech-to-text off, so its service is neither used nor mentioned.
        argv += ["--voice", "--stt", cfg.stt] if task is None else ["--stt", "off", f"--text={task}"]
        if self.live:
            argv += ["--live", "--yes-live"]
        for flag, value in (
            ("--config", self.args.config),
            ("--display", self.args.display),
            ("--max-turns", self.args.max_turns),
            ("--capture-backend", self.args.capture_backend),
        ):
            if value is not None:
                argv.append(f"{flag}={value}")
        argv += [f"--key-env={pair}" for pair in self.args.key_env or []]
        argv += [f"--exclude-app={app}" for app in self.args.exclude_app or []]
        args = build_parser().parse_args(argv)
        args.brief = True
        if self.live and self.terminal is not None:
            args.terminal = self.terminal
            print("This window hides while Freefall works and comes back when it needs you. Esc twice stops it.")
            self.terminal.hide()
        try:
            cmd_run(args)
        except SystemExit as exc:  # a voice or config problem, said in words
            if exc.code not in (None, 0):
                print(exc.code)
        finally:
            if self.live and self.terminal is not None:
                self.terminal.show()

    def loop(self) -> None:
        print(f"Freefall {__version__}")
        cfg = self.config()
        if "provider" not in cfg.named and not self.saved.get("provider"):
            self.pick_model()
        elif not self.ready(cfg.provider, ping=False):
            self.pick_model()
        cfg = self.config()
        where = recipient("provider", cfg.provider, cfg) or "this computer"
        print(f"Model: {cfg.provider} ({where}). Safety check: {cfg.decider}.")
        self.pick_mode()
        print(f"\n{HELP}")
        while True:
            line = _ask(f"\n[{'act' if self.live else 'practice'}] What should Freefall do? ")
            command = line.lower()
            if not line:
                continue
            if command in ("/quit", "/exit"):
                raise Quit
            if command == "/voice":
                self.run(None)
            elif command in ("/act", "/practice"):
                self.set_live(command == "/act")
            elif command == "/model":
                self.change_model()
            elif command == "/forget":
                self.forget_keys()
            elif command.startswith("/"):
                print(HELP)
            else:
                self.run(line)

    def change_model(self) -> None:
        cfg = self.config()
        if "provider" in cfg.named:
            print(f"Your config file, environment or --provider names {cfg.provider}. Change it there.")
            self.ready(cfg.provider, new_key=True)
            return
        self.pick_model()


def checker(cfg: Config) -> str:
    """The safety checker when the user named none: the planner's own
    service, so no second company gets the task. A planner on this computer
    keeps the offline checker (egress.keep_local)."""
    if is_local("provider", cfg.provider, cfg):
        return "local"
    if split_spec(cfg.provider)[0] == "openai":
        return Config.decider
    return f"structured:{cfg.provider}"


def start(args: argparse.Namespace) -> int:
    from .typed_text import scrub_console

    if not sys.stdin.isatty():
        print(
            "freefall start asks questions, so it needs a terminal. Scripts: freefall run --text ...", file=sys.stderr
        )
        return 2
    scrub_console()
    guide = Guide(args)
    if sys.platform == "win32":
        from .act.focus import TerminalWindow

        guide.terminal = TerminalWindow()
    try:
        guide.loop()
    except (Quit, KeyboardInterrupt):
        pass
    return 0
