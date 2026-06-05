"""云小绘调度器 主入口 (V0.2)

双击 / 命令行启动：
    python orchestrator.py            # 启动调度器 + 本地 HTML 控制台
    python orchestrator.py --selftest # S0 自检：验证目录、配置、STATUS 原子读写

依据 2026-06-04/05 会议纪要 附录 E8 + F 冻结协议（V0.2 完整闭环）。
任务导入用 import_plan.py（计划.md），单任务快捷用 create_task.py。
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

from scheduler.config import Config, EPICS_DIR, LOGS_DIR, TEMPLATES_DIR, ROOT_DIR
from scheduler.logger import setup_logging
from scheduler import status_store, engine, console, epic_summary, repository


def selftest() -> int:
    """S0 验收：目录就绪、配置可读、STATUS.json 原子读写正常。"""
    cfg = Config.load()
    log = setup_logging(cfg.log_dir, cfg.log_level)
    log.info("=== S0 自检开始 ===")

    ok = True

    # 1) 目录结构
    for d in (EPICS_DIR, TEMPLATES_DIR, LOGS_DIR):
        if d.exists():
            log.info("目录存在: %s", d)
        else:
            log.error("目录缺失: %s", d)
            ok = False

    # 2) 配置项可读
    log.info(
        "配置读取: poll=%ss, console=%s:%s, claude=%s",
        cfg.poll_interval_sec,
        cfg.console_host,
        cfg.console_port,
        cfg.agent_exec("claude"),
    )

    # 3) STATUS.json 原子读写往返
    with tempfile.TemporaryDirectory() as tmp:
        sp = Path(tmp) / "STATUS.json"
        s = status_store.new_status(
            task_id="TASK-SELFTEST", epic_id="EPIC-0000", project_path=str(ROOT_DIR)
        )
        status_store.write_status(sp, s)
        back = status_store.read_status(sp)
        if back["task_id"] == "TASK-SELFTEST" and back["updated_at"]:
            log.info("STATUS 原子读写往返: OK (updated_at=%s)", back["updated_at"])
        else:
            log.error("STATUS 原子读写往返: 失败 -> %s", back)
            ok = False

        # 字段完整性
        missing = set(status_store.DEFAULT_STATUS) - set(back)
        if missing:
            log.error("STATUS 字段缺失: %s", missing)
            ok = False

    log.info("=== S0 自检结果: %s ===", "通过" if ok else "失败")
    return 0 if ok else 1


def _pending_human(cfg: Config) -> int:
    """统计当前 requires_human=True 的任务数（待许先生点按钮）。"""
    n = 0
    for t in repository.all_tasks():
        if t.read_status().get("requires_human"):
            n += 1
    return n


def _all_settled(cfg: Config) -> bool:
    """是否所有任务都到达终态且无人工待办（A10.4 退出条件①）。

    无任务时返回 False：保持控制台可见，等许先生创建任务或主动 Ctrl+C。
    """
    from scheduler import state_machine as sm
    tasks = repository.all_tasks()
    if not tasks:
        return False
    for t in tasks:
        st = t.read_status()
        if st.get("requires_human"):
            return False
        if not sm.is_terminal(st.get("state", "")):
            return False
    return True


def run() -> int:
    """启动调度器主循环 + 本地 HTML 控制台（A10.4 语义）。

    - 起 localhost 控制台 + 自动开浏览器。
    - 循环把能自动推进的任务跑到底。
    - 遇 requires_human（验收/超时/闸门未过）不退出，挂服务等按钮。
    - 退出条件：所有任务终态且无人工待办，或许先生 Ctrl+C。
    """
    cfg = Config.load()
    log = setup_logging(cfg.log_dir, cfg.log_level)
    log.info("云小绘调度器 V0.2 启动")

    server = console.serve_in_thread(cfg.console_host, cfg.console_port)
    url = f"http://{cfg.console_host}:{cfg.console_port}"
    if cfg.auto_open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    log.info("控制台地址: %s", url)

    poll = cfg.poll_interval_sec
    try:
        while True:
            # 把所有能自动推进的任务一路跑到底（多轮直到无变化）
            while engine.tick(cfg) > 0:
                pass
            epic_summary.update_epics()

            pending = _pending_human(cfg)
            if _all_settled(cfg):
                log.info("所有任务到达终态且无人工待办，调度器退出。")
                break
            if pending:
                log.info("有 %d 个任务待人工处理，挂起控制台等待操作…", pending)
            time.sleep(poll)
    except KeyboardInterrupt:
        log.info("收到 Ctrl+C，调度器退出。")
    finally:
        server.shutdown()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="云小绘调度器 V0.2")
    parser.add_argument(
        "--selftest", action="store_true", help="运行 S0 自检后退出"
    )
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest()
    return run()


if __name__ == "__main__":
    sys.exit(main())
