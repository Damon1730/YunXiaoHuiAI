"""调度引擎：单 tick 推进任务。桥接态簿记 + 自动态调 Agent + 闸门/VERDICT + 护栏。

护栏汇总（V0.2 冻结协议）：
- A10.1 STATUS.json 唯一写入者 = 本引擎（经 status_store）。
- A10.2/A12.2 完成闸门 + 章节校验；E8.8 VERDICT 判定。
- A10.3 硬超时（agent_runner 内）。
- C2.2 非零退出码（result.ok=False）必须转人工，不被旧产物蒙混。
- E8.4/E8.5 轮次产物隔离 + 落盘前清旧产物。
- E8.11 八类错误统一转人工。
- A8/A12 max_fix_rounds 超限 -> requires_human（不是放弃）。
- A7 单任务串行。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from scheduler.config import Config
from scheduler.logger import get_logger
from scheduler import state_machine as sm
from scheduler import status_store, agent_runner
from scheduler.gate import check_product, parse_verdict
from scheduler.repository import TaskRef, all_tasks
from scheduler.prompts import build_prompt

log = get_logger()


def _halt_human(task: TaskRef, status: dict, error: Optional[str], detail: str) -> dict:
    """置 requires_human=True 并记录 error，挂起等人工（不推进状态）。"""
    log.warning("[%s] 人工刹车: error=%s %s", task.task_key, error, detail)
    return status_store.update_status(
        task.status_path,
        requires_human=True,
        error=error,
        next_action="await_human",
    )


def _advance(task: TaskRef, status: dict, to_state: str, **extra) -> dict:
    """带转移校验的状态推进（A3 防乱跳硬护栏）。"""
    sm.assert_transition(status["state"], to_state)
    fields = {"state": to_state, "error": None, **extra}
    log.info("[%s] 状态推进: %s -> %s", task.task_key, status["state"], to_state)
    return status_store.update_status(task.status_path, **fields)


def _clean_files(*paths: Path) -> None:
    """落盘前清理当前 round 旧目标文件（E8.5），避免复用过期产物。"""
    for p in paths:
        try:
            if p.exists():
                p.unlink()
        except OSError as e:
            log.warning("清理旧产物失败 %s: %s", p, e)


def _write_product(path: Path, text: str) -> None:
    """把 Agent stdout 落盘为产物（E8.5 固定/自由命令的统一落盘入口）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def process_task(task: TaskRef, cfg: Config) -> bool:
    """推进单个任务一步。返回 True 表示发生了状态变化（值得再轮询一轮）。"""
    status = task.read_status()
    state = status["state"]

    # 人工刹车中 / 终态：不动
    if status.get("requires_human"):
        return False
    if sm.is_terminal(state):
        return False

    # 1) 桥接态：簿记式前进，不调 Agent（new 据 need_design 分流）
    bridge = sm.next_bridge(state, status)
    if bridge:
        _advance(task, status, bridge)
        return True

    # 2) 自动态：调 Agent / 等人工
    routing = sm.route(status)
    if routing is None:
        return False

    if routing.requires_human:
        # design_acceptance / need_acceptance：挂起等许先生点按钮（正常人工节点，不报 error）
        if not status.get("requires_human"):
            log.info("[%s] 等待人工: %s", task.task_key, routing.next_action)
            status_store.update_status(
                task.status_path, requires_human=True, next_action=routing.next_action
            )
        return False

    return _run_agent_state(task, status, routing, cfg)


def _check_agent_result(task: TaskRef, status: dict, result) -> Optional[dict]:
    """超时 / 启动失败 / 非零退出统一转人工（E8.11 + C2.2）。

    返回非 None（更新后的 status）表示已转人工，调用方应中止并返回 True。
    """
    if result.timed_out:
        return _halt_human(task, status, "timeout", "Agent 执行超时被杀")
    if result.error == "launch_error":
        return _halt_human(task, status, "launch_error", result.stderr[:500])
    if not result.ok:  # C2.2：非零退出码不得被旧产物蒙混推进
        detail = (result.stderr or result.stdout or "")[:500]
        return _halt_human(task, status, "nonzero_exit", f"rc={result.returncode} {detail}")
    return None


def _run_agent_state(task: TaskRef, status: dict, routing, cfg: Config) -> bool:
    """分态执行需要调用 Agent 的自动态。"""
    if routing.next_action == "design":
        return _do_design(task, status, routing, cfg)
    if routing.next_action == "build":
        return _do_build(task, status, routing, cfg)
    if routing.next_action == "fix_review_findings":
        return _do_fix(task, status, routing, cfg)
    if routing.next_action == "dual_review":
        return _do_review(task, status, routing, cfg)
    log.warning("[%s] 未知自动态动作: %s", task.task_key, routing.next_action)
    return False


def _do_build(task: TaskRef, status: dict, routing, cfg: Config) -> bool:
    """ready_to_build：Claude 开发，自写 DEV_LOG.md，闸门校验后 -> build_done。"""
    project_path = Path(status["project_path"]) if status.get("project_path") else task.dir
    product = task.product_path(routing.output_file)
    _clean_files(product)  # E8.5 清旧产物

    prompt = build_prompt(routing.next_action, task, status, product_path=product)
    result = agent_runner.run_claude(prompt, cfg, cwd=project_path)
    if _check_agent_result(task, status, result) is not None:
        return True

    gate = check_product(product, cfg, expected_state=routing.success_state)
    if not gate.passed:
        _halt_human(task, status, gate.error, gate.detail)
        return True
    _advance(task, status, routing.success_state)
    return True


def _do_design(task: TaskRef, status: dict, routing, cfg: Config) -> bool:
    """need_design：Codex 出设计稿，捕获 stdout 落盘 design/round-NNN/DESIGN.md。"""
    project_path = Path(status["project_path"]) if status.get("project_path") else task.dir
    round_n = max(int(status.get("design_round", 0)), 1)
    product = task.design_dir(round_n) / "DESIGN.md"
    _clean_files(product)

    prompt = build_prompt(routing.next_action, task, status)
    result = agent_runner.run_codex_exec(prompt, cfg, project_path)
    if _check_agent_result(task, status, result) is not None:
        return True

    _write_product(product, result.stdout)  # E8.5 调度器落盘
    gate = check_product(product, cfg, expected_state=routing.success_state)
    if not gate.passed:
        _halt_human(task, status, gate.error, gate.detail)
        return True
    _advance(task, status, routing.success_state, design_round=round_n)
    return True


def _do_fix(task: TaskRef, status: dict, routing, cfg: Config) -> bool:
    """need_fix：Claude 修复，自写 fixes/round-NNN/FIX_LOG.md，闸门后 -> fix_done。

    fix_round 在进入 need_fix 时已由 review 判定 / 验收打回自增，这里只做超限护栏。
    """
    project_path = Path(status["project_path"]) if status.get("project_path") else task.dir
    fix_round = int(status.get("fix_round", 0))
    max_rounds = int(status.get("max_fix_rounds", cfg.max_fix_rounds_default))
    if fix_round > max_rounds:
        _halt_human(task, status, "max_fix_rounds_exceeded",
                    f"返修轮数 {fix_round} 超过上限 {max_rounds}")
        return True

    product = task.fix_dir(max(fix_round, 1)) / "FIX_LOG.md"
    _clean_files(product)
    product.parent.mkdir(parents=True, exist_ok=True)  # 轮次目录先建好，Claude 直接落盘
    prompt = build_prompt(routing.next_action, task, status, product_path=product)
    result = agent_runner.run_claude(prompt, cfg, cwd=project_path)
    if _check_agent_result(task, status, result) is not None:
        return True

    gate = check_product(product, cfg, expected_state=routing.success_state)
    if not gate.passed:
        _halt_human(task, status, gate.error, gate.detail)
        return True
    # 兼容旧字段 current_fix_round
    _advance(task, status, routing.success_state, current_fix_round=fix_round)
    return True


def _do_review(task: TaskRef, status: dict, routing, cfg: Config) -> bool:
    """need_review：Codex + Hermes 双审，各出带 VERDICT 报告，捕获 stdout 落盘。

    E8.8 判定：两份都 pass -> need_acceptance；任一 reject -> need_fix（fix_round+1）；
    任一 verdict 缺失/冲突/拼错 -> 转人工。
    """
    project_path = Path(status["project_path"]) if status.get("project_path") else task.dir
    round_n = int(status.get("review_round", 0)) + 1
    rdir = task.review_dir(round_n)
    reviewers = status.get("reviewers") or ["codex", "hermes"]

    # I2.1 / O3.1 运行时二次护栏：双 review 恒为 codex + hermes（不缺/不多/不重），
    # 否则直接转人工，绝不在非法 reviewers 下放行。复用 import_plan.reviewers_ok 同一
    # 判定，避免两端逻辑漂移（O3.1 即两端各写一份 set 判等、都漏了去重而中招）。
    # 防的是 STATUS.json 被手改 / 旧数据 / 计划绕过后的运行期兜底。
    if not sm.reviewers_ok(reviewers):
        _halt_human(task, status, "reviewers_invalid",
                    f"reviewers 必须恰为 [codex, hermes]（不缺/不多/不重），实际 {reviewers}")
        return True

    review_specs = {
        "codex": ("codex_review", "CODEX_REVIEW.md", agent_runner.run_codex_exec),
        "hermes": ("hermes_review", "HERMES_REVIEW.md", agent_runner.run_hermes_review),
    }

    verdicts: dict[str, str] = {}
    for who in reviewers:
        spec = review_specs.get(who)
        if spec is None:
            _halt_human(task, status, "unknown_reviewer", f"未知 reviewer: {who}")
            return True
        action, filename, runner = spec
        product = rdir / filename
        _clean_files(product)

        prompt = build_prompt(action, task, status)
        if who == "codex":
            result = runner(prompt, cfg, project_path)
        else:
            result = runner(prompt, cfg, cwd=project_path)
        if _check_agent_result(task, status, result) is not None:
            return True

        _write_product(product, result.stdout)  # E8.5 调度器落盘
        vr = parse_verdict(product)
        if vr.error is not None:
            _halt_human(task, status, vr.error, vr.detail)
            return True
        verdicts[who] = vr.verdict

    # 记录本轮 verdict 留痕（供 SUMMARY / 控制台）
    history = list(status.get("review_history", []))
    history.append({"round": round_n, **verdicts})

    all_pass = all(v == "pass" for v in verdicts.values())
    if all_pass:
        log.info("[%s] 双审全 pass (round=%d) -> need_acceptance", task.task_key, round_n)
        status = status_store.update_status(
            task.status_path, review_round=round_n, review_history=history
        )
        _advance(task, status, "review_done")
        status = task.read_status()
        _advance(task, status, "need_acceptance", requires_human=True,
                 next_action="await_human_acceptance")
    else:
        rejects = [w for w, v in verdicts.items() if v == "reject"]
        fix_round = int(status.get("fix_round", 0)) + 1
        log.info("[%s] 双审有 reject %s (round=%d) -> need_fix(round=%d)",
                 task.task_key, rejects, round_n, fix_round)
        status = status_store.update_status(
            task.status_path, review_round=round_n, review_history=history
        )
        _advance(task, status, "review_done")
        status = task.read_status()
        _advance(task, status, "need_fix", assignee="claude",
                 fix_round=fix_round, current_fix_round=fix_round,
                 next_action="fix_review_findings")
    return True


def tick(cfg: Config) -> int:
    """扫描所有任务，推进可自动前进的任务。返回本轮发生变化的任务数。

    单任务串行：每个任务推进一步即继续下一个，外层循环负责多轮收敛。
    """
    changed = 0
    for task in all_tasks():
        try:
            if process_task(task, cfg):
                changed += 1
        except Exception as e:  # 单任务异常不拖垮整轮
            log.exception("[%s] 处理异常: %s", task.task_key, e)
            try:
                status_store.update_status(
                    task.status_path, requires_human=True, error=f"exception: {e}"
                )
            except Exception:
                pass
    return changed

