from __future__ import annotations

import base64
import ctypes
import json
import os
import secrets
from ctypes import wintypes
from pathlib import Path


APP_NAME = "PaperRAG"


def config_dir() -> Path:
    override = os.getenv("PAPER_RAG_CONFIG_DIR")
    if override:
        return Path(override).resolve()
    root = Path(os.getenv("APPDATA", Path.home() / "AppData" / "Roaming"))
    return root / APP_NAME


def runtime_dir() -> Path:
    override = os.getenv("PAPER_RAG_DATA_DIR")
    if override:
        return Path(override).resolve()
    root = Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return root / APP_NAME


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _blob(data: bytes) -> tuple[DATA_BLOB, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data)
    blob = DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    return blob, buffer


def protect_secret(value: str) -> str:
    if os.name != "nt":
        return base64.b64encode(value.encode()).decode()
    source, source_buffer = _blob(value.encode("utf-8"))
    output = DATA_BLOB()
    description = "PaperRAG upstream model API key"
    success = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(source), description, None, None, None, 0, ctypes.byref(output)
    )
    if not success:
        raise ctypes.WinError()
    try:
        encrypted = ctypes.string_at(output.pbData, output.cbData)
        return base64.b64encode(encrypted).decode("ascii")
    finally:
        ctypes.windll.kernel32.LocalFree(output.pbData)
        del source_buffer


def unprotect_secret(value: str) -> str:
    encrypted = base64.b64decode(value)
    if os.name != "nt":
        return encrypted.decode()
    source, source_buffer = _blob(encrypted)
    output = DATA_BLOB()
    success = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(source), None, None, None, None, 0, ctypes.byref(output)
    )
    if not success:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(output.pbData, output.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(output.pbData)
        del source_buffer


class ConfigStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or config_dir()
        self.config_path = self.root / "config.json"
        self.secret_path = self.root / "secret.dat"

    def load(self) -> dict[str, object]:
        if not self.config_path.exists():
            return {}
        try:
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def load_api_key(self) -> str:
        if not self.secret_path.exists():
            return ""
        try:
            return unprotect_secret(self.secret_path.read_text(encoding="ascii"))
        except (OSError, ValueError):
            return ""

    def save(
        self,
        libraries: list[dict[str, str]],
        api_key: str,
        chatbox_install_dir: str = "",
        api_provider: str = "DeepSeek",
        api_base_url: str = "https://api.deepseek.com",
        api_model: str = "deepseek-v4-flash",
    ) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        current = self.load()
        local_token = current.get("local_api_token") or secrets.token_urlsafe(24)
        paper_dirs = [Path(item["path"]).resolve() for item in libraries]
        public = {
            "paper_dir": str(paper_dirs[0].resolve()),
            "paper_dirs": [str(path.resolve()) for path in paper_dirs],
            "libraries": libraries,
            "local_api_token": local_token,
            "chatbox_install_dir": chatbox_install_dir,
            "api_provider": api_provider,
            "api_base_url": api_base_url,
            "api_model": api_model,
        }
        self.config_path.write_text(
            json.dumps(public, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self.secret_path.write_text(protect_secret(api_key), encoding="ascii")
        return local_token


store = ConfigStore()
