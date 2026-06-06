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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from scheduler.logger import get_logger
from scheduler import repository, actions, epic_summary, status_store

log = get_logger()

# 状态 -> 中文展示
_STATE_CN = {
    "new": "新建", "need_design": "待设计", "design_done": "设计完成",
    "design_acceptance": "待审设计",
    "ready_to_build": "待开发", "build_done": "开发完成",
    "need_review": "待双审", "review_done": "双审完成",
    "need_fix": "待修复", "fix_done": "修复完成",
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
    return f"<a href='{_esc(url)}' target='_blank'>🎨 Figma 设计稿</a>"


def _verdict_badges(st: dict) -> str:
    """展示每轮 review 的 verdict 留痕。"""
    history = st.get("review_history", [])
    if not history:
        return ""
    parts = []
    for h in history:
        items = " ".join(
            f"{k}:{'✅' if v == 'pass' else '❌'}{v}"
            for k, v in h.items() if k != "round"
        )
        parts.append(f"r{h.get('round')}[{items}]")
    return _esc(" ".join(parts))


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
        return f"⚠️ 异常刹车 · {reason} 👉 {howto}"
    # 无 error = 正常卡口
    state = st.get("state")
    reason = _NORMAL_GATE_REASON.get(state, "流程到达人工卡口，等你操作。")
    return f"⏳ 正常卡口 · {reason}"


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
        f"<details class='crit' data-dk='{dk}'><summary>📋 验收标准（点开逐条对照）</summary>"
        f"<pre>{_esc(body)}</pre></details>"
    )


def _qa_html(st: dict, task) -> str:
    """展示待答提问 + 最近一次问答（答疑旁路留痕）。"""
    parts: list[str] = []
    pending = st.get("pending_question")
    if pending:
        parts.append(
            f"<div class='qa pending'>⌛ 已提交问题，等调度器答疑中："
            f"{_esc(pending.get('text', ''))}</div>"
        )
    last = st.get("last_qa")
    if last:
        tag = "✅" if last.get("ok") else "⚠️"
        dk = _esc(f"qa:{task.task_key}")
        parts.append(
            f"<details class='qa' data-dk='{dk}'><summary>"
            f"💬 最近答疑 {tag}（{_esc(last.get('assignee'))} · {_esc(last.get('answered_at'))}）</summary>"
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
        return f"<span class='rag syncing'>⏳ RAG 同步中…（{_esc(started)} 起，后台进行，不阻塞）</span>"
    if state == "done" or es.get("rag_synced_at"):
        return f"<span class='rag done'>✅ RAG 已同步（{_esc(es.get('rag_synced_at'))}）</span>"
    if state == "error" or es.get("rag_sync_error"):
        return (f"<span class='rag err'>⚠️ RAG 同步失败：{_esc(es.get('rag_sync_error'))} "
                f"（不自动重发，清 rag_sync_error/rag_sync_state 后下轮重试）</span>")
    return ""


def _render_rows() -> str:
    """渲染表头之外的所有任务行（含 epic 分组），供整页渲染与 /rows 局部刷新共用。"""
    epic_summary.update_epics()  # 刷新前先更新 epic 进度/SUMMARY
    rows: list[str] = []
    epics = repository.list_epics()
    for epic in epics:
        prog = epic_summary.epic_progress(epic)
        rows.append(
            f"<tr class='epic'><td colspan='6'><b>{_esc(epic.epic_id)}</b> "
            f"— {_esc(epic_summary.derive_epic_state(epic))} "
            f"（{prog['archived']}/{prog['total']} 已归档）{_rag_badge(epic)}</td></tr>"
        )
        for task in repository.list_tasks(epic):
            st = task.read_status()
            rows.append(_render_task_row(task, st))
    if not epics:
        rows.append("<tr><td colspan='6'>暂无任务。请用 import_plan.py 导入计划，或 create_task.py 建任务。</td></tr>")
    return "\n".join(rows)


def _render_page(host: str, port: int) -> str:
    """服务端渲染整页 HTML（JS 局部刷新，不整页 reload，保住折叠/输入态）。"""
    return _PAGE_TMPL.format(host=host, port=port, rows=_render_rows(), refresh_js=_REFRESH_JS)


def _render_task_row(task, st: dict) -> str:
    state = st.get("state", "?")
    human = "🛑 需人工" if st.get("requires_human") else ""
    reason = _human_reason(st)
    reason_html = f"<div class='reason'>{_esc(reason)}</div>" if reason else ""
    err = f"<span class='err'>{_esc(st.get('error'))}</span>" if st.get("error") else ""
    figma = _figma_link(task, st)
    verdicts = _verdict_badges(st)
    extra = " ".join(x for x in (figma, verdicts) if x)

    btn_html = []
    for action, label, need_note in _buttons_for(st):
        placeholder = _NOTE_PLACEHOLDER.get(action, "填写打回意见")
        note_input = (
            f"<input type='text' name='note' placeholder='{placeholder}' "
            "style='width:200px;margin-right:4px'>" if need_note else ""
        )
        btn_html.append(
            f"<form method='post' action='/action' style='display:inline'>"
            f"<input type='hidden' name='task_key' value='{_esc(task.task_key)}'>"
            f"<input type='hidden' name='action' value='{action}'>"
            f"{note_input}"
            f"<button type='submit' class='btn {action}'>{label}</button></form>"
        )
    view = (
        f"<form method='get' action='/open' style='display:inline'>"
        f"<input type='hidden' name='task_key' value='{_esc(task.task_key)}'>"
        f"<button type='submit' class='btn view'>打开目录</button></form>"
    )
    criteria_html = _criteria_html(task, st)
    qa_html = _qa_html(st, task)
    return (
        f"<tr><td>{_esc(task.task_key)}</td>"
        f"<td>{_esc(_state_label(state))}<br><span class='extra'>{extra}</span></td>"
        f"<td>{_esc(st.get('assignee'))}</td>"
        f"<td>{human} {err}{reason_html}{criteria_html}{qa_html}</td>"
        f"<td>{_esc(st.get('updated_at'))}</td>"
        f"<td>{''.join(btn_html)} {view}</td></tr>"
    )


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
<title>云小绘调度器 控制台</title>
<style>
  body {{ font-family: "Microsoft YaHei", sans-serif; margin: 24px; background:#f7f8fa; color:#222; }}
  h1 {{ font-size: 20px; }}
  .sub {{ color:#888; font-size:12px; margin-bottom:16px; }}
  table {{ border-collapse: collapse; width: 100%; background:#fff; }}
  th, td {{ border:1px solid #e3e6ea; padding:8px 10px; text-align:left; font-size:13px; vertical-align:top; }}
  th {{ background:#f0f2f5; }}
  tr.epic td {{ background:#eef3ff; font-size:14px; }}
  .rag {{ margin-left:10px; font-size:12px; padding:2px 8px; border-radius:10px; }}
  .rag.syncing {{ background:#fef5e7; color:#b9770e; }}
  .rag.done {{ background:#eafaf1; color:#1e8449; }}
  .rag.err {{ background:#fdecea; color:#c0392b; }}
  .err {{ color:#c0392b; font-weight:bold; }}
  .reason {{ color:#555; font-size:12px; margin-top:4px; line-height:1.5; max-width:420px; }}
  .crit {{ margin-top:6px; max-width:440px; }}
  .crit summary {{ cursor:pointer; color:#2c3e50; font-size:12px; font-weight:bold; }}
  .crit pre {{ white-space:pre-wrap; background:#f4f6f8; padding:8px; border-radius:4px; font-size:12px; line-height:1.5; margin:6px 0 0; }}
  .qa {{ margin-top:6px; max-width:440px; font-size:12px; }}
  .qa.pending {{ color:#b9770e; }}
  .qa summary {{ cursor:pointer; color:#2980b9; }}
  .qa .q {{ color:#555; margin:4px 0; }}
  .qa pre.a {{ white-space:pre-wrap; background:#eef6ff; padding:8px; border-radius:4px; line-height:1.5; margin:0; }}
  .extra {{ color:#888; font-size:11px; }}
  .btn {{ border:none; border-radius:4px; padding:4px 10px; margin:2px; cursor:pointer; color:#fff; font-size:12px; }}
  .accept, .design_accept {{ background:#27ae60; }}
  .reject, .design_reject {{ background:#e67e22; }}
  .pause {{ background:#7f8c8d; }} .resume {{ background:#2980b9; }} .ask {{ background:#16a085; }}
  .archive {{ background:#8e44ad; }} .view {{ background:#34495e; }}
</style></head>
<body>
  <h1>云小绘调度器 控制台 V0.2</h1>
  <div class="sub">本机 {host}:{port} · 每 5 秒局部刷新（不打断展开/输入）· 调度器是 STATUS.json 唯一写入者</div>
  <table id="tasktable">
    <thead><tr><th>任务(task_key)</th><th>状态</th><th>执行方</th><th>人工/异常</th><th>更新时间</th><th>操作</th></tr></thead>
    <tbody id="taskrows">
    {rows}
    </tbody>
  </table>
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

