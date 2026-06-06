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
    def auto_retry_attempts(self) -> int:
        """自动态(build/fix/review/design)遇暂时性失败时的总尝试次数(含首次)。

        C 改进：gate_missing_file / 超时 / 非零退出等暂时性失败，先自动重试，
        仅尝试都失败才转人工，免去无意义的人工“点继续”。<=1 即关闭重试。
        """
        return max(int(self.get("orchestrator.auto_retry_attempts", 2)), 1)

    @property
    def auto_retry_backoff_sec(self) -> float:
        """两次自动重试之间的退避秒数（线性 attempt 倍数）。"""
        return float(self.get("orchestrator.auto_retry_backoff_sec", 3))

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
    def archive_sync_enabled(self) -> bool:
        """B：Epic 归档后是否自动拉起 Claude 同步个人 RAG。"""
        return bool(self.get("archive_sync.enabled", True))

    @property
    def archive_sync_timeout(self) -> int:
        return int(self.get("archive_sync.timeout_sec", 1200))

    @property
    def archive_sync_extra_args(self) -> list[str]:
        """归档同步专属的 claude 参数；缺省回退到 agents.claude.extra_args。

        归档只是「读 SUMMARY + 写档案库 Markdown + 同步 RAG」，不需要 opus 级推理，
        可在 config 用更轻的模型（如 sonnet/haiku）显著缩短耗时。不配则沿用默认。
        """
        override = self.get("archive_sync.extra_args", None)
        if override is not None:
            return list(override)
        return self.agent_extra_args("claude")

    @property
    def log_dir(self) -> Path:
        rel = self.get("logging.dir", "logs")
        p = Path(rel)
        return p if p.is_absolute() else ROOT_DIR / p
