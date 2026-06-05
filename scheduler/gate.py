"""完成闸门：判断 Agent「做完且做对」，防跑飞 / 防空壳骗过关。

依据：
- A10.2 完成闸门：产物末尾 DONE 标记（如 <!-- DONE: build_done -->）+ 文件非空；
  检查不到 -> error + requires_human，不盲目推进。
- A12.2 工程保险：最小章节校验，缺段 -> error=schema_violation + requires_human。
- E8.8 VERDICT 规则：review 报告须有唯一机器可读 <!-- VERDICT: pass|reject -->；
  缺失/冲突/拼错全转人工，调度器不解析正文猜结论（D2）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from scheduler.config import Config


@dataclass
class GateResult:
    passed: bool
    error: Optional[str] = None      # gate_missing_file / gate_empty / gate_no_done_marker / schema_violation
    detail: str = ""
    missing_sections: list[str] = field(default_factory=list)


@dataclass
class VerdictResult:
    verdict: Optional[str]           # "pass" / "reject" / None
    error: Optional[str] = None      # verdict_missing / verdict_conflict / verdict_invalid
    detail: str = ""


# <!-- VERDICT: pass -->  宽松匹配大小写与内部空白，但值必须落在 pass/reject
_VERDICT_RE = re.compile(r"<!--\s*VERDICT:\s*([A-Za-z]+)\s*-->", re.IGNORECASE)
_VALID_VERDICTS = {"pass", "reject"}


def _read_text(path: Path) -> Optional[str]:
    if not path.exists() or not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def check_product(
    product_path: Path,
    cfg: Config,
    expected_state: Optional[str] = None,
) -> GateResult:
    """校验单个产物文件是否通过闸门。

    顺序：存在 -> 非空 -> 含 DONE 标记 -> 含约定最小章节。
    任一不过即返回对应 error，调度器据此置 requires_human=True。
    """
    text = _read_text(product_path)

    # 1) 文件存在
    if text is None:
        return GateResult(False, "gate_missing_file", f"产物缺失: {product_path.name}")

    # 2) 非空（去空白后有实质内容）
    if not text.strip():
        return GateResult(False, "gate_empty", f"产物为空: {product_path.name}")

    # 3) DONE 标记（A10.2）
    done_prefix = cfg.get("gate.done_marker_prefix", "<!-- DONE:")
    if done_prefix not in text:
        return GateResult(
            False,
            "gate_no_done_marker",
            f"未找到结束标记 '{done_prefix}': {product_path.name}",
        )
    # 若指定了期望状态，标记里应包含它（宽松匹配，防写错阶段）
    if expected_state and f"{done_prefix} {expected_state}" not in text \
            and f"{done_prefix}{expected_state}" not in text:
        return GateResult(
            False,
            "gate_no_done_marker",
            f"DONE 标记状态不匹配，期望 {expected_state}: {product_path.name}",
        )

    # 4) 最小章节校验（A12.2）
    # 注意：产物名含点（DEV_LOG.md），不能走 cfg.get 的点号分割，直接取字典。
    sections_map = cfg.get("gate.required_sections", {}) or {}
    required = sections_map.get(product_path.name, []) or []
    missing = [sec for sec in required if sec not in text]
    if missing:
        return GateResult(
            False,
            "schema_violation",
            f"产物缺少必备章节: {product_path.name} 缺 {missing}",
            missing_sections=missing,
        )

    return GateResult(True, detail=f"{product_path.name} 闸门通过")


def parse_verdict(product_path: Path) -> VerdictResult:
    """从 review 报告抽取唯一机器可读 VERDICT（E8.8）。

    - 0 个 -> verdict_missing
    - >1 个 -> verdict_conflict
    - 值不在 pass/reject -> verdict_invalid（注：正则只匹配字母，写错会落到这里）
    调度器据 error 转人工，绝不解析正文猜结论（D2）。
    """
    text = _read_text(product_path)
    if text is None:
        return VerdictResult(None, "verdict_missing", f"review 产物缺失: {product_path.name}")

    matches = _VERDICT_RE.findall(text)
    if not matches:
        return VerdictResult(None, "verdict_missing", f"未找到 VERDICT 标记: {product_path.name}")
    if len(matches) > 1:
        return VerdictResult(
            None, "verdict_conflict",
            f"发现多个 VERDICT 标记 {matches}: {product_path.name}",
        )

    value = matches[0].lower()
    if value not in _VALID_VERDICTS:
        return VerdictResult(
            None, "verdict_invalid",
            f"VERDICT 值非法 '{matches[0]}'（应为 pass/reject）: {product_path.name}",
        )
    return VerdictResult(value, None, f"{product_path.name} verdict={value}")
