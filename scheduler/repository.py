"""任务仓库：发现 epics/ 下的大任务与子任务，提供路径与扫描。

目录结构（A4 + E8.4 定稿）：
  epics/EPIC-xxxx-名/
    EPIC.md / EPIC_STATUS.json / SUMMARY.md / PLAN.md
    tasks/TASK-xxxx/
      TASK.md / PLAN.md / STATUS.json / DEV_LOG.md
      design/round-NNN/DESIGN.md , DESIGN_FEEDBACK.md
      reviews/round-NNN/CODEX_REVIEW.md , HERMES_REVIEW.md
      fixes/round-NNN/FIX_LOG.md
      human/round-NNN/人工意见.md

唯一定位（E8.3 / 补 C2.3）：task_key = epic_id + "/" + task_id。
禁止只用 TASK-0001 查找任务（多 Epic 同名会改错任务）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from scheduler.config import EPICS_DIR
from scheduler import status_store


def make_task_key(epic_id: str, task_id: str) -> str:
    """全系统统一的任务唯一键（E8.3）。"""
    return f"{epic_id}/{task_id}"


def _round_tag(n: int) -> str:
    """轮次目录后缀：round-001 / round-012。round<=0 视为 round-001。"""
    return f"round-{max(1, int(n)):03d}"


@dataclass
class TaskRef:
    task_id: str
    epic_id: str
    dir: Path

    @property
    def task_key(self) -> str:
        return make_task_key(self.epic_id, self.task_id)

    @property
    def status_path(self) -> Path:
        return self.dir / "STATUS.json"

    def product_path(self, filename: str) -> Path:
        """任务根目录下的产物（TASK.md / PLAN.md / DEV_LOG.md 等）。"""
        return self.dir / filename

    def read_status(self) -> dict:
        return status_store.read_status(self.status_path)

    # ── E8.4 轮次产物路径 ──────────────────────────────
    def design_dir(self, round_n: int) -> Path:
        return self.dir / "design" / _round_tag(round_n)

    def review_dir(self, round_n: int) -> Path:
        return self.dir / "reviews" / _round_tag(round_n)

    def fix_dir(self, round_n: int) -> Path:
        return self.dir / "fixes" / _round_tag(round_n)

    def human_dir(self, round_n: int) -> Path:
        return self.dir / "human" / _round_tag(round_n)


@dataclass
class EpicRef:
    epic_id: str
    dir: Path

    @property
    def status_path(self) -> Path:
        return self.dir / "EPIC_STATUS.json"

    @property
    def tasks_dir(self) -> Path:
        return self.dir / "tasks"

    @property
    def summary_path(self) -> Path:
        return self.dir / "SUMMARY.md"

    @property
    def plan_path(self) -> Path:
        return self.dir / "PLAN.md"


def _epic_id_from_dirname(name: str) -> str:
    """目录名形如 EPIC-0001-示例 -> 提取 EPIC-0001。"""
    parts = name.split("-")
    if len(parts) >= 2 and parts[0] == "EPIC":
        return f"{parts[0]}-{parts[1]}"
    return name


def list_epics(epics_dir: Path | None = None) -> list[EpicRef]:
    epics_dir = epics_dir or EPICS_DIR
    if not epics_dir.exists():
        return []
    epics = []
    for d in sorted(epics_dir.iterdir()):
        if d.is_dir() and d.name.upper().startswith("EPIC-"):
            epics.append(EpicRef(_epic_id_from_dirname(d.name), d))
    return epics


def list_tasks(epic: EpicRef) -> list[TaskRef]:
    if not epic.tasks_dir.exists():
        return []
    tasks = []
    for d in sorted(epic.tasks_dir.iterdir()):
        if d.is_dir() and d.name.upper().startswith("TASK-") and (d / "STATUS.json").exists():
            tasks.append(TaskRef(d.name, epic.epic_id, d))
    return tasks


def all_tasks(epics_dir: Path | None = None) -> list[TaskRef]:
    """扁平列出所有子任务，按 task_key 排序（调度器轮询用）。"""
    tasks: list[TaskRef] = []
    for epic in list_epics(epics_dir):
        tasks.extend(list_tasks(epic))
    tasks.sort(key=lambda t: t.task_key)
    return tasks


def find_task(
    epic_id: str, task_id: str, epics_dir: Path | None = None
) -> Optional[TaskRef]:
    """按 epic_id + task_id 双字段唯一定位（E8.3，禁止只凭 task_id）。"""
    for t in all_tasks(epics_dir):
        if t.epic_id == epic_id and t.task_id == task_id:
            return t
    return None


def find_task_by_key(task_key: str, epics_dir: Path | None = None) -> Optional[TaskRef]:
    """按 'EPIC-0001/TASK-0001' 形式的 task_key 定位（控制台表单/URL 用）。"""
    epic_id, _, task_id = task_key.partition("/")
    if not task_id:
        return None
    return find_task(epic_id, task_id, epics_dir)


def find_epic(epic_id: str, epics_dir: Path | None = None) -> Optional[EpicRef]:
    for e in list_epics(epics_dir):
        if e.epic_id == epic_id:
            return e
    return None
