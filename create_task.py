"""任务脚手架：从 templates/ 创建 Epic / Task 目录与初始文件。

用法：
    python create_task.py --epic EPIC-0001 --name 用户登录 --project "E:/某项目"
    python create_task.py --epic EPIC-0001 --task TASK-0002 --project "E:/某项目"

许先生不需要手建目录；调度器是 STATUS.json 唯一写入者，本脚本只在「创建」时落初始 STATUS。
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from scheduler.config import EPICS_DIR, TEMPLATES_DIR
from scheduler import status_store, repository


def _next_task_id(epic_dir: Path) -> str:
    tasks_dir = epic_dir / "tasks"
    nums = []
    if tasks_dir.exists():
        for d in tasks_dir.iterdir():
            m = re.match(r"TASK-(\d+)", d.name)
            if m:
                nums.append(int(m.group(1)))
    return f"TASK-{(max(nums) + 1) if nums else 1:04d}"


def _find_epic_dir(epic_id: str) -> Path | None:
    for d in EPICS_DIR.iterdir() if EPICS_DIR.exists() else []:
        if d.is_dir() and d.name.upper().startswith(epic_id.upper()):
            return d
    return None


def create_epic(epic_id: str, name: str = "") -> Path:
    EPICS_DIR.mkdir(parents=True, exist_ok=True)
    existing = _find_epic_dir(epic_id)
    if existing:
        return existing
    dirname = f"{epic_id}-{name}" if name else epic_id
    epic_dir = EPICS_DIR / dirname
    (epic_dir / "tasks").mkdir(parents=True, exist_ok=True)
    tmpl = (TEMPLATES_DIR / "EPIC.template.md").read_text(encoding="utf-8")
    (epic_dir / "EPIC.md").write_text(
        tmpl.replace("EPIC-XXXX", epic_id), encoding="utf-8"
    )
    status_store.write_status(
        epic_dir / "EPIC_STATUS.json",
        {"epic_id": epic_id, "state": "epic_new"},
    )
    print(f"已创建大任务: {epic_dir}")
    return epic_dir


def create_task(epic_id: str, project_path: str, task_id: str = "", name: str = "",
                is_git_repo: bool = False, need_design: bool = False) -> Path:
    epic_dir = _find_epic_dir(epic_id) or create_epic(epic_id, name)
    task_id = task_id or _next_task_id(epic_dir)
    tdir = epic_dir / "tasks" / task_id
    tdir.mkdir(parents=True, exist_ok=True)

    tmpl = (TEMPLATES_DIR / "TASK.template.md").read_text(encoding="utf-8")
    (tdir / "TASK.md").write_text(tmpl, encoding="utf-8")

    s = status_store.new_status(task_id, epic_id=epic_id, project_path=project_path)
    s.update(
        state="new",
        is_git_repo=is_git_repo,
        need_design=need_design,
        input_files=["TASK.md", "PLAN.md"],
        output_files=["DEV_LOG.md"],
    )
    status_store.write_status(tdir / "STATUS.json", s)
    print(f"已创建子任务: {tdir}")
    print(f"请编辑 {tdir / 'TASK.md'} 填写目标/范围/验收标准，再启动调度器。")
    print("提示：批量建任务建议用 import_plan.py 从 计划.md 导入（带 reviewers/设计开关）。")
    return tdir


def main(argv=None):
    p = argparse.ArgumentParser(description="云小绘调度器 任务脚手架（单任务快捷；批量用 import_plan.py）")
    p.add_argument("--epic", required=True, help="大任务 ID，如 EPIC-0001")
    p.add_argument("--name", default="", help="大任务中文名（首次创建大任务时用）")
    p.add_argument("--task", default="", help="子任务 ID，省略则自动递增")
    p.add_argument("--project", default="", help="目标项目路径（子任务必填）")
    p.add_argument("--git", action="store_true", help="目标是 git 仓库")
    p.add_argument("--need-design", action="store_true", help="走可选设计稿阶段")
    p.add_argument("--epic-only", action="store_true", help="只建大任务，不建子任务")
    args = p.parse_args(argv)

    if args.epic_only:
        create_epic(args.epic, args.name)
    else:
        if not args.project:
            p.error("创建子任务需要 --project 指定目标项目路径")
        create_task(args.epic, args.project, args.task, args.name,
                    is_git_repo=args.git, need_design=args.need_design)


if __name__ == "__main__":
    main()
