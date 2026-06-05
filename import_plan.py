"""计划导入器（E8.1 / E8.2）：解析 计划.md 的 YAML frontmatter，建 Epic / Task。

用法：
    python import_plan.py --plan 计划.md
    python import_plan.py --plan 计划.md --update-plan-only

规则（E8.2 定死）：
- 已存在同名 epic_id/task_id -> 报错不覆盖（除非 --update-plan-only）。
- --update-plan-only：仅更新任务目录里的 PLAN.md，不碰运行中 STATUS.json、不重置状态机。
- 只创建 Epic / Task / 初始 STATUS / PLAN.md，不自动启动调度器。

计划格式（E8.1）：Markdown + YAML frontmatter（--- 包裹），只解析 frontmatter。
必填字段：epic_id, epic_title, tasks[].{task_id,title,project_path,is_git_repo,
need_design,reviewers,max_fix_rounds,acceptance}。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from scheduler.config import EPICS_DIR, TEMPLATES_DIR
from scheduler import status_store, repository
# V0.2 冻结协议：双 review 恒为 codex + hermes。判定的单一真相源在 state_machine，
# 导入校验（本文件）与 engine 运行时护栏共用它，避免两端逻辑漂移（O3.1 教训）。
from scheduler.state_machine import reviewers_ok


class ImportError_(Exception):
    pass


_REQUIRED_TASK_FIELDS = [
    "task_id", "title", "project_path", "is_git_repo",
    "need_design", "reviewers", "max_fix_rounds", "acceptance",
]


def parse_plan(plan_path: Path) -> dict:
    """抽取并解析 计划.md 的 YAML frontmatter。"""
    if not plan_path.exists():
        raise ImportError_(f"计划文件不存在: {plan_path}")
    text = plan_path.read_text(encoding="utf-8")
    fm = _extract_frontmatter(text)
    if fm is None:
        raise ImportError_("未找到 YAML frontmatter（应以 --- 开头并以 --- 结束）")
    data = yaml.safe_load(fm) or {}
    _validate(data)
    return data


def _extract_frontmatter(text: str) -> str | None:
    """提取首个 --- ... --- 之间的 YAML（E8.1：只解析 frontmatter，不猜正文）。"""
    lines = text.splitlines()
    # 跳过开头空行
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i >= len(lines) or lines[i].strip() != "---":
        return None
    start = i + 1
    for j in range(start, len(lines)):
        if lines[j].strip() == "---":
            return "\n".join(lines[start:j])
    return None


def _validate(data: dict) -> None:
    if not data.get("epic_id"):
        raise ImportError_("计划缺少 epic_id")
    if not data.get("epic_title"):
        raise ImportError_("计划缺少 epic_title")
    tasks = data.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ImportError_("计划 tasks 必须是非空列表")
    seen = set()
    for idx, t in enumerate(tasks):
        missing = [f for f in _REQUIRED_TASK_FIELDS if f not in t]
        if missing:
            raise ImportError_(f"第 {idx + 1} 个任务缺少必填字段: {missing}")
        if t["task_id"] in seen:
            raise ImportError_(f"计划内 task_id 重复: {t['task_id']}")
        seen.add(t["task_id"])
        _validate_reviewers(idx, t.get("reviewers"))


def _validate_reviewers(idx: int, reviewers) -> None:
    """强校验 reviewers 必须等价于 [codex, hermes]（I2.1：禁止绕成单人 review；
    O3.1：禁止重复 reviewer 如 [codex,hermes,codex]）。

    顺序宽松、大小写宽松；但内容不可缺、不可多、不可重、不可空。计划层先卡死，
    engine 入口另有运行时二次护栏（双保险，共用 reviewers_ok 同一判定）。
    """
    if not isinstance(reviewers, list) or not reviewers:
        raise ImportError_(f"第 {idx + 1} 个任务 reviewers 必须是非空列表")
    if not reviewers_ok(reviewers):
        raise ImportError_(
            f"第 {idx + 1} 个任务 reviewers 必须恰为 [codex, hermes]（V0.2 双 review 协议，"
            f"不可缺/多/重），实际: {reviewers}"
        )


def _epic_dir(epic_id: str, epic_title: str) -> Path:
    """已有同名 Epic 目录则复用，否则按 EPIC-xxxx-标题 命名。"""
    existing = None
    if EPICS_DIR.exists():
        for d in EPICS_DIR.iterdir():
            if d.is_dir() and d.name.upper().startswith(epic_id.upper()):
                existing = d
                break
    if existing:
        return existing
    return EPICS_DIR / f"{epic_id}-{epic_title}"


def _render_plan_md(epic: dict, task: dict) -> str:
    """据计划字段渲染子任务 PLAN.md（事实源之一）。"""
    tmpl_path = TEMPLATES_DIR / "PLAN.template.md"
    acceptance = "\n".join(f"- {a}" for a in task.get("acceptance", []))
    fields = dict(
        epic_id=epic["epic_id"],
        epic_title=epic["epic_title"],
        task_id=task["task_id"],
        title=task["title"],
        project_path=task["project_path"],
        is_git_repo=task["is_git_repo"],
        need_design=task["need_design"],
        reviewers=", ".join(task.get("reviewers", [])),
        max_fix_rounds=task["max_fix_rounds"],
        acceptance=acceptance,
    )
    if tmpl_path.exists():
        return tmpl_path.read_text(encoding="utf-8").format(**fields)
    return (
        f"# {fields['task_id']} — {fields['title']}\n\n"
        f"所属 Epic：{fields['epic_id']} {fields['epic_title']}\n"
        f"目标项目：{fields['project_path']}（git={fields['is_git_repo']}）\n"
        f"设计阶段：{fields['need_design']} · reviewers：{fields['reviewers']} · "
        f"max_fix_rounds：{fields['max_fix_rounds']}\n\n"
        f"## 验收标准\n{acceptance}\n"
    )


def import_plan(plan_path: Path, update_plan_only: bool = False) -> list[str]:
    """导入计划，返回处理过的 task_key 列表。"""
    data = parse_plan(plan_path)
    epic_id = data["epic_id"]
    epic_dir = _epic_dir(epic_id, data["epic_title"])
    tasks_dir = epic_dir / "tasks"

    if update_plan_only:
        # O3.2：update-only 是「只更新已存在任务的 PLAN.md」，绝不能有建新东西的副作用。
        # 先逐 task 校验 STATUS.json 全部存在，任一缺失立即报错——在创建任何
        # Epic 目录 / tasks 目录 / EPIC_STATUS.json 之前，保证失败操作零副作用。
        for task in data["tasks"]:
            sp = tasks_dir / task["task_id"] / "STATUS.json"
            if not sp.exists():
                raise ImportError_(
                    f"任务不存在，不能 --update-plan-only: "
                    f"{repository.make_task_key(epic_id, task['task_id'])}"
                    f"（请先正常导入创建 STATUS.json，再用 --update-plan-only 更新计划）"
                )
    else:
        # 正常导入才创建 Epic 级文件与 tasks 目录
        tasks_dir.mkdir(parents=True, exist_ok=True)
        if not (epic_dir / "EPIC.md").exists():
            _write_epic_md(epic_dir, data)
        if not (epic_dir / "EPIC_STATUS.json").exists():
            status_store.write_status(
                epic_dir / "EPIC_STATUS.json",
                {"epic_id": epic_id, "state": "epic_new"},
            )

    processed: list[str] = []
    for task in data["tasks"]:
        task_id = task["task_id"]
        tdir = tasks_dir / task_id
        status_path = tdir / "STATUS.json"
        plan_md = tdir / "PLAN.md"
        task_key = repository.make_task_key(epic_id, task_id)

        if update_plan_only:
            # 仅更新 PLAN.md，不碰 STATUS（E8.2：不得覆盖运行中状态机）。
            # 目标任务存在性已在上方统一预校验，这里直接写。
            plan_md.write_text(_render_plan_md(data, task), encoding="utf-8")
            print(f"[update-plan-only] 已更新 {task_key} 的 PLAN.md")
            processed.append(task_key)
            continue

        if status_path.exists():
            raise ImportError_(
                f"任务已存在，拒绝覆盖: {task_key}（如只更新计划请加 --update-plan-only）"
            )

        tdir.mkdir(parents=True, exist_ok=True)
        plan_md.write_text(_render_plan_md(data, task), encoding="utf-8")
        # TASK.md：复用模板占位，供人工补充（验收标准已在 PLAN.md）
        tmpl = TEMPLATES_DIR / "TASK.template.md"
        if tmpl.exists():
            (tdir / "TASK.md").write_text(tmpl.read_text(encoding="utf-8"), encoding="utf-8")

        s = status_store.new_status(
            task_id, epic_id=epic_id, project_path=task["project_path"],
            state="new",
            is_git_repo=bool(task["is_git_repo"]),
            need_design=bool(task["need_design"]),
            reviewers=list(task["reviewers"]),
            max_fix_rounds=int(task["max_fix_rounds"]),
            input_files=["TASK.md", "PLAN.md"],
            output_files=["DEV_LOG.md"],
        )
        status_store.write_status(status_path, s)
        print(f"已创建任务: {task_key} -> {tdir}")
        processed.append(task_key)

    return processed


def _write_epic_md(epic_dir: Path, data: dict) -> None:
    lines = [
        f"# {data['epic_id']} {data['epic_title']}",
        "",
        "> 由 import_plan.py 从 计划.md 导入。",
        "",
        "## 子任务清单",
        "",
    ]
    for t in data["tasks"]:
        lines.append(f"- [ ] {t['task_id']} — {t['title']}")
    epic_dir.mkdir(parents=True, exist_ok=True)
    (epic_dir / "EPIC.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    # Epic 级 PLAN.md 留存原始计划摘要
    (epic_dir / "PLAN.md").write_text(
        f"# {data['epic_id']} 计划\n\n{data['epic_title']}\n\n"
        + "\n".join(f"- {t['task_id']}: {t['title']}" for t in data["tasks"]) + "\n",
        encoding="utf-8",
    )


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="云小绘调度器 计划导入器")
    p.add_argument("--plan", required=True, help="计划.md 路径")
    p.add_argument("--update-plan-only", action="store_true",
                   help="仅更新 PLAN.md，不创建/重置 STATUS 状态机")
    args = p.parse_args(argv)
    try:
        processed = import_plan(Path(args.plan), update_plan_only=args.update_plan_only)
    except ImportError_ as e:
        print(f"导入失败: {e}", file=sys.stderr)
        return 1
    print(f"完成，共处理 {len(processed)} 个任务。请编辑各 TASK.md 后启动调度器。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
