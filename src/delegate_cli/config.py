"""設定の読み込み。組み込みの既定値に、ユーザーの config.toml を重ねる。"""

from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path
from typing import Any

READ = "read"
EDIT = "edit"
GITHUB = "github"  # ローカルのファイルには触れず、GitHub の読み取りだけを行う
# 編集と同じ権限で書かせ、delegate がテストを回して結果を差し戻す反復を行う
IMPLEMENT = "implement"

DEFAULTS: dict[str, Any] = {
    "guard": {
        # この配下では一切実行しない(秘匿情報を含むリポジトリなど)
        "deny_paths": [],
        # 作業ディレクトリ内にこれらがあれば実行を拒否する
        "secret_globs": [
            ".env",
            ".env.*",
            "*.pem",
            "*.key",
            "*.p12",
            "id_rsa*",
            "id_ed25519*",
            "credentials*.json",
            "service-account*.json",
            "*.keystore",
            "*.jks",
        ],
        # .env.example のような見本ファイルは対象外にする
        "secret_ignore_globs": ["*.example", "*.sample", "*.template", "*.dist"],
        # 秘匿ファイルの扱いを委任先ごとに決める: allow(読ませる)/ mask(そのファイルだけ読ませない)/ refuse(委任しない)
        "secret_policy": {"agy": "mask", "copilot": "mask"},
        # ファイル名だけでなく中身(トークンや秘密鍵の形)でも判定する
        "scan_content": True,
        "max_file_bytes": 262144,
        # mask は全ファイルを調べ切れたときだけ使う。上限に当たったら委任しない
        "scan_depth": 12,
        "max_scan_files": 20000,
        "skip_dirs": [".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".gradle"],
    },
    "backends": {
        "agy": {"command": "agy", "timeout": 600},
        "copilot": {"command": "copilot", "timeout": 600},
    },
    "tasks": {
        "survey": {
            "backend": "agy",
            "fallback": "copilot",
            "mode": READ,
            # 作業ディレクトリのファイル一覧をプロンプトに添える
            "list_files": True,
            # 2026-11-24 の比較(tokenguard README)では Argon medium が下調べの設問 21/21・引用の検証 16/16。
            # 2026-12-01 に Argon が agy の一覧から消えたため、Neon medium に替えた(12-02 の再測定で下調べ 21/21 ×2)。Carbon は遅く高いので使わない
            "model": "gemini-4-neon-medium",
            "preamble": "Read-only investigation. Do not modify any file. "
            "Answer with the conclusion first, concisely, citing file paths. "
            "Reply in the language of the request.",
        },
        "summarize": {
            "backend": "agy",
            "fallback": "copilot",
            "mode": READ,
            "model": "gemini-4-hydrogen-low",
            "preamble": "Read-only. Summarize the given files. Do not modify any file. "
            "Reply in the language of the request.",
        },
        "ask": {
            "backend": "agy",
            "fallback": "copilot",
            "mode": READ,
            "model": "gemini-4-neon-medium",
            "preamble": "Answer the question concisely. Do not modify any file. "
            "Reply in the language of the request.",
        },
        "gh": {
            "backend": "copilot",
            "fallback": "",
            "mode": GITHUB,
            "model": "",
            "preamble": "Read-only GitHub task. Never create, edit, close, merge or comment on anything. "
            "Reply in the language of the request.",
        },
        "edit": {
            # 2026-11-26: 使用量を分散するため agy を先にする。2026-11-24 の比較(tokenguard README)で
            # hydrogen-high は 94/95 で速い。書き込みは作業ディレクトリの中だけ(backends.agy_edit_settings)
            "backend": "agy",
            "fallback": "copilot",
            "mode": EDIT,
            "model": "gemini-4-hydrogen-high",
            # agy に許すコマンド(語の前方一致)。テストの実行は入れない理由は backends.AGY_EDIT_COMMANDS
            "agy_commands": ["ruff check", "ruff format --check", "pyright", "git diff", "git status"],
            "preamble": "Make only the requested change, nothing else. Do not commit, push or run "
            "destructive commands. Reply in the language of the request with a short summary.",
        },
        "implement": {
            # agy は編集後にターンが終わらず print timeout まで止まった(2026-11-21、agy 1.5)ので copilot に固定する
            "backend": "copilot",
            "fallback": "",
            "mode": IMPLEMENT,
            "model": "",
            # テストを回して差し戻す最大回数(初回の実装を含む)
            "rounds": 3,
            "test_timeout": 600,
            "preamble": "Implement the specification below in this repository. Change only what the "
            "specification requires: no unrelated refactoring, no empty or placeholder comments, no unused "
            "code. Keep the existing style. You cannot run commands; the caller runs the tests and sends "
            "you the failures. Do not edit tests unless the specification asks for it. "
            "Reply in the language of the specification with a short summary.",
        },
    },
}


def config_path() -> Path:
    env = os.environ.get("DELEGATE_CONFIG")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return Path(base).expanduser() / "delegate" / "config.toml"


def log_path() -> Path:
    env = os.environ.get("DELEGATE_LOG")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "delegate" / "log.jsonl"


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class ConfigError(Exception):
    pass


def load(path: Path | None = None) -> dict[str, Any]:
    path = path or config_path()
    cfg = copy.deepcopy(DEFAULTS)
    if path.exists():
        try:
            with path.open("rb") as f:
                cfg = _merge(cfg, tomllib.load(f))
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{path}: {e}") from e
    _validate(cfg)
    return cfg


def _validate(cfg: dict[str, Any]) -> None:
    backends = cfg["backends"]
    for name, t in cfg["tasks"].items():
        if not t.get("backend"):
            raise ConfigError(f"tasks.{name}.backend is required")
        for key in ("backend", "fallback"):
            b = t.get(key, "")
            if b and b not in backends:
                raise ConfigError(f"tasks.{name}.{key}: unknown backend {b!r}")
        if t.get("mode", READ) not in (READ, EDIT, GITHUB, IMPLEMENT):
            raise ConfigError(f"tasks.{name}.mode must be 'read', 'edit', 'github' or 'implement'")
