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
from scheduler import repository, actions, epic_summary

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
        btns += [("resume", "继续任务", False)]  # 不跳状态，只松刹车重跑（E8.11）
    else:
        if state not in ("archived", "blocked"):
            btns += [("pause", "暂停任务", False)]
    return btns


def _render_page(host: str, port: int) -> str:
    """服务端渲染整页 HTML（含 meta refresh 自动刷新）。"""
    epic_summary.update_epics()  # 刷新前先更新 epic 进度/SUMMARY
    rows = []
    epics = repository.list_epics()
    for epic in epics:
        prog = epic_summary.epic_progress(epic)
        rows.append(
            f"<tr class='epic'><td colspan='6'><b>{_esc(epic.epic_id)}</b> "
            f"— {_esc(epic_summary.derive_epic_state(epic))} "
            f"（{prog['archived']}/{prog['total']} 已归档）</td></tr>"
        )
        for task in repository.list_tasks(epic):
            st = task.read_status()
            rows.append(_render_task_row(task, st))
    if not epics:
        rows.append("<tr><td colspan='6'>暂无任务。请用 import_plan.py 导入计划，或 create_task.py 建任务。</td></tr>")

    return _PAGE_TMPL.format(host=host, port=port, rows="\n".join(rows))


def _render_task_row(task, st: dict) -> str:
    state = st.get("state", "?")
    human = "🛑 需人工" if st.get("requires_human") else ""
    err = f"<span class='err'>{_esc(st.get('error'))}</span>" if st.get("error") else ""
    figma = _figma_link(task, st)
    verdicts = _verdict_badges(st)
    extra = " ".join(x for x in (figma, verdicts) if x)

    btn_html = []
    for action, label, need_note in _buttons_for(st):
        note_input = (
            "<input type='text' name='note' placeholder='填写打回意见' "
            "style='width:160px;margin-right:4px'>" if need_note else ""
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
    return (
        f"<tr><td>{_esc(task.task_key)}</td>"
        f"<td>{_esc(_state_label(state))}<br><span class='extra'>{extra}</span></td>"
        f"<td>{_esc(st.get('assignee'))}</td>"
        f"<td>{human} {err}</td>"
        f"<td>{_esc(st.get('updated_at'))}</td>"
        f"<td>{''.join(btn_html)} {view}</td></tr>"
    )


_PAGE_TMPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="5">
<title>云小绘调度器 控制台</title>
<style>
  body {{ font-family: "Microsoft YaHei", sans-serif; margin: 24px; background:#f7f8fa; color:#222; }}
  h1 {{ font-size: 20px; }}
  .sub {{ color:#888; font-size:12px; margin-bottom:16px; }}
  table {{ border-collapse: collapse; width: 100%; background:#fff; }}
  th, td {{ border:1px solid #e3e6ea; padding:8px 10px; text-align:left; font-size:13px; vertical-align:top; }}
  th {{ background:#f0f2f5; }}
  tr.epic td {{ background:#eef3ff; font-size:14px; }}
  .err {{ color:#c0392b; font-weight:bold; }}
  .extra {{ color:#888; font-size:11px; }}
  .btn {{ border:none; border-radius:4px; padding:4px 10px; margin:2px; cursor:pointer; color:#fff; font-size:12px; }}
  .accept, .design_accept {{ background:#27ae60; }}
  .reject, .design_reject {{ background:#e67e22; }}
  .pause {{ background:#7f8c8d; }} .resume {{ background:#2980b9; }}
  .archive {{ background:#8e44ad; }} .view {{ background:#34495e; }}
</style></head>
<body>
  <h1>云小绘调度器 控制台 V0.2</h1>
  <div class="sub">本机 {host}:{port} · 每 5 秒自动刷新 · 调度器是 STATUS.json 唯一写入者</div>
  <table>
    <tr><th>任务(task_key)</th><th>状态</th><th>执行方</th><th>人工/异常</th><th>更新时间</th><th>操作</th></tr>
    {rows}
  </table>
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

