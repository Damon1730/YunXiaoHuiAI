"""配置加载：读取 config.yaml，提供带默认值的访问。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

# 项目根目录 = 本文件的上两级 (scheduler/config.py -> 项目根)
ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.yaml"

EPICS_DIR = ROOT_DIR / "epics"
TEMPLATES_DIR = ROOT_DIR / "templates"
LOGS_DIR = ROOT_DIR / "logs"


class Config:
    """对 config.yaml 的薄封装，支持点号路径访问与默认值。"""

    def __init__(self, data: dict[str, Any], path: Path):
        self._data = data
        self.path = path

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or CONFIG_PATH
        if not path.exists():
            raise FileNotFoundError(f"配置文件不存在: {path}")
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return cls(data, path)

    def get(self, dotted_key: str, default: Any = None) -> Any:
        """按 'agents.claude.exec' 形式取值，缺失返回 default。"""
        node: Any = self._data
        for part in dotted_key.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return default
        return node

    @property
    def raw(self) -> dict[str, Any]:
        return self._data

    # ── 常用快捷访问 ──────────────────────────────────
    @property
    def poll_interval_sec(self) -> float:
        return float(self.get("orchestrator.poll_interval_sec", 3))

    @property
    def max_fix_rounds_default(self) -> int:
        return int(self.get("orchestrator.max_fix_rounds_default", 2))

    @property
    def console_host(self) -> str:
        return str(self.get("console.host", "127.0.0.1"))

    @property
    def console_port(self) -> int:
        return int(self.get("console.port", 18790))

    @property
    def auto_open_browser(self) -> bool:
        return bool(self.get("console.auto_open_browser", True))

    def agent_exec(self, agent: str) -> str:
        exec_path = self.get(f"agents.{agent}.exec")
        if not exec_path:
            raise KeyError(f"config.yaml 缺少 agents.{agent}.exec")
        return str(exec_path)

    def agent_extra_args(self, agent: str) -> list[str]:
        return list(self.get(f"agents.{agent}.extra_args", []) or [])

    def agent_timeout(self, agent: str) -> int:
        return int(self.get(f"agents.{agent}.timeout_sec", 600))

    @property
    def log_level(self) -> str:
        return str(self.get("logging.level", "INFO")).upper()

    @property
    def log_dir(self) -> Path:
        rel = self.get("logging.dir", "logs")
        p = Path(rel)
        return p if p.is_absolute() else ROOT_DIR / p
