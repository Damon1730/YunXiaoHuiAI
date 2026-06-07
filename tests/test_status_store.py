"""S0 测试：STATUS.json 原子读写 / 字段补齐 / 配置加载。"""

import json
from pathlib import Path

from scheduler import status_store
from scheduler.config import Config, CONFIG_PATH


def test_write_read_roundtrip(tmp_path: Path):
    sp = tmp_path / "STATUS.json"
    s = status_store.new_status("TASK-0001", epic_id="EPIC-0001", project_path="X:/p")
    status_store.write_status(sp, s)
    back = status_store.read_status(sp)
    assert back["task_id"] == "TASK-0001"
    assert back["epic_id"] == "EPIC-0001"
    assert back["updated_at"]  # 自动写入时间戳


def test_read_fills_missing_fields(tmp_path: Path):
    sp = tmp_path / "STATUS.json"
    # 故意写一个缺字段的 JSON
    sp.write_text(json.dumps({"task_id": "T", "state": "new"}), encoding="utf-8")
    back = status_store.read_status(sp)
    # 缺失字段被默认值补齐
    assert "requires_human" in back
    assert back["max_fix_rounds"] == 2
    assert back["version"] == 1
    # V0.2 新字段也补齐
    assert back["is_git_repo"] is False
    assert back["need_design"] is False
    assert back["reviewers"] == ["codex", "hermes"]
    assert back["review_round"] == 0
    assert back["fix_round"] == 0
    assert back["review_history"] == []
    # V0.4 D5 进行态执行元数据默认 None
    assert back["started_at"] is None
    assert back["active_pid"] is None
    assert back["active_run_id"] is None


def test_read_does_not_share_mutable_defaults(tmp_path: Path):
    """缺 review_history 的两份 STATUS 不能共享同一列表（深拷贝隔离）。"""
    a = tmp_path / "A.json"
    b = tmp_path / "B.json"
    a.write_text(json.dumps({"task_id": "A"}), encoding="utf-8")
    b.write_text(json.dumps({"task_id": "B"}), encoding="utf-8")
    sa = status_store.read_status(a)
    sb = status_store.read_status(b)
    sa["review_history"].append({"round": 1})
    assert sb["review_history"] == []          # 未被污染
    assert status_store.DEFAULT_STATUS["review_history"] == []  # 模块默认值未被污染


def test_update_status(tmp_path: Path):
    sp = tmp_path / "STATUS.json"
    status_store.write_status(sp, status_store.new_status("T"))
    status_store.update_status(sp, state="ready_to_build", assignee="claude")
    back = status_store.read_status(sp)
    assert back["state"] == "ready_to_build"
    assert back["assignee"] == "claude"


def test_atomic_no_temp_leftover(tmp_path: Path):
    sp = tmp_path / "STATUS.json"
    status_store.write_status(sp, status_store.new_status("T"))
    leftovers = list(tmp_path.glob(".status_*.tmp"))
    assert leftovers == []


def test_atomic_write_is_valid_json(tmp_path: Path):
    sp = tmp_path / "STATUS.json"
    status_store.write_status(sp, status_store.new_status("T"))
    with open(sp, encoding="utf-8") as f:
        data = json.load(f)
    assert data["task_id"] == "T"


def test_config_loads():
    cfg = Config.load(CONFIG_PATH)
    assert cfg.console_port == 18790
    assert cfg.agent_exec("claude")
    assert cfg.agent_timeout("claude") == 600
    assert cfg.max_fix_rounds_default == 2
    # F2：Hermes tester review 命令必须含 -p tester
    rc = cfg.get("agents.hermes.review_command")
    assert rc and "-p" in rc and "tester" in rc
