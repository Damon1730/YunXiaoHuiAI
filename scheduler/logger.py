"""日志框架：控制台 + 文件双输出，按天滚动到 logs/。"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path

_CONFIGURED = False


def setup_logging(log_dir: Path, level: str = "INFO") -> logging.Logger:
    """初始化根 logger，输出到控制台和 logs/orchestrator_YYYY-MM-DD.log。

    幂等：多次调用只配置一次。
    """
    global _CONFIGURED
    logger = logging.getLogger("yunxiaohui")
    if _CONFIGURED:
        return logger

    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"orchestrator_{datetime.now():%Y-%m-%d}.log"

    # Windows 控制台默认 GBK，中文日志会乱码。强制 stdout 走 UTF-8。
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # Python 3.7+
    except (AttributeError, ValueError):
        pass

    logger.setLevel(getattr(logging, level, logging.INFO))
    logger.propagate = False

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # 控制台
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    # 文件（UTF-8，Windows 下中文不乱码）
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    _CONFIGURED = True
    logger.info("日志已初始化 -> %s", log_file)
    return logger


def get_logger() -> logging.Logger:
    """获取已配置的 logger（未初始化时返回基础 logger）。"""
    return logging.getLogger("yunxiaohui")
