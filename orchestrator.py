"""云小绘调度器 主入口 (V0.2)

双击 / 命令行启动：
    python orchestrator.py            # 启动调度器 + 本地 HTML 控制台
    python orchestrator.py --selftest # S0 自检：验证目录、配置、STATUS 原子读写

依据 2026-06-04/05 会议纪要 附录 E8 + F 冻结协议（V0.2 完整闭环）。
任务导入用 import_plan.py（计划.md），单任务快捷用 create_task.py。
"""

from __future__ import annotations

import argparse
import atexit
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

from scheduler.config import Config, EPICS_DIR, LOGS_DIR, TEMPLATES_DIR, ROOT_DIR
from scheduler.logger import setup_logging
from scheduler import (
    status_store, engine, console, epic_summary, repository, archive_sync,
    single_instance,
)

LOCK_PATH = ROOT_DIR / ".orchestrator.lock"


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

    # D2 单实例锁：启动第一步。已有实例运行则立即退出，绝不再起一个去抢任务。
    # 同时传 agent 可执行名给锁模块，供 D7 重启时核验孤儿身份、防误杀无关进程。
    exec_names = set()
    for agent in ("claude", "codex", "hermes"):
        try:
            exec_names.add(Path(cfg.agent_exec(agent)).name)
        except KeyError:
            pass
    try:
        single_instance.acquire(LOCK_PATH, cfg.console_port, exec_names=exec_names)
    except single_instance.AlreadyRunning as e:
        msg = (
            "\n" + "=" * 56 + "\n"
            f"  ⚠ {e}\n"
            "  本机已有一个调度器在跑，不再启动第二个（防互相抢任务/互相杀）。\n"
            "  要操作请打开上面的控制台地址；要重启请先停掉在跑的那个。\n"
            + "=" * 56 + "\n"
        )
        print(msg, flush=True)
        log.warning("检测到已有实例运行，本进程退出：%s", e)
        return 3
    # D7：进程退出兜底回收名下子进程 + 删锁（异常崩溃也走 atexit）。
    atexit.register(single_instance.release)

    log.info("云小绘调度器 V0.4 启动")

    server = console.serve_in_thread(cfg.console_host, cfg.console_port)
    url = f"http://{cfg.console_host}:{cfg.console_port}"

    # A：启动后在终端醒目打印控制台地址。webbrowser.open 在某些环境会静默失败
    # （返回 False 或抛异常），以前被 except:pass 吞掉，用户只见终端没动静、
    # 浏览器没弹，误以为“启动失败”。这里把结果显式告知，并始终打印手动地址。
    opened = False
    if cfg.auto_open_browser:
        try:
            opened = webbrowser.open(url)
        except Exception as e:
            log.warning("自动打开浏览器失败: %s", e)
    banner = (
        "\n" + "=" * 56 + "\n"
        f"  云小绘调度器控制台已就绪\n"
        f"  👉 {url}\n"
        + ("  （浏览器应已自动打开；若没有，请手动复制上面地址）\n"
           if opened else
           "  ⚠ 浏览器未自动打开，请手动在浏览器输入上面地址\n")
        + "  本窗口为调度器服务，请勿关闭；停止请按 Ctrl+C\n"
        + "=" * 56 + "\n"
    )
    print(banner, flush=True)
    log.info("控制台地址: %s (auto_open=%s)", url, opened)

    poll = cfg.poll_interval_sec
    settled_logged = False  # “已全部完成、待命中”只记一次日志，避免每轮刷屏
    try:
        while True:
            # 把所有能自动推进的任务一路跑到底（多轮直到无变化）
            while engine.tick(cfg) > 0:
                pass
            epic_summary.update_epics()
            # B：Epic 全归档后异步同步个人 RAG（后台线程，不阻塞主循环；只在主循环调用）
            archive_sync.sync_pending(cfg)

            pending = _pending_human(cfg)
            # 常驻语义：双击启动即后台待命，干完所有活也不退出，只随时等新任务/验收，
            # 直到许先生 Ctrl+C 或点停止脚本。（去掉旧的“全部完成即退出”break）
            if _all_settled(cfg) and not archive_sync.has_inflight():
                if not settled_logged:
                    log.info("所有任务已完成，调度器后台待命中（随时可加新任务；停止请 Ctrl+C / 停止脚本）。")
                    settled_logged = True
            else:
                settled_logged = False  # 又有活了，下次空闲时重新记一次
                if archive_sync.has_inflight():
                    log.info("仍有 Epic 归档在后台同步中，保持运行等待其完成…")
                if pending:
                    log.info("有 %d 个任务待人工处理，挂起控制台等待操作…", pending)
            time.sleep(poll)
    except KeyboardInterrupt:
        log.info("收到 Ctrl+C，调度器退出。")
    finally:
        server.shutdown()
        single_instance.release()  # 正常退出路径：reap 子进程 + 删锁（与 atexit 幂等）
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
