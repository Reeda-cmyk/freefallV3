"""Who receives the screen, and the user's yes before the first frame.

The same rule, names and file as the Windows and Linux clients
(clients/core/src/disclosure.rs and consent.rs): offline checks and servers
on this computer send nothing; a self-hosted server elsewhere is named by its
address; a vendor this list does not know is named by its own id. The yes is
kept per recipient in ~/.freefall/client-consent.json, so a new company (another
model, a hosted safety check) asks again. The voice asks separately: accepting
a company for the screen is not accepting it for the microphone.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from ..config import Config, split_spec
from .egress import SELF_HOSTED, is_local, stt_is_local

CONSENT_FILE = "client-consent.json"
VOICE = "voice: "  # prefix of an accepted speech-to-text recipient

_COMPANIES = {
    "OpenRouter": ("openrouter",),
    "OpenAI": (
        "openai",
        "openai-responses",
        "openai-realtime",
        "realtime",
        "openai-decisions",
        "decisions",
        "chatgpt",
        "codex",
    ),
    "Anthropic": ("anthropic", "claude"),
    "Google": ("gemini", "google", "gemini-live", "gemini-computer-use", "gemini-decision", "gemini-duplex"),
    "DeepSeek": ("deepseek",),
    "Alibaba Cloud": ("dashscope", "qwen", "qwen-omni"),
    "Vercel": ("vercel",),
    "Groq": ("groq",),
    "TypeSafe": ("jev", "typesafe"),
}
COMPANY = {vendor: name for name, vendors in _COMPANIES.items() for vendor in vendors}
# The company behind a routed model id (`google/gemini-3.1-flash-lite`).
MODEL_COMPANY = {
    "google": "Google",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "meta-llama": "Meta",
    "meta": "Meta",
    "mistralai": "Mistral",
    "mistral": "Mistral",
    "qwen": "Alibaba Cloud",
    "x-ai": "xAI",
    "xai": "xAI",
    "deepseek": "DeepSeek",
    "moonshotai": "Moonshot AI",
    "z-ai": "Zhipu AI",
    "amazon": "Amazon",
    "microsoft": "Microsoft",
    "cohere": "Cohere",
}
_SELF_HOSTED_NAMES = {
    "ollama": "Ollama",
    "lmstudio": "LM Studio",
    "vllm": "vLLM",
    "nemotron": "Nemotron",
    "openai-compatible": "OpenAI-compatible",
}


def recipient(kind: str, spec: str, cfg: Config) -> str | None:
    """Who `spec` sends data to; None when it stays on this computer.
    `kind`: provider, decider or stt."""
    if stt_is_local(spec, cfg) if kind == "stt" else is_local(kind, spec, cfg):
        return None
    vendor, rest = split_spec(spec)
    if vendor == "structured":
        return recipient("provider", rest, cfg)
    if vendor in ("jev", "typesafe") and rest.lower().startswith("openrouter:"):
        return "OpenRouter"
    if vendor in SELF_HOSTED:
        name = _SELF_HOSTED_NAMES.get(vendor, vendor)
        host = urlsplit(cfg.base_url_unchecked(vendor)).hostname
        return f"the {name} server at {host}" if host else f"the {name} server set in your config"
    company = COMPANY.get(vendor)
    if company is None:
        return vendor or "an unknown service"
    routed = MODEL_COMPANY.get(rest.split("/", 1)[0].lower()) if "/" in rest else None
    return f"{company} ({routed} model)" if routed and routed != company else company


def recipients(cfg: Config, voice: bool = False) -> list[str]:
    """Everyone who gets the screen and text, then (with `voice`) who gets
    the voice, each named once. Empty: nothing leaves this computer."""
    names = [recipient("provider", cfg.provider, cfg), recipient("decider", cfg.decider, cfg)]
    if voice and (stt := recipient("stt", cfg.stt, cfg)):
        names.append(VOICE + stt)
    return list(dict.fromkeys(n for n in names if n))


def _whom(names: list[str]) -> str:
    screen = [n for n in names if not n.startswith(VOICE)]
    voice = [n.removeprefix(VOICE) for n in names if n.startswith(VOICE)]
    text = f"Your screen and the text you type go to {', '.join(screen)} while a task runs." if screen else ""
    if voice:
        text += f"{' ' if text else ''}Your voice goes to {', '.join(voice)} while Freefall listens."
    return text or "Your screen goes to the model on this computer; no hosted service gets it."


class Consent:
    """Asks once per recipient. `ask`: shows the question, returns the
    answer. Only a typed yes is one."""

    def __init__(self, path: Path, ask: Callable[[str], str]):
        self.path, self.ask = path, ask

    def accepted(self) -> set[str] | None:
        """The recipients accepted so far; None before the first yes. A file
        that cannot be read asks again."""
        try:
            names = json.loads(self.path.read_text(encoding="utf-8"))["accepted"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return {n for n in names if isinstance(n, str)} if isinstance(names, list) else None

    def check(self, names: list[str]) -> bool:
        before = self.accepted()
        new = [n for n in names if before is None or n not in before]
        if before is not None and not new:
            return True
        print(_whom(names))
        if before and new:
            print(f"New since you last said yes: {', '.join(new)}.")
        if sys.platform == "win32":
            print("Password manager windows are blacked out. Close anything else you do not want to share.")
        question = "Go ahead" if names else "Let it see your screen"
        if self.ask(f"{question}? [y/N] ").strip().lower() not in {"y", "yes"}:
            return False
        self._remember((before or set()) | set(names))
        return True

    def _remember(self, names: set[str]) -> None:
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"accepted": sorted(names)}, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:  # said yes, only not remembered: asked again next time
            print(f"note: could not keep your answer in {self.path}: {exc.strerror}")
