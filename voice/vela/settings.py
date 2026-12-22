"""Nonsecret configuration and per-user credential access."""

import os
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

MODEL = "gpt-realtime-2.1-mini"
SPEECH_MODEL = "eleven_v4_turbo"
CREDENTIALS = ("OPENAI_API_KEY", "ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID")


def directory():
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "NOCA-Vela"
    return Path.home() / ".local" / "share" / "noca-vela"


def credential(name):
    if os.getenv(name):
        return os.environ[name].strip()
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        return WinVaultKeyring().get_password("NOCA-Vela", name) or ""
    return ""


def save_credentials(values):
    from keyring.backends.Windows import WinVaultKeyring

    store = WinVaultKeyring()
    for name, value in values.items():
        if name in CREDENTIALS and value.strip():
            store.set_password("NOCA-Vela", name, value.strip())


@dataclass(frozen=True)
class Settings:
    mode: str = "elevenlabs"
    native_voice: str = "marin"
    idle_seconds: int = 15
    monthly_usd: float = 30.0
    enabled: bool = False
    backend: str = "native"
    reasoning: str = "router"
    sandbox: str = "vela-demo"
    target: str = "demo-desktop"
    distro: str = "Ubuntu" if sys.platform == "win32" else ""
    executable: str = "/usr/local/bin/noca" if sys.platform == "win32" else "noca"

    @property
    def lite(self):
        # Older releases called the Lite backend "chatgpt".
        return self.backend in ("lite", "chatgpt")

    @property
    def uses_plan(self):
        return self.enabled and (self.lite or self.reasoning == "chatgpt")

    @classmethod
    def load(cls, root):
        path = root / "config.toml"
        if not path.exists():
            return cls()
        with path.open("rb") as stream:
            doc = tomllib.load(stream)
        voice, noca = doc.get("voice", {}), doc.get("noca", {})
        if (
            doc.keys() - {"voice", "noca"}
            or voice.keys() - {"mode", "native_voice", "idle_seconds", "monthly_usd"}
            or noca.keys()
            - {"enabled", "backend", "reasoning", "sandbox", "target", "distro", "executable"}
        ):
            raise ValueError("Unknown setting")
        s = cls(**voice, **noca)
        if (
            s.mode not in ("elevenlabs", "openai")
            or s.backend not in ("native", "lite", "chatgpt")
            or s.reasoning not in ("router", "chatgpt")
            or type(s.enabled) is not bool
            or type(s.idle_seconds) is not int
            or not 5 <= s.idle_seconds <= 120
            or type(s.monthly_usd) not in (int, float)
            or not 0 < s.monthly_usd <= 1000
            or any(
                not isinstance(v, str) or not v
                for v in (s.native_voice, s.target, s.executable, s.sandbox)
            )
            or not isinstance(s.distro, str)
            or (
                sys.platform == "win32"
                and s.enabled
                and (not s.distro or not s.executable.startswith("/"))
            )
        ):
            raise ValueError("Invalid voice or target setting")
        return s
