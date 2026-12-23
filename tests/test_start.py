"""`freefall start`, the guided start behind the Windows Start menu entry.

Offline: no provider is called, no screen is captured, no key store is
touched (each is a stand-in). `cmd_run` is replaced by a recorder, so these
tests see exactly the `freefall run` command each task becomes.
"""

import json
import re
from pathlib import Path

import pytest

from freefall import cli, keystore, start
from freefall.config import Config
from freefall.safety import disclosure
from freefall.safety.disclosure import Consent, recipient, recipients

ROOT = Path(__file__).resolve().parents[1]
KEY = "sk-or-test-not-real"


@pytest.fixture
def guide(monkeypatch, tmp_path):
    """Runs the guide over scripted answers; returns what it asked and ran."""
    for name in [n for names in Config().key_envs.values() for n in names]:
        monkeypatch.setenv(name, "")  # restored after the test, also when the guide sets it
        monkeypatch.delenv(name)
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr("freefall.config.CONFIG_PATHS", [])
    vault, runs, pings = {}, [], []
    monkeypatch.setattr(keystore, "available", lambda: True)
    monkeypatch.setattr(keystore, "read", vault.get)
    monkeypatch.setattr(keystore, "save", vault.__setitem__)
    monkeypatch.setattr(keystore, "forget", lambda name: vault.pop(name, None) is not None)
    monkeypatch.setattr(start.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("freefall.typed_text.scrub_console", lambda: None)
    monkeypatch.setattr(start.sys, "platform", "linux")
    monkeypatch.setattr(cli, "cmd_run", lambda args: runs.append(args) or 0)

    class G:
        ping = (True, "ok")
        data = tmp_path / "data"

        def __call__(self, *answers, keys=(), argv=()):
            left, hidden = list(answers), list(keys)
            self.asked = []

            def ask(prompt):
                self.asked.append(prompt)
                if not left:
                    raise EOFError
                return left.pop(0)

            def secret(prompt):
                self.asked.append(prompt)
                return hidden.pop(0)

            async def ping(spec, cfg):
                pings.append(spec)
                return self.ping.pop(0) if isinstance(self.ping, list) else self.ping

            monkeypatch.setattr(start, "ask_line", ask)
            monkeypatch.setattr(start, "discard_typeahead", lambda: None)
            monkeypatch.setattr(start.getpass, "getpass", secret)
            monkeypatch.setattr(cli, "_ping", ping)
            assert cli.main(["start", *argv]) == 0
            assert not left, f"never asked for {left}"
            return self.runs

    g = G()
    g.vault, g.runs, g.pings = vault, runs, pings
    return g


def test_first_start_picks_a_model_asks_for_the_screen_and_practices(guide, capsys):
    # 1 OpenRouter, do not save the key, practice, a task, yes to the screen.
    (run,) = guide("1", "n", "", "open the calculator", "y", keys=[KEY])
    assert run.live is False and run.text == "open the calculator" and run.brief is True
    assert run.provider == "openrouter:anthropic/claude-haiku-5.5"
    assert run.decider == f"structured:{run.provider}", "no second company gets the task"
    assert run.runs_dir == str(guide.data / "runs"), "not the folder the Start menu starts in"
    assert guide.pings == [run.provider] and guide.vault == {}
    out = capsys.readouterr().out
    assert KEY not in out
    assert out.index("Your screen and the text you type go to OpenRouter (Anthropic model)") > 0
    assert json.loads((guide.data / "start.json").read_text()) == {"provider": run.provider}


def test_the_next_start_asks_for_neither_the_model_nor_the_screen(guide):
    guide("1", "y", "", "one", "y", keys=[KEY])
    assert guide.vault == {"OPENROUTER_API_KEY": KEY}
    runs = guide("", "two", "/quit")
    assert [r.text for r in runs] == ["one", "two"]
    assert KEY not in "".join(p.read_text() for p in guide.data.rglob("*.json"))


def test_a_saved_key_is_found_again_and_forgotten_on_request(guide, monkeypatch):
    guide("1", "y", "", keys=[KEY])
    monkeypatch.delenv("OPENROUTER_API_KEY")
    guide("", "/forget", "task")
    assert guide.vault == {} and guide.runs == [], "no key left: nothing runs"


@pytest.mark.parametrize(("word", "live"), [("live", True), ("yes", False), ("", False)])
def test_acting_needs_the_word_live(guide, word, live):
    (run,) = guide("1", "n", "2", word, "open the calculator", "y", keys=[KEY])
    assert run.live is live and run.yes_live is live


def test_act_and_practice_switch_between_tasks(guide):
    runs = guide("1", "n", "", "/act", "live", "a", "y", "/practice", "b", keys=[KEY])
    assert [(r.text, r.live) for r in runs] == [("a", True), ("b", False)]


@pytest.mark.parametrize("answer", ["", "n", "no", "ok"])
def test_no_yes_no_screen(guide, answer, capsys):
    assert guide("1", "n", "", "task", answer, keys=[KEY]) == []
    assert "Nothing was sent." in capsys.readouterr().out
    assert not (guide.data / disclosure.CONSENT_FILE).exists()


def test_a_new_company_asks_again(guide):
    guide("1", "n", "", "a", "y", keys=[KEY])
    runs = guide("", "/model", "2", "n", "b", "y", "c", keys=["sk-test-0000000000000000"])
    assert [r.provider for r in runs][1:] == ["openai:gpt-6-luna"] * 2
    assert runs[-1].decider == "openai:gpt-6-luna"


def test_a_refused_key_is_asked_for_again_and_never_saved(guide, monkeypatch):
    guide.ping = [(False, "FAIL ProviderError: HTTP 401: bad key"), (True, "ok")]
    guide("1", "y", "", keys=["sk-wrong-0000000000", KEY])
    assert guide.vault == {"OPENROUTER_API_KEY": KEY}


def test_ollama_needs_no_key_and_nothing_leaves_the_computer(guide, capsys):
    (run,) = guide("4", "", "task", "y")
    assert run.provider.startswith("ollama:") and run.decider == "local"
    assert "no hosted service gets it" in capsys.readouterr().out


def test_ollama_that_does_not_answer_is_not_picked(guide, capsys):
    guide.ping = (False, "FAIL ConnectError")
    guide("4")
    assert "ollama pull" in capsys.readouterr().out and not (guide.data / "start.json").exists()


def test_voice_names_its_service_and_asks_for_the_microphone(guide, capsys):
    (run,) = guide("1", "n", "", "/voice", "1", "n", "y", keys=[KEY, "sk-test-not-real-0000"])
    assert run.voice and run.text is None and run.stt == "openai:gpt-4o-mini-transcribe"
    assert "Your voice goes to OpenAI while Freefall listens." in capsys.readouterr().out
    accepted = json.loads((guide.data / disclosure.CONSENT_FILE).read_text())["accepted"]
    assert accepted == ["OpenRouter (Anthropic model)", "voice: OpenAI"]


def test_what_the_user_named_wins(guide, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-0000000000000000")
    monkeypatch.setenv("FREEFALL_RUNS_DIR", "elsewhere")
    argv = ["--provider", "openai:my-model", "--decider", "local", "--max-turns", "3", "--display", "1"]
    (run,) = guide("", "--strange task", "y", argv=argv)
    assert (run.provider, run.decider, run.max_turns, run.display) == ("openai:my-model", "local", 3, 1)
    assert run.runs_dir == "elsewhere" and run.text == "--strange task"
    assert not (guide.data / "start.json").exists()


def test_the_demo_model_never_acts(guide):
    (run,) = guide("2", "task", "y", argv=["--provider", "fake:demo"])
    assert run.live is False


def test_the_window_hides_only_while_acting(guide, monkeypatch):
    steps = []

    class Terminal:
        show = lambda self: steps.append("show")  # noqa: E731
        hide = lambda self: steps.append("hide")  # noqa: E731

    monkeypatch.setattr("freefall.act.focus.TerminalWindow", Terminal)
    monkeypatch.setattr(start.sys, "platform", "win32")

    def fails(args):
        steps.append(("run", getattr(args, "terminal", None) is not None))
        raise SystemExit("no microphone")

    monkeypatch.setattr(cli, "cmd_run", fails)
    guide("1", "n", "", "a", "y", "/act", "live", "b", keys=[KEY])
    assert steps == [("run", False), "hide", ("run", True), "show"], "and it comes back after a failure"


def test_no_terminal_no_guide(monkeypatch, capsys):
    monkeypatch.setattr(start.sys.stdin, "isatty", lambda: False, raising=False)
    assert cli.main(["start"]) == 2
    assert "needs a terminal" in capsys.readouterr().err


# ---------------------------------------------------------------- disclosure
@pytest.mark.parametrize(
    ("kind", "spec", "who"),
    [
        ("provider", "openrouter:anthropic/claude-haiku-5.5", "OpenRouter (Anthropic model)"),
        ("provider", "openai:gpt-6-luna", "OpenAI"),
        ("provider", "ollama:qwen3-vl:4b-instruct", None),
        ("provider", "fake:demo", None),
        ("provider", "newvendor:x", "newvendor"),
        ("decider", "local", None),
        ("decider", "structured:anthropic:claude-haiku-5-5", "Anthropic"),
        ("decider", "jev:openrouter:x", "OpenRouter"),
        ("stt", "off", None),
        ("stt", "openai:gpt-4o-mini-transcribe", "OpenAI"),
    ],
)
def test_who_receives_it(kind, spec, who):
    assert recipient(kind, spec, Config()) == who


def test_a_self_hosted_server_elsewhere_is_named_by_its_address():
    cfg = Config()
    cfg.base_urls["ollama"] = "https://gpu.example.org/v1"
    assert recipient("provider", "ollama:x", cfg) == "the Ollama server at gpu.example.org"


def test_the_voice_is_a_separate_yes(tmp_path):
    cfg = Config(provider="openai:gpt-6-luna")
    assert recipients(cfg) == ["OpenAI"] and recipients(cfg, voice=True) == ["OpenAI", "voice: OpenAI"]
    answers = ["y", "n"]
    consent = Consent(tmp_path / "c.json", lambda q: answers.pop(0))
    assert consent.check(recipients(cfg)) and consent.check(recipients(cfg)), "remembered"
    assert not consent.check(recipients(cfg, voice=True))


@pytest.mark.parametrize("text", ["", "[]", '{"accepted": "OpenAI"}', '{"accepted": null}'])
def test_a_consent_file_that_cannot_be_read_asks_again(tmp_path, text):
    path = tmp_path / "c.json"
    path.write_text(text)
    assert not Consent(path, lambda q: "n").check(["OpenAI"])


def test_the_company_names_match_the_windows_client():
    rust = (ROOT / "clients/core/src/disclosure.rs").read_text(encoding="utf-8")
    body = rust[rust.index("fn company(") : rust.index("fn model_company(")]
    for arm, name in re.findall(r'((?:"[\w-]+"[\s|]*)+)=>\s*"([^"]+)"', body):
        for vendor in re.findall(r'"([\w-]+)"', arm):
            assert disclosure.COMPANY[vendor] == name, vendor
    body = rust[rust.index("fn model_company(") : rust.index("fn self_hosted(")]
    for arm, name in re.findall(r'((?:"[\w-]+"[\s|]*)+)=>\s*"([^"]+)"', body):
        for prefix in re.findall(r'"([\w-]+)"', arm):
            assert disclosure.MODEL_COMPANY[prefix] == name, prefix
