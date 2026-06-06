"""prompt 构造：从 templates/ 读模板，填入任务上下文与轮次产物，交给 Agent。

A10.6：prompt 模板是真正难点。本模块负责「读模板 + 占位符替换 + 按动作/轮次
拼接事实源文件」，模板本身在 templates/ 下迭代（EPIC-0000 校准）。

协作铁律（写进每个 prompt）：
- 只读任务指定事实源（PLAN/DESIGN/DEV_LOG/review/人工意见），不读全量历史。
- 不重复其他 Agent 已完成阶段。
- 自写产物的，末尾写 <!-- DONE: <state> -->；review 的，末尾写 <!-- VERDICT: pass|reject -->。
- 不碰 STATUS.json（调度器唯一写入者）。

轮次感知（E8.4 / E8.10）：fix 读「当前 review round 两份报告 + 最新人工意见」。
"""

from __future__ import annotations

from pathlib import Path

from scheduler.config import TEMPLATES_DIR
from scheduler.logger import get_logger
from scheduler.repository import TaskRef

log = get_logger()

# next_action -> (模板文件名, 产物文件名, 目标 DONE 状态)
# review 类产物由 engine 捕获 stdout 落盘，done_state 置 None（走 VERDICT 而非 DONE）。
_ACTION_META = {
    "build":               ("prompt_claude_build.md",  "DEV_LOG.md",       "build_done"),
    "fix_review_findings": ("prompt_claude_fix.md",    "FIX_LOG.md",       "fix_done"),
    "design":              ("prompt_codex_design.md",  "DESIGN.md",        "design_done"),
    "codex_review":        ("prompt_codex_review.md",  "CODEX_REVIEW.md",  None),
    "hermes_review":       ("prompt_hermes_review.md", "HERMES_REVIEW.md", None),
}


def _load_template(name: str) -> str:
    path = TEMPLATES_DIR / name
    if path.exists():
        return path.read_text(encoding="utf-8")
    log.warning("模板缺失，使用内置兜底: %s", name)
    return _FALLBACK_TEMPLATE


def _read_file(path: Path) -> str | None:
    if path.exists() and path.is_file():
        return path.read_text(encoding="utf-8", errors="replace")
    return None


def _chunk(label: str, text: str | None) -> str:
    if text is None:
        return f"\n===== {label} (缺失) =====\n"
    return f"\n===== {label} =====\n{text}"


def _latest_round_file(task: TaskRef, dir_fn, filename: str, max_round: int) -> Path | None:
    """从高到低扫轮次目录，返回第一个存在的 filename 路径（取最新一轮）。"""
    for r in range(max(max_round, 1), 0, -1):
        p = dir_fn(r) / filename
        if p.exists():
            return p
    return None


def _gather_inputs(next_action: str, task: TaskRef, status: dict) -> str:
    """按动作收集事实源文件内容（轮次感知）。"""
    chunks: list[str] = []

    # 通用事实源：TASK.md（验收标准）+ PLAN.md（计划）
    chunks.append(_chunk("TASK.md", _read_file(task.product_path("TASK.md"))))
    plan = _read_file(task.product_path("PLAN.md"))
    if plan is not None:
        chunks.append(_chunk("PLAN.md", plan))

    # 最新设计稿（若有）
    design_round = int(status.get("design_round", 0))
    latest_design = _latest_round_file(task, task.design_dir, "DESIGN.md", design_round)
    if latest_design:
        chunks.append(_chunk("DESIGN.md", _read_file(latest_design)))

    if next_action in ("codex_review", "hermes_review"):
        # review：读计划 + 开发记录，据此审查
        chunks.append(_chunk("DEV_LOG.md", _read_file(task.product_path("DEV_LOG.md"))))

    if next_action == "fix_review_findings":
        # E8.10：修复读 DEV_LOG + 当前 round 两份 review + 最新人工意见
        chunks.append(_chunk("DEV_LOG.md", _read_file(task.product_path("DEV_LOG.md"))))
        review_round = int(status.get("review_round", 0))
        rdir = task.review_dir(review_round)
        chunks.append(_chunk(f"CODEX_REVIEW.md (round-{max(review_round,1):03d})",
                             _read_file(rdir / "CODEX_REVIEW.md")))
        chunks.append(_chunk(f"HERMES_REVIEW.md (round-{max(review_round,1):03d})",
                             _read_file(rdir / "HERMES_REVIEW.md")))
        fix_round = int(status.get("fix_round", 0))
        latest_human = _latest_round_file(task, task.human_dir, "人工意见.md", fix_round)
        if latest_human:
            chunks.append(_chunk("人工意见.md", _read_file(latest_human)))

    if next_action == "design":
        # 重设计时读最新设计打回意见
        latest_fb = _latest_round_file(task, task.design_dir, "DESIGN_FEEDBACK.md", design_round)
        if latest_fb:
            chunks.append(_chunk("DESIGN_FEEDBACK.md", _read_file(latest_fb)))

    return "\n".join(chunks) if chunks else "(无事实源)"


def build_prompt(
    next_action: str,
    task: TaskRef,
    status: dict,
    product_path: Path | None = None,
) -> str:
    """根据动作构造完整 prompt。

    product_path：自写产物（build/fix）的绝对落盘路径，由 engine 传入，
    与闸门校验的路径同源，避免「prompt 让写 A、闸门去 B 找」的错位。
    引擎不传时回退到任务根/output_file（兼容自由调用）。
    """
    tmpl_name, output_file, done_state = _ACTION_META.get(
        next_action, ("prompt_claude_build.md", "DEV_LOG.md", "build_done")
    )
    template = _load_template(tmpl_name)
    inputs = _gather_inputs(next_action, task, status)
    is_git = "是 git 仓库（可审查未提交改动）" if status.get("is_git_repo") else "非 git 仓库（直接读文件审查，不要执行 git 命令）"

    if product_path is None:
        product_path = task.product_path(output_file) if output_file else task.dir

    return template.format(
        task_id=task.task_id,
        epic_id=task.epic_id,
        task_key=task.task_key,
        project_path=status.get("project_path", ""),
        task_dir=str(task.dir),
        output_file=output_file or "",
        product_path=str(product_path),
        done_state=done_state or "",
        done_marker=f"<!-- DONE: {done_state} -->" if done_state else "",
        verdict_marker="<!-- VERDICT: pass --> 或 <!-- VERDICT: reject -->",
        is_git_hint=is_git,
        input_files=inputs,
    )


def build_qa_prompt(task: TaskRef, status: dict, question: str) -> str:
    """构造「答疑模式」prompt（提问旁路）：让 Agent 只回答、绝不改动。

    与状态推进正交：不算 build/fix，只读事实源回答许先生在人工节点的疑问。
    事实源按当前 state 选取——design_acceptance 用设计相关上下文（design 动作），
    其余（need_acceptance / 异常刹车等）用开发审查上下文（fix_review_findings，
    覆盖 TASK/PLAN/DESIGN/DEV_LOG + 当前 review 报告 + 人工意见），让答疑能引用最全事实。
    """
    template = _load_template("prompt_qa.md")
    gather_action = "design" if status.get("state") == "design_acceptance" else "fix_review_findings"
    inputs = _gather_inputs(gather_action, task, status)
    is_git = "是 git 仓库（可只读审查未提交改动）" if status.get("is_git_repo") else "非 git 仓库（直接读文件核实，不要执行 git 命令）"
    return template.format(
        task_id=task.task_id,
        task_key=task.task_key,
        state=status.get("state", ""),
        project_path=status.get("project_path", ""),
        is_git_hint=is_git,
        question=question.strip() or "（许先生未填写具体问题，请概述当前产物是否满足验收标准）",
        input_files=inputs,
    )


# 模板缺失时的内置兜底（保证链路不因缺模板中断；正式模板在 templates/ 下）
_FALLBACK_TEMPLATE = """你是云小绘调度器调用的 Agent。严格遵守以下协作铁律：

1. 只阅读下方 input_files 内容作为事实源，不要读取无关历史。
2. 不要修改 STATUS.json（由调度器统一管理）。
3. 在项目目录 {project_path} 下完成工作。
4. 完成后，把你的工作记录写入产物文件：{product_path}
5. 文件末尾必须写结束标记：{done_marker}

任务: {task_id} (Epic: {epic_id}) · 目标类型: {is_git_hint}

===== 任务输入 =====
{input_files}
"""
