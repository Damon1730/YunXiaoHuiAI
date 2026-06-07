"""B：Epic 归档后自动同步个人 RAG（damon-personal-archive-sync skill）。

当一个 Epic 全部子任务 archived 且已生成 SUMMARY.md，调度器(无人值守)
在后台线程拉起 claude.cmd，喂一条指令让它执行 damon-personal-archive-sync
skill，把这份 SUMMARY 同步进个人档案库 Markdown + AnythingLLM RAG。

异步化（避免阻塞主循环）：
- 同步在后台线程跑，sync_pending 立即返回，主循环不被 4~5 分钟的归档卡住。
- 后台线程只“跑 Claude + 把结果塞进内存队列”，绝不直接写 EPIC_STATUS.json
  （守住 A10.1：状态文件唯一写入者是主循环）。主循环每轮调 reap_finished
  回收已完成线程的结果并回写状态。
- rag_sync_state 字段：syncing / done / error，供控制台显示同步进度。
- has_inflight() 供 orchestrator 判退：有归档在途时不退出进程，否则进程一死
  会把后台线程连同归档一起带走。

安全/护栏：
- 幂等：rag_sync_state==done（rag_synced_at 有值）后不再重复拉起 Claude。
- 不自动重发：失败记 rag_sync_error + state=error，本进程不在轮询里反复拉
  Claude（避免无人值守下死循环烧 token）。清 rag_sync_error/state 后下轮重试。
- 不碰密钥：指令只让 skill 读环境变量自行处理，调度器不传、不记 key。
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

from scheduler.config import Config
from scheduler.logger import get_logger
from scheduler import status_store
from scheduler.repository import EpicRef, list_epics

log = get_logger()

# 在途归档线程登记：epic_id -> _SyncJob。仅本进程内存，进程退出即失效（故 has_inflight 判退）。
_jobs: dict[str, "_SyncJob"] = {}
_lock = threading.Lock()


class _SyncJob:
    """一个 Epic 的后台归档任务：线程跑 Claude，结果落 result（不碰状态文件）。"""

    def __init__(self, epic_id: str):
        self.epic_id = epic_id
        self.thread: threading.Thread | None = None
        self.result: tuple[bool, str] | None = None  # (ok, detail)，线程结束后填

    @property
    def done(self) -> bool:
        return self.result is not None


def _build_prompt(epic: EpicRef) -> str:
    """组装喂给 Claude 的归档指令：明确触发 skill + 锁定本 Epic 的 SUMMARY。"""
    summary_path = epic.summary_path
    return (
        f"归档刚刚的内容。\n\n"
        f"请执行 damon-personal-archive-sync skill，把云小绘调度器 "
        f"{epic.epic_id} 这个大任务的完成结论归档到个人档案库并同步 AnythingLLM RAG。\n"
        f"权威事实源是这份自动生成的大任务纪要（请读取其内容作为归档素材）：\n"
        f"{summary_path}\n\n"
        f"要点：这是一次已完成并验收归档的 Epic 收口结论，按 skill 的路由选择"
        f"最合适的 Markdown 文档落盘，补充检索关键词，再同步 RAG。"
        f"不要导入任何密钥/token/.env/原始日志。完成后简述改动了哪些文件。"
    )


def _needs_sync(epic: EpicRef) -> bool:
    """该 Epic 是否需要新起同步：全归档 + 有 SUMMARY + 未完成/未在途/无残留失败。"""
    if not epic.summary_path.exists():
        return False
    if not epic.status_path.exists():
        return False
    es = status_store.read_status(epic.status_path)
    if es.get("state") != "epic_done":
        return False
    if es.get("rag_synced_at"):          # 已成功同步：幂等跳过
        return False
    if es.get("rag_sync_error"):         # 上次失败：不自动重发，等人工清标记
        return False
    if es.get("rag_sync_state") == "syncing":  # 已在途：不重复起线程
        return False
    return True


def _mark(epic: EpicRef, **fields) -> None:
    """把同步结果回写 EPIC_STATUS.json（状态文件唯一写入仍走 status_store）。"""
    es = status_store.read_status(epic.status_path)
    es.update(**fields)
    status_store.write_status(epic.status_path, es)


def _run_claude_archive(prompt: str, cfg: Config) -> tuple[bool, str]:
    """拉起 claude.cmd 执行归档 skill。prompt 经 stdin 喂入（同 agent_runner 契约）。

    返回 (是否成功, 详情摘要)。
    """
    cmd = [cfg.agent_exec("claude"), "-p", *cfg.archive_sync_extra_args]
    log.info("拉起 Claude 归档 skill: %s (timeout=%ss)", " ".join(cmd), cfg.archive_sync_timeout)
    # 同 run_claude：覆盖父进程继承的 ANTHROPIC_*，让归档用调度器自己的认证身份
    overlay = cfg.claude_env()
    child_env = None
    if overlay:
        child_env = os.environ.copy()
        child_env.update(overlay)
    try:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", env=child_env,
        )
    except (FileNotFoundError, OSError) as e:
        return False, f"launch_error: {e}"
    try:
        out, err = proc.communicate(input=prompt, timeout=cfg.archive_sync_timeout)
    except subprocess.TimeoutExpired:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            proc.kill()
        return False, "timeout: 归档 skill 执行超时被杀"
    if proc.returncode != 0:
        return False, f"nonzero_exit rc={proc.returncode} {(err or out or '')[:500]}"
    return True, (out or "")[:500]


def sync_pending(cfg: Config) -> int:
    """异步入口（主循环每轮调）：先回收已完成的后台归档，再为新合格 Epic 起线程。

    立即返回，绝不阻塞主循环。返回本轮“新起的”后台归档数。
    只应由主循环调用，绝不在控制台渲染里调用。
    """
    if not cfg.archive_sync_enabled:
        return 0
    reap_finished()  # 先回写已完成线程的结果
    started = 0
    for epic in list_epics():
        with _lock:
            if epic.epic_id in _jobs:   # 已在途
                continue
        if not _needs_sync(epic):
            continue
        _start_job(epic, cfg)
        started += 1
    return started


def _start_job(epic: EpicRef, cfg: Config) -> None:
    """标记 syncing 并起后台线程跑归档（线程只填 job.result，不写状态文件）。"""
    _mark(epic, rag_sync_state="syncing",
          rag_sync_started_at=datetime.now().isoformat(timespec="seconds"))
    log.info("[%s] Epic 已全归档，后台同步个人 RAG…（不阻塞主循环）", epic.epic_id)
    job = _SyncJob(epic.epic_id)
    prompt = _build_prompt(epic)

    def _worker():
        job.result = _run_claude_archive(prompt, cfg)

    t = threading.Thread(target=_worker, name=f"archive-sync-{epic.epic_id}", daemon=True)
    job.thread = t
    with _lock:
        _jobs[epic.epic_id] = job
    t.start()


def reap_finished() -> int:
    """回收已结束的后台归档线程，把结果回写 EPIC_STATUS.json。返回回收数。

    在主循环线程里调用 -> 状态写入仍由主循环单线程完成（守住 A10.1）。
    """
    done_ids: list[str] = []
    with _lock:
        for eid, job in _jobs.items():
            if job.done:
                done_ids.append(eid)
    reaped = 0
    for eid in done_ids:
        with _lock:
            job = _jobs.pop(eid, None)
        if job is None or job.result is None:
            continue
        ok, detail = job.result
        epic = _find_epic(eid)
        if epic is None:
            log.warning("归档回收：找不到 Epic %s，丢弃结果", eid)
            continue
        if ok:
            _mark(epic, rag_sync_state="done",
                  rag_synced_at=datetime.now().isoformat(timespec="seconds"),
                  rag_sync_error=None, rag_sync_detail=detail)
            log.info("[%s] 个人 RAG 同步完成", eid)
        else:
            _mark(epic, rag_sync_state="error", rag_sync_error=detail)
            log.warning("[%s] 个人 RAG 同步失败（不自动重发，清 rag_sync_error 后下轮重试）: %s",
                        eid, detail)
        reaped += 1
    return reaped


def has_inflight() -> bool:
    """是否还有归档在后台跑（供 orchestrator 判退：在途则不退出进程）。"""
    with _lock:
        return len(_jobs) > 0


def _find_epic(epic_id: str) -> EpicRef | None:
    for epic in list_epics():
        if epic.epic_id == epic_id:
            return epic
    return None
