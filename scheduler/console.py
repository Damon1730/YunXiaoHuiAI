"""本地 HTML 控制台（S4 + A11 + E8.3/E8.9/E8.10/E8.11）：localhost 看板 + 人工按钮。

依据：
- A6 / A11：本机 localhost 控制台，承载人工验收按钮，替代手改 JSON / 文档。
- A10.4：遇人工审核不退出，挂服务等按钮。
- E8.3：按钮请求必须携带 epic_id + task_id（task_key），禁止只用 task_id。
- E8.9：设计阶段展示 Figma 链接 + 设计通过/打回按钮。
- E8.10：打回按钮带文本框，意见随表单提交。
- E8.11：继续/暂停/归档按钮可见性规则。
- 仅本机，不做远程控制；用 stdlib http.server，无额外依赖。
"""

from __future__ import annotations

import html
import os
import re
import subprocess
import sys
import threading
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from scheduler.logger import get_logger
from scheduler import repository, actions, epic_summary, status_store

log = get_logger()

# 状态 -> 中文展示
_STATE_CN = {
    "new": "新建", "need_design": "待设计",
    "designing": "设计中", "design_done": "设计完成",
    "design_acceptance": "待审设计",
    "ready_to_build": "待开发", "building": "开发中", "build_done": "开发完成",
    "need_review": "待双审", "reviewing": "双审中", "review_done": "双审完成",
    "need_fix": "待修复", "fixing": "修复中", "fix_done": "修复完成",
    "need_acceptance": "待人工验收", "accepted": "已验收", "archived": "已归档",
    "blocked": "阻塞", "failed": "失败", "timeout": "超时",
}

_FIGMA_RE = re.compile(r"https?://[^\s)\"']*figma[^\s)\"']*", re.IGNORECASE)


def _esc(s) -> str:
    return html.escape(str(s if s is not None else ""))


def _state_label(state: str) -> str:
    return f"{_STATE_CN.get(state, state)} ({state})"


def _latest_round_file(dir_fn, filename: str, max_round: int) -> Path | None:
    for r in range(max(max_round, 1), 0, -1):
        p = dir_fn(r) / filename
        if p.exists():
            return p
    return None


def _figma_link(task, st: dict) -> str:
    """从最新 DESIGN.md 抽取 Figma 链接，供设计审核展示（E8.9）。"""
    latest = _latest_round_file(task.design_dir, "DESIGN.md", int(st.get("design_round", 0)))
    if not latest:
        return ""
    m = _FIGMA_RE.search(latest.read_text(encoding="utf-8", errors="replace"))
    if not m:
        return ""
    url = m.group(0)
    return f"<a href='{_esc(url)}' target='_blank' rel='noreferrer'>Figma 设计稿</a>"


def _verdict_badges(st: dict) -> str:
    """展示每轮 review 的 verdict 留痕。"""
    history = st.get("review_history", [])
    if not history:
        return ""
    parts = []
    for h in history:
        items = " ".join(
            f"{k}:{v}"
            for k, v in h.items() if k != "round"
        )
        parts.append(f"r{h.get('round')}[{items}]")
    return _esc(" ".join(parts))


def _verdict_chips(st: dict) -> str:
    """把 review_history 渲染成紧凑 verdict chip。"""
    history = st.get("review_history", [])
    if not history:
        return ""
    chips: list[str] = []
    for h in history:
        round_no = _esc(h.get("round", "?"))
        for reviewer, verdict in h.items():
            if reviewer == "round":
                continue
            v = str(verdict)
            tone = "pass" if v == "pass" else "reject"
            chips.append(
                f"<span class='chip verdict {tone}'>r{round_no} {_esc(reviewer)} {_esc(v)}</span>"
            )
    return "".join(chips)


# “需人工”的两类语义：正常卡口（流程设计就该停这等你拍板）/ 异常刹车（出事了，附 error 码）
# 正常卡口按状态给人话理由；异常刹车按 error 码给人话理由 + 修复建议。
_NORMAL_GATE_REASON = {
    "need_acceptance": "双审已全 pass，等你做最终验收：点「验收通过」收口，或「打回修改」让开发返修。",
    "design_acceptance": "设计稿已产出，等你确认：点「设计通过」进入开发，或「打回设计」让其重画。",
    "accepted": "已验收，等你点「归档任务」收口（归档后会自动同步个人 RAG）。",
}
# error 码 -> （人话原因, 怎么办）
_ERROR_REASON = {
    "timeout": ("Agent 执行超时被强杀。", "自动重试已用尽。检查任务是否过大/卡死，处理后点「继续任务」。"),
    "launch_error": ("Agent 进程启动失败（命令/路径/环境问题）。", "自动重试已用尽。核对 config.yaml 里该 Agent 的命令与可执行路径，修好后点「继续任务」。"),
    "nonzero_exit": ("Agent 非零退出码，产物不可信。", "自动重试已用尽。看 DEV_LOG / stderr 排因，处理后点「继续任务」。"),
    "reviewers_invalid": ("reviewers 配置非法（数量/取值不符合双审约定）。", "这是配置逻辑错，不会自动重试。修正该任务 STATUS.json 的 reviewers 后点「继续任务」。"),
    "unknown_reviewer": ("出现未知 reviewer，无法判定 verdict 归属。", "这是配置逻辑错，不会自动重试。核对 reviewers 名单与 VERDICT 来源后点「继续任务」。"),
    "max_fix_rounds_exceeded": ("返修轮次已达上限仍未通过双审。", "不会自动重试。人工介入：要么亲自改、要么放宽 max_fix_rounds，再点「继续任务」。"),
}


def _human_reason(st: dict) -> str:
    """把“需人工”翻译成一句人话，让你一眼知道为什么轮到你（替代光秃秃的 🛑）。"""
    if not st.get("requires_human"):
        return ""
    err = st.get("error")
    if err:
        reason, howto = _ERROR_REASON.get(
            err, (f"异常刹车：{err}", "自动重试已用尽或属逻辑错，排因后点「继续任务」。")
        )
        return f"异常刹车 · {reason} 处理建议：{howto}"
    # 无 error = 正常卡口
    state = st.get("state")
    reason = _NORMAL_GATE_REASON.get(state, "流程到达人工卡口，等你操作。")
    return f"正常卡口 · {reason}"


# 从 TASK.md 抽 “## 验收标准” 节（到下一个 ## 之前），人工验收时折叠展示，省得翻文件
def _acceptance_criteria(task) -> str:
    md = task.product_path("TASK.md")
    if not md.exists():
        return ""
    text = md.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    out: list[str] = []
    grabbing = False
    for ln in lines:
        if ln.strip().startswith("## "):
            if grabbing:  # 撞到下一个二级标题，验收标准节结束
                break
            if "验收标准" in ln:
                grabbing = True
            continue
        if grabbing:
            out.append(ln)
    body = "\n".join(out).strip()
    return body


def _criteria_html(task, st: dict) -> str:
    """need_acceptance/design_acceptance 时把验收标准折叠展示在按钮旁。"""
    if st.get("state") not in ("need_acceptance", "design_acceptance"):
        return ""
    body = _acceptance_criteria(task)
    if not body:
        return ""
    dk = _esc(f"crit:{task.task_key}")
    return (
        f"<details class='crit' data-dk='{dk}'><summary>验收标准（点开逐条对照）</summary>"
        f"<pre>{_esc(body)}</pre></details>"
    )


def _qa_html(st: dict, task) -> str:
    """展示待答提问 + 最近一次问答（答疑旁路留痕）。"""
    parts: list[str] = []
    pending = st.get("pending_question")
    if pending:
        parts.append(
            f"<div class='qa pending'>已提交问题，等调度器答疑中："
            f"{_esc(pending.get('text', ''))}</div>"
        )
    last = st.get("last_qa")
    if last:
        tag = "已答复" if last.get("ok") else "答疑失败"
        dk = _esc(f"qa:{task.task_key}")
        parts.append(
            f"<details class='qa' data-dk='{dk}'><summary>"
            f"最近答疑 {tag}（{_esc(last.get('assignee'))} · {_esc(last.get('answered_at'))}）</summary>"
            f"<div class='q'>问：{_esc(last.get('question'))}</div>"
            f"<pre class='a'>{_esc(last.get('answer'))}</pre></details>"
        )
    return "".join(parts)


# 各按钮的输入框提示文案（ask 是提问、其余打回类是意见）
_NOTE_PLACEHOLDER = {"ask": "填写你的问题（让 Agent 解释，不改代码）"}


# 各状态可用的人工按钮（A11 + E8.9/E8.10/E8.11）
def _buttons_for(status: dict) -> list[tuple[str, str, bool]]:
    """返回 [(action, 中文label, 是否需要意见文本框)]，依当前状态决定可点按钮。"""
    state = status.get("state")
    btns: list[tuple[str, str, bool]] = []
    if state == "need_acceptance":
        btns += [("accept", "验收通过", False), ("reject", "打回修改", True)]
    if state == "design_acceptance":
        btns += [("design_accept", "设计通过", False), ("design_reject", "打回设计", True)]
    if state == "accepted":
        btns += [("archive", "归档任务", False)]
    if status.get("requires_human"):
        btns += [("ask", "提问", True)]      # 任何人工节点都能问，带问题输入框（答疑旁路）
        btns += [("resume", "继续任务", False)]  # 不跳状态，只松刹车重跑（E8.11）
    else:
        if state not in ("archived", "blocked"):
            btns += [("pause", "暂停任务", False)]
    return btns


def _rag_badge(epic) -> str:
    """Epic 行尾展示个人 RAG 同步状态（B：归档后自动同步的可见性）。"""
    if not epic.status_path.exists():
        return ""
    es = status_store.read_status(epic.status_path)
    state = es.get("rag_sync_state")
    if state == "syncing":
        started = es.get("rag_sync_started_at", "")
        return f"<span class='rag syncing'>RAG 同步中（{_esc(started)} 起，后台进行，不阻塞）</span>"
    if state == "done" or es.get("rag_synced_at"):
        return f"<span class='rag done'>RAG 已同步（{_esc(es.get('rag_synced_at'))}）</span>"
    if state == "error" or es.get("rag_sync_error"):
        return (f"<span class='rag err'>RAG 同步失败：{_esc(es.get('rag_sync_error'))} "
                f"（不自动重发，清 rag_sync_error/rag_sync_state 后下轮重试）</span>")
    return ""


def _render_rows() -> str:
    """渲染控制台工作台片段，供整页渲染与 /rows 局部刷新共用。"""
    epic_summary.update_epics()  # 刷新前先更新 epic 进度/SUMMARY
    epics = repository.list_epics()
    task_items: list[tuple[object, object, dict]] = []
    for epic in epics:
        for task in repository.list_tasks(epic):
            task_items.append((epic, task, task.read_status()))

    if not epics:
        return (
            "<div class='console-grid empty-workbench'>"
            "<aside class='epic-rail'><div class='brand-mark'>云小绘</div>"
            "<div class='rail-note'>V0.35 控制台</div></aside>"
            "<main class='kanban-shell'><section class='empty-state'>"
            "<h2>暂无任务</h2><p>当前 epics 目录下没有可展示的任务。调度器会保持待命。</p>"
            "</section></main><aside class='inspector'><h2>任务详情</h2>"
            "<p class='muted'>选中任务后，这里展示 STATUS.json 摘要和人工操作。</p></aside></div>"
        )

    focus = _choose_focus_task(task_items)
    return (
        "<div class='console-grid'>"
        f"{_render_epic_rail(epics)}"
        f"{_render_kanban(task_items)}"
        f"{_render_inspector(focus)}"
        "</div>"
    )


def _render_page(host: str, port: int) -> str:
    """服务端渲染整页 HTML（JS 局部刷新，不整页 reload，保住折叠/输入态）。"""
    return _PAGE_TMPL.format(host=host, port=port, rows=_render_rows(), refresh_js=_REFRESH_JS)


_LANES: list[tuple[str, str, set[str]]] = [
    ("design", "待设计", {"new", "need_design", "design_done"}),
    ("design-gate", "待审设计", {"design_acceptance"}),
    ("progress", "⚡进行中", {"designing", "building", "reviewing", "fixing"}),
    ("build", "待开发", {"ready_to_build", "build_done"}),
    ("review", "双审中", {"need_review", "review_done"}),
    ("fix", "待修复", {"need_fix", "fix_done"}),
    ("acceptance", "人工验收", {"need_acceptance"}),
    ("accepted", "已验收", {"accepted"}),
    ("done", "已归档/阻塞", {"archived", "blocked", "failed", "timeout"}),
]


# D5 进行态 -> 正在干活的 Agent（看板「进行中」卡片展示用）
_PROGRESS_AGENT = {
    "designing": "codex", "building": "claude",
    "reviewing": "codex+hermes", "fixing": "claude",
}


def _elapsed_str(started_at: str | None) -> str:
    """据 started_at 推算已耗时（粗粒度，秒/分钟），解析失败返回空串。"""
    if not started_at:
        return ""
    try:
        start = datetime.strptime(started_at, "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return ""
    secs = int((datetime.now() - start).total_seconds())
    if secs < 0:
        return ""
    if secs < 60:
        return f"{secs}s"
    return f"{secs // 60}m{secs % 60}s"


def _progress_html(st: dict) -> str:
    """进行态卡片展示 Agent + 动作 + 已耗时（D5「⚡进行中」lane）。"""
    state = st.get("state", "")
    if state not in _PROGRESS_AGENT:
        return ""
    agent = _PROGRESS_AGENT[state]
    elapsed = _elapsed_str(st.get("started_at"))
    elapsed_html = f" · 已耗时 {_esc(elapsed)}" if elapsed else ""
    return (
        f"<div class='progress-row'>⚡ {_esc(agent)} 执行中"
        f"（{_esc(_STATE_CN.get(state, state))}）{elapsed_html}</div>"
    )


def _lane_for_state(state: str) -> str:
    for key, _label, states in _LANES:
        if state in states:
            return key
    return "done"


def _choose_focus_task(task_items: list[tuple[object, object, dict]]):
    """详情栏默认聚焦最需要人工关注的任务。"""
    if not task_items:
        return None
    for item in task_items:
        _epic, _task, st = item
        if st.get("requires_human") and st.get("error"):
            return item
    for item in task_items:
        _epic, _task, st = item
        if st.get("requires_human"):
            return item
    return task_items[0]


def _render_epic_rail(epics) -> str:
    items: list[str] = []
    for epic in epics:
        prog = epic_summary.epic_progress(epic)
        state = epic_summary.derive_epic_state(epic)
        total = prog["total"]
        archived = prog["archived"]
        active = total - archived
        states = prog.get("states", {})
        human = 0
        for task in repository.list_tasks(epic):
            if task.read_status().get("requires_human"):
                human += 1
        items.append(
            "<article class='epic-pill'>"
            f"<div><strong>{_esc(epic.epic_id)}</strong><span>{_esc(state)}</span></div>"
            f"<div class='epic-counts'><b>{archived}/{total}</b><span>已归档</span></div>"
            f"<div class='rail-metrics'><span>{active} 活跃</span><span>{human} 人工</span>"
            f"<span>{_esc(states.get('need_fix', 0))} 修复</span></div>"
            f"{_rag_badge(epic)}"
            "</article>"
        )
    return (
        "<aside class='epic-rail'>"
        "<div class='brand-block'><div class='brand-mark'>云小绘</div>"
        "<div class='rail-note'>控制台 V0.35</div></div>"
        "<div class='rail-facts'><span>127.0.0.1:18790</span>"
        "<span>5 秒局部刷新</span><span>STATUS.json 唯一写入</span></div>"
        "<div class='rail-section-title'>Epics</div>"
        f"{''.join(items)}"
        "</aside>"
    )


def _render_kanban(task_items: list[tuple[object, object, dict]]) -> str:
    grouped: dict[str, list[tuple[object, object, dict]]] = {key: [] for key, _label, _states in _LANES}
    for item in task_items:
        _epic, _task, st = item
        grouped.setdefault(_lane_for_state(st.get("state", "")), []).append(item)

    lanes: list[str] = []
    for key, label, _states in _LANES:
        cards = [_render_task_card(task, st) for _epic, task, st in grouped.get(key, [])]
        empty = "<div class='lane-empty'>无任务</div>" if not cards else ""
        lanes.append(
            f"<section class='lane lane-{key}'>"
            f"<header><span>{label}</span><b>{len(cards)}</b></header>"
            f"<div class='lane-cards'>{''.join(cards)}{empty}</div>"
            "</section>"
        )
    return (
        "<main class='kanban-shell'>"
        "<div class='topline'><div><h1>云小绘调度器 控制台</h1>"
        "<p>看板按真实状态机分组；人只通过合法按钮推进任务。</p></div>"
        "<div class='status-strip'><span>localhost</span><span>局部刷新</span><span>单任务串行</span></div></div>"
        f"<div class='kanban-board'>{''.join(lanes)}</div>"
        "<footer class='service-log'><span>服务日志</span><code>调度器后台待命；人工卡口保持挂起，等待按钮操作。</code></footer>"
        "</main>"
    )


def _button_forms(task, st: dict, compact: bool = False) -> str:
    btn_html: list[str] = []
    for action, label, need_note in _buttons_for(st):
        placeholder = _NOTE_PLACEHOLDER.get(action, "填写打回意见")
        note_input = (
            f"<input type='text' name='note' placeholder='{placeholder}' "
            f"class='note-input {'compact' if compact else ''}'>" if need_note else ""
        )
        btn_html.append(
            f"<form method='post' action='/action' class='action-form {'with-note' if need_note else ''}'>"
            f"<input type='hidden' name='task_key' value='{_esc(task.task_key)}'>"
            f"<input type='hidden' name='action' value='{action}'>"
            f"{note_input}"
            f"<button type='submit' class='btn {action}'>{label}</button></form>"
        )
    btn_html.append(
        f"<form method='get' action='/open' class='action-form'>"
        f"<input type='hidden' name='task_key' value='{_esc(task.task_key)}'>"
        f"<button type='submit' class='btn view'>打开目录</button></form>"
    )
    return "<div class='actions'>" + "".join(btn_html) + "</div>"


def _round_chips(st: dict) -> str:
    chips = []
    for key, label in (("design_round", "D"), ("review_round", "R"), ("fix_round", "F")):
        val = int(st.get(key, 0) or 0)
        if val:
            chips.append(f"<span class='chip round'>{label}{val}</span>")
    return "".join(chips)


def _render_task_card(task, st: dict) -> str:
    state = st.get("state", "?")
    reason = _human_reason(st)
    reason_html = f"<div class='reason'>{_esc(reason)}</div>" if reason else ""
    err = f"<div class='err'>错误：{_esc(st.get('error'))}</div>" if st.get("error") else ""
    figma = _figma_link(task, st)
    figma_html = f"<span class='extra link-slot'>{figma}</span>" if figma else ""
    human_class = " human" if st.get("requires_human") else ""
    error_class = " error-card" if st.get("error") else ""
    archived_class = " archived" if state in ("archived", "accepted") else ""
    assignee = st.get("assignee") or "调度器"
    title_path = task.product_path("TASK.md")
    title = task.task_id
    if title_path.exists():
        for ln in title_path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = ln.strip("# ").strip()
            if stripped:
                title = stripped[:38]
                break
    return (
        f"<article class='task-card{human_class}{error_class}{archived_class}'>"
        f"<div class='card-head'><code>{_esc(task.task_key)}</code><span class='state'>{_esc(_state_label(state))}</span></div>"
        f"<h3>{_esc(title)}</h3>"
        f"<div class='meta-row'><span class='chip assignee'>{_esc(assignee)}</span>"
        f"<span class='chip'>{'git' if st.get('is_git_repo') else 'non-git'}</span>{_round_chips(st)}</div>"
        f"<div class='verdict-row'>{_verdict_chips(st)}</div>"
        f"{_progress_html(st)}{figma_html}{err}{reason_html}"
        f"<div class='updated'>更新：{_esc(st.get('updated_at'))}</div>"
        f"{_criteria_html(task, st)}{_qa_html(st, task)}"
        f"{_button_forms(task, st, compact=True)}"
        "</article>"
    )


def _artifact_links(task, st: dict) -> str:
    links: list[str] = []
    for name in ("TASK.md", "PLAN.md", "DEV_LOG.md", "QA_LOG.md"):
        if task.product_path(name).exists():
            links.append(f"<span>{name}</span>")
    review_round = int(st.get("review_round", 0) or 0)
    if review_round:
        latest = task.review_dir(review_round)
        for name in ("CODEX_REVIEW.md", "HERMES_REVIEW.md"):
            if (latest / name).exists():
                links.append(f"<span>{name}</span>")
    fix_round = int(st.get("fix_round", 0) or 0)
    if fix_round and (task.fix_dir(fix_round) / "FIX_LOG.md").exists():
        links.append("<span>FIX_LOG.md</span>")
    if not links:
        return "<p class='muted'>暂无产物链接。</p>"
    return "<div class='artifact-list'>" + "".join(links) + "</div>"


def _render_inspector(focus) -> str:
    if focus is None:
        return "<aside class='inspector'><h2>任务详情</h2><p class='muted'>暂无任务。</p></aside>"
    _epic, task, st = focus
    state = st.get("state", "?")
    reason = _human_reason(st)
    reason_html = f"<div class='reason inspector-reason'>{_esc(reason)}</div>" if reason else ""
    qa_html = _qa_html(st, task)
    criteria_html = _criteria_html(task, st)
    fields = [
        ("state", _state_label(state)),
        ("assignee", st.get("assignee") or "调度器"),
        ("next_action", st.get("next_action") or "—"),
        ("requires_human", st.get("requires_human")),
        ("error", st.get("error") or "—"),
        ("updated_at", st.get("updated_at") or "—"),
    ]
    field_html = "".join(
        f"<div><span>{_esc(k)}</span><strong>{_esc(v)}</strong></div>" for k, v in fields
    )
    criteria_block = criteria_html or "<p class='muted'>当前状态无验收标准展示。</p>"
    qa_block = qa_html or ""
    verdict_block = _verdict_chips(st) or "<span class='muted'>暂无 review_history</span>"
    return (
        "<aside class='inspector'>"
        "<div class='inspector-eyebrow'>当前焦点</div>"
        f"<h2>{_esc(task.task_key)}</h2>"
        f"<div class='inspector-state'>{_esc(_state_label(state))}</div>"
        f"{reason_html}"
        f"<section><h3>STATUS.json 摘要</h3><div class='field-grid'>{field_html}</div></section>"
        f"<section><h3>人工操作</h3>{_button_forms(task, st)}</section>"
        f"<section><h3>验收与答疑</h3>{criteria_block}{qa_block}</section>"
        f"<section><h3>Review 留痕</h3><div class='verdict-row'>{verdict_block}</div></section>"
        f"<section><h3>产物</h3>{_artifact_links(task, st)}</section>"
        "</aside>"
    )


def _render_task_row(task, st: dict) -> str:
    """兼容旧测试命名：现在渲染为看板任务卡。"""
    return _render_task_card(task, st)


# 局部刷新脚本：每 5s 抓 /rows 替换表格，而非整页 reload。
# 关键护栏（修「展开自动缩回 / 输入被清空」）：
#  1) 正在文本框输入（document.activeElement 是 input）时跳过本次刷新，不打断提问；
#  2) 替换前记下所有展开的 <details data-dk>，替换后按 dk 恢复展开态。
_REFRESH_JS = """
(function () {
  var ROWS = 'taskrows';
  function openKeys() {
    var s = {};
    document.querySelectorAll('#' + ROWS + ' details[data-dk]').forEach(function (d) {
      if (d.open) s[d.getAttribute('data-dk')] = 1;
    });
    return s;
  }
  function restore(s) {
    document.querySelectorAll('#' + ROWS + ' details[data-dk]').forEach(function (d) {
      if (s[d.getAttribute('data-dk')]) d.open = true;
    });
  }
  function typing() {
    var el = document.activeElement;
    return el && el.tagName === 'INPUT' && el.type === 'text';
  }
  function tick() {
    if (typing()) return;                 // 正在打字，别打断
    var open = openKeys();
    fetch('/rows', { cache: 'no-store' })
      .then(function (r) { return r.text(); })
      .then(function (html) {
        if (typing()) return;             // 请求期间又开始打字，放弃替换
        var tb = document.getElementById(ROWS);
        if (tb) { tb.innerHTML = html; restore(open); }
      })
      .catch(function () {});             // 调度器重启的瞬断，忽略
  }
  setInterval(tick, 5000);
})();
"""


_PAGE_TMPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>云小绘调度器 控制台</title>
<style>
  :root {{
    --bg:#f5f6f2; --surface:#fffefa; --surface-2:#f1f3ee; --line:#dcdfd6;
    --text:#20231f; --muted:#6b7068; --faint:#8d938a; --emerald:#2f7d5b;
    --amber:#b1721b; --amber-bg:#fff7e6; --red:#b84337; --red-bg:#fff0ed;
    --slate:#46515d; --link:#315f8d; --radius:8px;
  }}
  * {{ box-sizing:border-box; }}
  body {{
    margin:0; min-height:100vh; color:var(--text);
    font-family:"Microsoft YaHei","Noto Sans SC",system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
    background:linear-gradient(180deg,#fafaf7 0%,var(--bg) 100%);
    font-size:13px;
  }}
  code, .field-grid strong {{ font-family:"Cascadia Mono","SFMono-Regular",Consolas,monospace; }}
  button, input {{ font:inherit; }}
  a {{ color:var(--link); text-decoration:none; }}
  a:hover {{ text-decoration:underline; }}
  .shell {{ min-height:100vh; padding:14px; }}
  #taskrows {{ min-height:calc(100vh - 28px); }}
  .console-grid {{
    display:grid; grid-template-columns:240px minmax(0,1fr) 340px; gap:12px;
    min-height:calc(100vh - 28px);
  }}
  .epic-rail, .kanban-shell, .inspector {{
    background:rgba(255,254,250,.92); border:1px solid var(--line); border-radius:var(--radius);
  }}
  .epic-rail {{ padding:14px; overflow:auto; }}
  .brand-block {{ border-bottom:1px solid var(--line); padding-bottom:14px; margin-bottom:14px; }}
  .brand-mark {{ font-size:22px; line-height:1; font-weight:700; letter-spacing:0; }}
  .rail-note {{ color:var(--muted); margin-top:7px; font-size:12px; }}
  .rail-facts {{ display:grid; gap:7px; margin-bottom:18px; }}
  .rail-facts span {{
    display:block; padding:7px 8px; border-radius:6px; background:var(--surface-2);
    color:var(--muted); font-size:12px;
  }}
  .rail-section-title {{ color:var(--faint); font-size:11px; margin:0 0 8px; }}
  .epic-pill {{
    padding:10px; border:1px solid var(--line); border-radius:7px; background:var(--surface);
    margin-bottom:9px;
  }}
  .epic-pill strong {{ display:block; font-size:13px; }}
  .epic-pill span {{ color:var(--muted); font-size:12px; }}
  .epic-counts {{ display:flex; align-items:baseline; gap:6px; margin-top:8px; }}
  .epic-counts b {{ font-size:20px; }}
  .rail-metrics {{ display:flex; flex-wrap:wrap; gap:5px; margin-top:8px; }}
  .rail-metrics span, .rag {{
    display:inline-flex; align-items:center; padding:3px 6px; border-radius:5px;
    background:var(--surface-2); color:var(--muted); font-size:11px;
  }}
  .rag {{ margin-top:8px; }}
  .rag.syncing {{ background:var(--amber-bg); color:var(--amber); }}
  .rag.done {{ background:#eaf5ef; color:var(--emerald); }}
  .rag.err {{ background:var(--red-bg); color:var(--red); }}
  .kanban-shell {{ display:flex; flex-direction:column; min-width:0; overflow:hidden; }}
  .topline {{
    display:flex; justify-content:space-between; gap:16px; padding:16px 18px;
    border-bottom:1px solid var(--line);
  }}
  h1 {{ margin:0; font-size:22px; line-height:1.15; letter-spacing:0; }}
  .topline p {{ margin:5px 0 0; color:var(--muted); }}
  .status-strip {{ display:flex; align-items:center; gap:6px; flex-wrap:wrap; justify-content:flex-end; }}
  .status-strip span {{
    padding:5px 8px; border-radius:6px; border:1px solid var(--line);
    color:var(--muted); background:var(--surface);
  }}
  .kanban-board {{
    display:grid; grid-template-columns:repeat(9, minmax(176px,1fr));
    gap:10px; overflow-x:auto; padding:12px; flex:1; min-height:0;
  }}
  .lane {{ background:#f7f8f4; border:1px solid var(--line); border-radius:var(--radius); min-height:100%; }}
  .lane header {{
    position:sticky; top:0; z-index:1; display:flex; justify-content:space-between;
    padding:10px 10px 8px; border-bottom:1px solid var(--line); background:#f7f8f4;
    border-radius:var(--radius) var(--radius) 0 0;
  }}
  .lane header span {{ font-weight:650; }}
  .lane header b {{ color:var(--muted); font-weight:600; }}
  .lane-acceptance header, .lane-design-gate header {{ border-left:4px solid var(--amber); padding-left:8px; }}
  .lane-progress header {{ border-left:4px solid var(--emerald); padding-left:8px; }}
  .lane-progress {{ background:#f1f7f3; }}
  .progress-row {{
    color:#1f5d44; background:#eaf5ef; border-left:3px solid var(--emerald);
    font-size:12px; margin-top:7px; padding:6px 8px; border-radius:5px; font-weight:600;
  }}
  .lane-done {{ opacity:.86; }}
  .lane-cards {{ padding:9px; display:grid; gap:9px; align-content:start; }}
  .lane-empty {{ color:var(--faint); border:1px dashed var(--line); border-radius:7px; padding:18px 10px; text-align:center; }}
  .task-card {{
    background:var(--surface); border:1px solid var(--line); border-radius:7px; padding:10px;
    transition:transform .18s ease, border-color .18s ease, background .18s ease;
  }}
  .task-card:hover {{ transform:translateY(-1px); border-color:#cbd0c5; }}
  .task-card.human {{ border-left:4px solid var(--amber); padding-left:8px; background:#fffdf7; }}
  .task-card.error-card {{ border-top:3px solid var(--red); background:#fffafa; }}
  .task-card.archived {{ background:#f5f6f3; color:#4f554d; }}
  .card-head {{ display:flex; justify-content:space-between; align-items:flex-start; gap:8px; }}
  .card-head code {{ color:#1f3d35; font-size:11px; word-break:break-all; }}
  .state {{ color:var(--muted); font-size:11px; text-align:right; }}
  .task-card h3 {{ margin:8px 0 9px; font-size:14px; line-height:1.35; font-weight:650; }}
  .meta-row, .verdict-row {{ display:flex; flex-wrap:wrap; gap:5px; margin:6px 0; }}
  .chip {{
    display:inline-flex; align-items:center; gap:3px; padding:3px 6px; border-radius:5px;
    background:var(--surface-2); color:var(--muted); font-size:11px;
  }}
  .chip.assignee {{ color:var(--slate); background:#eef1f2; }}
  .chip.round {{ color:#5a4b30; background:#f7edd9; }}
  .chip.verdict.pass {{ color:var(--emerald); background:#eaf5ef; }}
  .chip.verdict.reject {{ color:var(--red); background:var(--red-bg); }}
  .extra, .updated {{ color:var(--faint); font-size:11px; }}
  .link-slot {{ display:block; margin-top:7px; }}
  .updated {{ margin-top:8px; }}
  .err {{ color:var(--red); background:var(--red-bg); padding:7px; border-radius:6px; margin-top:7px; font-weight:600; }}
  .reason {{
    color:#5d4a25; background:var(--amber-bg); border-left:3px solid var(--amber);
    font-size:12px; margin-top:7px; line-height:1.5; padding:7px 8px; border-radius:5px;
  }}
  .crit, .qa {{ margin-top:7px; max-width:100%; font-size:12px; }}
  .crit summary, .qa summary {{ cursor:pointer; color:var(--slate); font-weight:650; }}
  .crit pre, .qa pre.a {{
    white-space:pre-wrap; background:#f2f4ef; padding:8px; border-radius:6px;
    font-size:12px; line-height:1.55; margin:6px 0 0;
  }}
  .qa.pending {{ color:var(--amber); background:var(--amber-bg); padding:7px; border-radius:6px; }}
  .qa .q {{ color:var(--muted); margin:5px 0; }}
  .actions {{ display:flex; flex-wrap:wrap; gap:6px; margin-top:9px; }}
  .action-form {{ display:flex; flex-wrap:wrap; gap:5px; align-items:center; }}
  .action-form.with-note {{ width:100%; }}
  .note-input {{
    min-width:160px; flex:1; border:1px solid var(--line); border-radius:6px;
    padding:6px 7px; background:#fff; color:var(--text);
  }}
  .note-input:focus {{ outline:2px solid #d8b36f; border-color:var(--amber); }}
  .btn {{
    border:1px solid transparent; border-radius:6px; padding:6px 9px; cursor:pointer;
    color:#fff; font-size:12px; line-height:1; min-height:28px; transition:transform .16s ease, opacity .16s ease;
  }}
  .btn:hover {{ opacity:.92; }}
  .btn:active {{ transform:translateY(1px); }}
  .btn:focus-visible {{ outline:2px solid #9fc2ad; outline-offset:2px; }}
  .accept, .design_accept {{ background:var(--emerald); }}
  .reject, .design_reject {{ background:var(--amber); }}
  .pause {{ background:#758079; }} .resume {{ background:#486e92; }} .ask {{ background:#287466; }}
  .archive {{ background:#5d6470; }} .view {{ background:#343b43; }}
  .service-log {{
    display:flex; gap:10px; align-items:center; border-top:1px solid var(--line);
    padding:9px 14px; color:var(--muted); background:#fbfbf8;
  }}
  .service-log span {{ font-weight:650; color:var(--text); }}
  .service-log code {{ color:var(--muted); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }}
  .inspector {{ padding:14px; overflow:auto; }}
  .inspector-eyebrow {{ color:var(--faint); font-size:11px; margin-bottom:6px; }}
  .inspector h2 {{ font-size:16px; line-height:1.3; margin:0 0 8px; word-break:break-all; }}
  .inspector h3 {{ font-size:12px; margin:0 0 8px; color:var(--muted); font-weight:650; }}
  .inspector section {{ border-top:1px solid var(--line); padding-top:12px; margin-top:12px; }}
  .inspector-state {{
    display:inline-flex; padding:5px 7px; border-radius:6px; background:var(--surface-2);
    color:var(--muted); font-size:12px;
  }}
  .inspector-reason {{ margin-top:10px; }}
  .field-grid {{ display:grid; gap:6px; }}
  .field-grid div {{ display:grid; grid-template-columns:108px minmax(0,1fr); gap:8px; align-items:start; }}
  .field-grid span {{ color:var(--faint); }}
  .field-grid strong {{ font-size:12px; word-break:break-word; font-weight:500; }}
  .artifact-list {{ display:flex; flex-wrap:wrap; gap:6px; }}
  .artifact-list span {{ padding:5px 7px; border-radius:6px; background:var(--surface-2); color:var(--slate); font-size:12px; }}
  .muted {{ color:var(--faint); }}
  .empty-workbench .kanban-shell {{ align-items:center; justify-content:center; }}
  .empty-state {{ padding:32px; text-align:center; }}
  @media (max-width:1180px) {{
    .console-grid {{ grid-template-columns:210px minmax(0,1fr); }}
    .inspector {{ grid-column:1 / -1; max-height:none; }}
  }}
  @media (max-width:760px) {{
    .shell {{ padding:8px; }}
    .console-grid {{ display:block; }}
    .epic-rail, .kanban-shell, .inspector {{ margin-bottom:10px; }}
    .topline {{ display:block; }}
    .status-strip {{ justify-content:flex-start; margin-top:10px; }}
    .kanban-board {{ grid-template-columns:none; grid-auto-flow:column; grid-auto-columns:minmax(260px,88vw); }}
  }}
</style></head>
<body>
  <div class="shell">
    <section id="taskrows">
      {rows}
    </section>
  </div>
  <script>{refresh_js}</script>
</body></html>
"""


def _open_dir(path: Path) -> None:
    """在系统文件管理器打开目录（Windows: explorer）。"""
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # noqa: SIM115
        elif sys.platform == "darwin":
            subprocess.run(["open", str(path)])
        else:
            subprocess.run(["xdg-open", str(path)])
    except Exception as e:
        log.warning("打开目录失败 %s: %s", path, e)


class ConsoleHandler(BaseHTTPRequestHandler):
    host = "127.0.0.1"
    port = 18790

    def log_message(self, fmt, *args):  # 静音默认 stderr 日志
        log.debug("HTTP %s", fmt % args)

    def _send_html(self, body: str, code: int = 200):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location: str = "/"):
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._send_html(_render_page(self.host, self.port))
        elif parsed.path == "/rows":
            # 局部刷新：只回表体行 HTML（无表头/外壳），供前端 JS fetch 后替换 tbody
            self._send_html(_render_rows())
        elif parsed.path == "/open":
            qs = urllib.parse.parse_qs(parsed.query)
            key = (qs.get("task_key") or [""])[0]
            t = repository.find_task_by_key(key)
            if t:
                _open_dir(t.dir)
            self._redirect("/")
        else:
            self._send_html("<h1>404</h1>", 404)

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/action":
            self._send_html("<h1>404</h1>", 404)
            return
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8")
        form = urllib.parse.parse_qs(body)
        key = (form.get("task_key") or [""])[0]
        action = (form.get("action") or [""])[0]
        note = (form.get("note") or [""])[0]
        epic_id, _, task_id = key.partition("/")
        try:
            actions.apply_action(epic_id, task_id, action, note=note)
            log.info("控制台动作成功: %s %s", key, action)
        except actions.ActionError as e:
            log.warning("控制台动作失败: %s %s -> %s", key, action, e)
        self._redirect("/")


def make_server(host: str, port: int) -> ThreadingHTTPServer:
    ConsoleHandler.host = host
    ConsoleHandler.port = port
    return ThreadingHTTPServer((host, port), ConsoleHandler)


def serve_in_thread(host: str, port: int) -> ThreadingHTTPServer:
    """在后台线程启动控制台服务，返回 server（调用方可 shutdown）。"""
    server = make_server(host, port)
    t = threading.Thread(target=server.serve_forever, daemon=True, name="console")
    t.start()
    log.info("控制台已启动: http://%s:%s", host, port)
    return server
