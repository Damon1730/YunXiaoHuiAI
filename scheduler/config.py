"""配置加载：读取 config.yaml，提供带默认值的访问。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

# 项目根目录 = 本文件的上两级 (scheduler/config.py -> 项目根)
ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.yaml"
ENV_PATH = ROOT_DIR / ".env"

EPICS_DIR = ROOT_DIR / "epics"
TEMPLATES_DIR = ROOT_DIR / "templates"
LOGS_DIR = ROOT_DIR / "logs"


def _load_dotenv(path: Path) -> dict[str, str]:
    """极简 .env 解析：KEY=VALUE 一行一对，# 注释与空行跳过。

    不引第三方依赖。值不去引号外的转义，按字面读取（够用：我们只放 URL 和 token）。
    缺文件返回空 dict（不报错：允许靠系统环境变量兜底）。
    """
    result: dict[str, str] = {}
    if not path.exists():
        return result
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                result[key] = val
    return result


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
    def agent_watchdog_grace_sec(self) -> int:
        """D3 看门狗宽限：communicate(timeout) 之外再等这么久仍未返回则强杀进程树。

        根因：子进程被外部杀掉时 communicate 的 timeout 不可靠（管道仍开、永不返回），
        独立 wall-clock 看门狗到 timeout + 本宽限就强杀，保证主循环必脱身（本次假死 8 分钟）。
        """
        return int(self.get("orchestrator.agent_watchdog_grace_sec", 30))

    def claude_env(self) -> dict[str, str]:
        """拉起 claude 子进程时要强制注入/覆盖的环境变量。

        根因修复：调度器可能被 Hermes 等父进程拉起，继承其注入的 ANTHROPIC_*
        （麦冬 profile 的 key），导致 claude.cmd 用错认证而 403。这里按
        config 的 agents.claude.inject_env 列表，从 .env（ENV_PATH）取值，
        返回 {VAR: VALUE}，由 agent_runner 叠加到子进程环境上，覆盖父进程同名值。

        缺失处理：列表里声明了但 .env 没给值的变量跳过（不注入空串，避免把
        合法的继承值清成空导致更难排查）。.env 不存在则返回空 dict。
        """
        names = self.get("agents.claude.inject_env", []) or []
        if not names:
            return {}
        dotenv = _load_dotenv(ENV_PATH)
        overlay: dict[str, str] = {}
        for name in names:
            val = dotenv.get(name)
            if val:
                overlay[name] = val
        return overlay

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
