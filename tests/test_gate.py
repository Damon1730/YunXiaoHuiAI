"""S3 测试：完成闸门 DONE 标记 / 非空 / 最小章节；E8.8 VERDICT 解析。"""

from pathlib import Path

from scheduler.config import Config, CONFIG_PATH
from scheduler.gate import check_product, parse_verdict


def _cfg():
    return Config.load(CONFIG_PATH)


def _good_dev_log() -> str:
    return (
        "# 开发记录\n"
        "## 修改文件\n- foo.py\n"
        "## 自测结果\n通过\n"
        "## 未完成风险\n无\n"
        "\n<!-- DONE: build_done -->\n"
    )


def test_gate_pass(tmp_path: Path):
    p = tmp_path / "DEV_LOG.md"
    p.write_text(_good_dev_log(), encoding="utf-8")
    r = check_product(p, _cfg(), expected_state="build_done")
    assert r.passed
    assert r.error is None


def test_gate_missing_file(tmp_path: Path):
    p = tmp_path / "DEV_LOG.md"
    r = check_product(p, _cfg())
    assert not r.passed
    assert r.error == "gate_missing_file"


def test_gate_empty(tmp_path: Path):
    p = tmp_path / "DEV_LOG.md"
    p.write_text("   \n  \n", encoding="utf-8")
    r = check_product(p, _cfg())
    assert not r.passed
    assert r.error == "gate_empty"


def test_gate_no_done_marker(tmp_path: Path):
    p = tmp_path / "DEV_LOG.md"
    p.write_text("## 修改文件\nx\n## 自测结果\nok\n## 未完成风险\n无\n", encoding="utf-8")
    r = check_product(p, _cfg())
    assert not r.passed
    assert r.error == "gate_no_done_marker"


def test_gate_done_marker_wrong_state(tmp_path: Path):
    p = tmp_path / "DEV_LOG.md"
    body = _good_dev_log().replace("build_done", "fix_done")
    p.write_text(body, encoding="utf-8")
    r = check_product(p, _cfg(), expected_state="build_done")
    assert not r.passed
    assert r.error == "gate_no_done_marker"


def test_gate_schema_violation_missing_section(tmp_path: Path):
    p = tmp_path / "DEV_LOG.md"
    p.write_text(
        "## 修改文件\nx\n## 自测结果\nok\n<!-- DONE: build_done -->\n",
        encoding="utf-8",
    )
    r = check_product(p, _cfg(), expected_state="build_done")
    assert not r.passed
    assert r.error == "schema_violation"
    assert "未完成风险" in r.missing_sections


def test_gate_design_sections(tmp_path: Path):
    p = tmp_path / "DESIGN.md"
    p.write_text(
        "## Figma链接\nhttps://figma.com/x\n## 设计说明\n略\n"
        "## 给开发Agent的实现要点\n略\n## 验收关注点\n略\n"
        "<!-- DONE: design_done -->\n",
        encoding="utf-8",
    )
    r = check_product(p, _cfg(), expected_state="design_done")
    assert r.passed


# ── E8.8 VERDICT 解析 ───────────────────────────────────
def test_verdict_pass(tmp_path: Path):
    p = tmp_path / "CODEX_REVIEW.md"
    p.write_text("## 审查结论\nok\n<!-- VERDICT: pass -->\n", encoding="utf-8")
    r = parse_verdict(p)
    assert r.verdict == "pass"
    assert r.error is None


def test_verdict_reject(tmp_path: Path):
    p = tmp_path / "HERMES_REVIEW.md"
    p.write_text("## 审查结论\n有问题\n<!-- VERDICT: reject -->\n", encoding="utf-8")
    r = parse_verdict(p)
    assert r.verdict == "reject"


def test_verdict_missing(tmp_path: Path):
    p = tmp_path / "CODEX_REVIEW.md"
    p.write_text("## 审查结论\nok\n（忘了写 verdict）\n", encoding="utf-8")
    r = parse_verdict(p)
    assert r.verdict is None
    assert r.error == "verdict_missing"


def test_verdict_missing_when_file_absent(tmp_path: Path):
    r = parse_verdict(tmp_path / "nope.md")
    assert r.error == "verdict_missing"


def test_verdict_conflict(tmp_path: Path):
    p = tmp_path / "CODEX_REVIEW.md"
    p.write_text(
        "<!-- VERDICT: pass -->\n中间又写了一个\n<!-- VERDICT: reject -->\n",
        encoding="utf-8",
    )
    r = parse_verdict(p)
    assert r.verdict is None
    assert r.error == "verdict_conflict"


def test_verdict_invalid(tmp_path: Path):
    p = tmp_path / "CODEX_REVIEW.md"
    p.write_text("<!-- VERDICT: passs -->\n", encoding="utf-8")  # 拼错
    r = parse_verdict(p)
    assert r.verdict is None
    assert r.error == "verdict_invalid"


def test_verdict_case_insensitive(tmp_path: Path):
    p = tmp_path / "CODEX_REVIEW.md"
    p.write_text("<!--  VERDICT:  PASS  -->\n", encoding="utf-8")
    r = parse_verdict(p)
    assert r.verdict == "pass"
