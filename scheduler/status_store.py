"""STATUS.json 读写：原子写（临时文件 + rename），调度器是唯一写入者。

依据：
- A10.1 STATUS.json 只由调度器写，Agent / 许先生都不碰。
- A5 字段定稿（含护栏字段 locked_by / updated_at / version / error）。
- A7 原子写文件（写临时文件再重命名，防冲突）。
- E8.4 轮次产物隔离：design_round / review_round / fix_round。
- E8.1 计划字段：is_git_repo / need_design / reviewers。
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

# A5 + E8 STATUS.json 字段定稿。version 乐观锁 A10.1 定为保留字段、不实现逻辑。
DEFAULT_STATUS: dict[str, Any] = {
    "task_id": "",
    "epic_id": "",
    "project_path": "",
    "state": "new",
    "assignee": None,
    "next_action": None,
    "input_files": [],
    "output_files": [],
    "requires_human": False,
    "max_fix_rounds": 2,
    "current_fix_round": 0,        # 兼容字段；V0.2 以 fix_round 为准
    "locked_by": None,
    "updated_at": "",
    "version": 1,
    "error": None,
    # ── E8.1 计划声明字段 ──────────────────────────────
    "is_git_repo": False,         # 目标是否 git 仓库，决定 review 模式 / prompt 措辞
    "need_design": False,         # 是否走可选设计稿阶段
    "reviewers": ["codex", "hermes"],  # 参与双 review 的 Agent
    # ── E8.4 轮次隔离 ──────────────────────────────────
    "design_round": 0,
    "review_round": 0,
    "fix_round": 0,
    # ── D5 真进行态执行元数据（许先生 2026-06-07 拍板）──────────
    # 进入 building/designing/reviewing/fixing 时由 engine 写入，Agent 返回后清回 None。
    # 重启时据 active_pid 是否存活判定僵尸进行态、回落前驱重跑（配合 D2 单实例锁 + D7）。
    "started_at": None,        # 本次进行态开始时间（人类可读）
    "active_pid": None,        # 驱动本次执行的调度器进程 PID
    "active_run_id": None,     # 本次执行唯一标识（进行态-时间戳-pid）
    # ── 留痕：每轮 review 的 verdict（供 SUMMARY / 控制台展示）──
    # 形如 [{"round": 1, "codex": "reject", "hermes": "pass"}, ...]
    "review_history": [],
    # ── 提问旁路（与状态正交，人工节点答疑）──────────────
    # pending_question: {"text":..,"asked_at":..} 待答；引擎答完置 None。
    # last_qa: 最近一次问答留痕，供控制台直接展示。
    "pending_question": None,
    "last_qa": None,
    # ── B：Epic 归档后个人 RAG 同步状态（仅 EPIC_STATUS.json 用，task 上恒 None）──
    # rag_sync_state: None/未触发 · syncing/后台同步中 · done/已同步 · error/失败
    "rag_sync_state": None,
    "rag_synced_at": None,
    "rag_sync_error": None,
}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def read_status(status_path: Path) -> dict[str, Any]:
    """读取 STATUS.json；缺字段用默认值补齐，保证后续逻辑字段齐全。"""
    with open(status_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    # 深拷贝默认值，避免缺字段时多个 status 共享同一可变列表（review_history 等被 append 污染）
    merged = copy.deepcopy(DEFAULT_STATUS)
    merged.update(data)
    return merged


def write_status(status_path: Path, status: dict[str, Any]) -> dict[str, Any]:
    """原子写 STATUS.json：先写同目录临时文件，fsync 后 os.replace 重命名。

    os.replace 在 Windows / POSIX 上均为原子操作，避免读到半截 JSON。
    每次写入自动刷新 updated_at。
    """
    status = dict(status)
    status["updated_at"] = _now_iso()

    status_path.parent.mkdir(parents=True, exist_ok=True)
    # 临时文件放在同目录，确保 os.replace 是同卷原子重命名
    fd, tmp_name = tempfile.mkstemp(
        dir=str(status_path.parent), prefix=".status_", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(status, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, status_path)
    except BaseException:
        # 失败时清理临时文件，不留垃圾
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return status


def new_status(
    task_id: str,
    epic_id: str = "",
    project_path: str = "",
    **overrides: Any,
) -> dict[str, Any]:
    """构造一份新的 STATUS（不落盘），供创建任务时使用。"""
    status = copy.deepcopy(DEFAULT_STATUS)
    status.update(
        task_id=task_id,
        epic_id=epic_id,
        project_path=project_path,
    )
    status.update(overrides)
    return status


def update_status(status_path: Path, **fields: Any) -> dict[str, Any]:
    """读 -> 改指定字段 -> 原子写回。调度器变更状态的统一入口。"""
    status = read_status(status_path)
    status.update(fields)
    return write_status(status_path, status)
