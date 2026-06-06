"""人工按钮动作（A11 + E8.10/E8.11）：把许先生的业务判断转成 STATUS.json 变更。

V0.2 按钮集合：
- 验收通过   accept         : need_acceptance -> accepted
- 打回修改   reject(带意见)  : need_acceptance -> need_fix（写人工意见.md，fix_round+1）
- 设计通过   design_accept  : design_acceptance -> ready_to_build
- 设计打回   design_reject  : design_acceptance -> need_design（写 DESIGN_FEEDBACK，design_round+1）
- 暂停任务   pause          : requires_human=True
- 提问       ask(带问题)     : 挂 pending_question（不改 state，由 engine 答疑旁路处理）
- 继续任务   resume         : requires_human=False（只松刹车、不跳状态，重跑当前态）
- 归档任务   archive        : accepted -> archived

唯一定位用 epic_id + task_id（E8.3）。铁律：许先生只点按钮，调度器是唯一写入者（A10.1）。
"""

from __future__ import annotations

from datetime import datetime

from scheduler.logger import get_logger
from scheduler import state_machine as sm
from scheduler import status_store
from scheduler.repository import find_task

log = get_logger()


class ActionError(Exception):
    pass


def _write_round_file(dir_path, filename: str, text: str) -> None:
    dir_path.mkdir(parents=True, exist_ok=True)
    (dir_path / filename).write_text(text, encoding="utf-8")


def apply_action(epic_id: str, task_id: str, action: str, note: str = "") -> dict:
    """对指定任务执行人工动作，返回更新后的 status。非法动作/转移抛 ActionError。

    note：打回类动作的人工意见文本（E8.10），写入对应 round 的留痕文件。
    """
    task = find_task(epic_id, task_id)
    if task is None:
        raise ActionError(f"任务不存在: {epic_id}/{task_id}")

    status = task.read_status()
    state = status["state"]
    log.info("[%s] 人工动作: %s (当前 state=%s)", task.task_key, action, state)

    if action == "accept":
        if state != "need_acceptance":
            raise ActionError(f"仅 need_acceptance 可验收，当前 {state}")
        sm.assert_transition(state, "accepted")
        return status_store.update_status(
            task.status_path, state="accepted",
            requires_human=False, error=None, next_action="archive",
        )

    if action == "reject":
        if state != "need_acceptance":
            raise ActionError(f"仅 need_acceptance 可打回，当前 {state}")
        sm.assert_transition(state, "need_fix")
        fix_round = int(status.get("fix_round", 0)) + 1
        # E8.10：人工意见写入当前 fix round 的留痕文件，下轮喂给 Claude
        text = note.strip() or "（许先生未填写具体意见，请结合验收标准复查）"
        _write_round_file(
            task.human_dir(fix_round), "人工意见.md",
            f"# 验收打回意见\n\n打回时间：{datetime.now():%Y-%m-%d %H:%M:%S}\n\n{text}\n",
        )
        return status_store.update_status(
            task.status_path, state="need_fix",
            assignee="claude", requires_human=False, error=None,
            fix_round=fix_round, current_fix_round=fix_round,
            next_action="fix_review_findings",
        )

    if action == "design_accept":
        if state != "design_acceptance":
            raise ActionError(f"仅 design_acceptance 可通过设计，当前 {state}")
        sm.assert_transition(state, "ready_to_build")
        return status_store.update_status(
            task.status_path, state="ready_to_build",
            requires_human=False, error=None, next_action="build",
        )

    if action == "design_reject":
        if state != "design_acceptance":
            raise ActionError(f"仅 design_acceptance 可打回设计，当前 {state}")
        sm.assert_transition(state, "need_design")
        design_round = int(status.get("design_round", 0))
        text = note.strip() or "（许先生未填写具体意见，请结合验收标准重做设计）"
        _write_round_file(
            task.design_dir(max(design_round, 1)), "DESIGN_FEEDBACK.md",
            f"# 设计打回意见\n\n打回时间：{datetime.now():%Y-%m-%d %H:%M:%S}\n\n{text}\n",
        )
        return status_store.update_status(
            task.status_path, state="need_design",
            requires_human=False, error=None,
            design_round=design_round + 1, next_action="design",
        )

    if action == "pause":
        return status_store.update_status(task.status_path, requires_human=True)

    if action == "ask":
        # 提问旁路（与状态正交）：仅人工节点可问。不改 state、不动 fix_round，
        # 只挂 pending_question 标记，由 engine 答疑旁路让对应 Agent「只答不改」。
        if not status.get("requires_human"):
            raise ActionError(f"仅人工节点可提问，当前任务未挂起等人工（state={state}）")
        q = note.strip()
        if not q:
            raise ActionError("提问内容为空，请在输入框填写你的问题")
        return status_store.update_status(
            task.status_path,
            pending_question={"text": q, "asked_at": f"{datetime.now():%Y-%m-%d %H:%M:%S}"},
        )

    if action == "resume":
        # E8.11：继续不跳状态，只松刹车清 error，重跑当前 state 对应动作。
        # 错误历史已在日志留痕（_halt_human 记过），此处不静默吞。
        if status.get("error"):
            log.info("[%s] 人工解除错误: %s（保留日志留痕）", task.task_key, status.get("error"))
        return status_store.update_status(
            task.status_path, requires_human=False, error=None
        )

    if action == "archive":
        if state != "accepted":
            raise ActionError(f"仅 accepted 可归档，当前 {state}")
        sm.assert_transition(state, "archived")
        return status_store.update_status(
            task.status_path, state="archived",
            requires_human=False, error=None, next_action=None,
        )

    raise ActionError(f"未知动作: {action}")
