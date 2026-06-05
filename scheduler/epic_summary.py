"""大任务收尾：子任务进度汇总 + 全 archived 自动生成 SUMMARY.md。

依据 A3 大任务 5 态 + A2 #8 + E8.12 SUMMARY 升级：
SUMMARY 须汇总计划摘要、各 Task PLAN 摘要、设计链接与轮次、开发产物、
每轮 Codex/Hermes verdict、修复轮次、人工意见、最终验收结论、归档时间。
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from scheduler.logger import get_logger
from scheduler import status_store
from scheduler.repository import EpicRef, TaskRef, list_tasks, list_epics

log = get_logger()

# 与 console._FIGMA_RE 同源（console 反向依赖本模块，故此处独立定义避免循环导入）。
_FIGMA_RE = re.compile(r"https?://[^\s)\"']*figma[^\s)\"']*", re.IGNORECASE)


def _figma_url(path: Path | None) -> str | None:
    """从 DESIGN.md 抽取首个 Figma 链接（E8.12：SUMMARY 须含设计链接）。"""
    if not path or not path.exists():
        return None
    m = _FIGMA_RE.search(path.read_text(encoding="utf-8", errors="replace"))
    return m.group(0) if m else None


def epic_progress(epic: EpicRef) -> dict:
    """统计某大任务下子任务状态分布。"""
    tasks = list_tasks(epic)
    states: dict[str, int] = {}
    for t in tasks:
        st = t.read_status().get("state", "unknown")
        states[st] = states.get(st, 0) + 1
    total = len(tasks)
    archived = states.get("archived", 0)
    return {
        "total": total,
        "archived": archived,
        "states": states,
        "all_archived": total > 0 and archived == total,
    }


def derive_epic_state(epic: EpicRef) -> str:
    """由子任务进度推导大任务状态（A3）。"""
    prog = epic_progress(epic)
    if prog["total"] == 0:
        return "epic_new"
    if prog["all_archived"]:
        return "epic_done"
    return "epic_running"


def _first_lines(path: Path, n: int = 8) -> str:
    """取文件前 n 行非空内容作摘要，缺失返回占位。"""
    if not path.exists():
        return "（无）"
    lines = [ln.rstrip() for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()]
    body = [ln for ln in lines if ln.strip()][:n]
    return "\n".join(body) if body else "（空）"


def _latest_round_file(dir_fn, filename: str, max_round: int) -> Path | None:
    for r in range(max(max_round, 1), 0, -1):
        p = dir_fn(r) / filename
        if p.exists():
            return p
    return None


def _task_section(t: TaskRef) -> list[str]:
    """单个子任务的 SUMMARY 片段（E8.12 全链路留痕）。"""
    st = t.read_status()
    lines = [f"### {t.task_id} — {st.get('state')}", ""]

    # 计划摘要
    lines.append("**PLAN 摘要：**")
    lines.append("```")
    lines.append(_first_lines(t.product_path("PLAN.md")))
    lines.append("```")

    # 设计链接与轮次（E8.12：轮次 + DESIGN.md 路径 + Figma 链接三者齐全）
    design_round = int(st.get("design_round", 0))
    if st.get("need_design") or design_round:
        latest_design = _latest_round_file(t.design_dir, "DESIGN.md", design_round)
        design_line = f"**设计：** 轮次 {design_round}"
        if latest_design:
            design_line += f"，最新 {latest_design.relative_to(t.dir)}"
        figma = _figma_url(latest_design)
        if figma:
            design_line += f"，设计链接 {figma}"
        lines.append(design_line)

    # 开发产物
    dev = t.product_path("DEV_LOG.md")
    lines.append(f"**开发产物：** {'DEV_LOG.md 已生成' if dev.exists() else '无'}")

    # 每轮 verdict
    history = st.get("review_history", [])
    if history:
        lines.append("**Review 轮次 verdict：**")
        for h in history:
            others = " ".join(f"{k}={v}" for k, v in h.items() if k != "round")
            lines.append(f"- round {h.get('round')}: {others}")
    lines.append(f"**修复轮次：** {st.get('fix_round', 0)}")

    # 人工意见（最新一轮）
    latest_human = _latest_round_file(t.human_dir, "人工意见.md", int(st.get("fix_round", 0)))
    if latest_human:
        lines.append("**最新人工意见：**")
        lines.append("```")
        lines.append(_first_lines(latest_human))
        lines.append("```")

    # 最终验收结论
    final = "已归档" if st.get("state") == "archived" else st.get("state")
    lines.append(f"**最终验收结论：** {final}")
    lines.append(f"**归档时间：** {st.get('updated_at') if st.get('state') == 'archived' else '—'}")
    lines.append("")
    return lines


def generate_summary(epic: EpicRef) -> Path:
    """生成大任务 SUMMARY.md（E8.12 升级版）。"""
    tasks = list_tasks(epic)
    lines = [
        f"# {epic.epic_id} 大任务纪要 (SUMMARY)",
        "",
        f"自动生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        f"子任务总数：{len(tasks)}",
        "",
        "## Epic 计划摘要",
        "",
        "```",
        _first_lines(epic.plan_path, 12),
        "```",
        "",
        "## 子任务清单",
        "",
        "| 子任务 | 最终状态 | review轮次 | 修复轮次 |",
        "|--------|----------|-----------|---------|",
    ]
    for t in tasks:
        st = t.read_status()
        lines.append(
            f"| {t.task_id} | {st.get('state')} | "
            f"{st.get('review_round', 0)} | {st.get('fix_round', 0)} |"
        )

    lines += ["", "## 各子任务全链路留痕", ""]
    for t in tasks:
        lines += _task_section(t)

    lines.append("<!-- DONE: epic_done -->")
    text = "\n".join(lines)

    epic.summary_path.write_text(text, encoding="utf-8")
    log.info("[%s] 已生成 SUMMARY.md", epic.epic_id)
    return epic.summary_path


def update_epics() -> int:
    """扫描所有大任务，更新 EPIC_STATUS.json，全 archived 则生成 SUMMARY。

    返回生成 SUMMARY 的大任务数。
    """
    generated = 0
    for epic in list_epics():
        prog = epic_progress(epic)
        new_state = derive_epic_state(epic)

        if epic.status_path.exists():
            es = status_store.read_status(epic.status_path)
        else:
            es = {"epic_id": epic.epic_id}
        es.update(
            epic_id=epic.epic_id,
            state=new_state,
            progress=prog["states"],
            total_tasks=prog["total"],
            archived_tasks=prog["archived"],
        )
        status_store.write_status(epic.status_path, es)

        if prog["all_archived"] and not epic.summary_path.exists():
            generate_summary(epic)
            generated += 1
    return generated
