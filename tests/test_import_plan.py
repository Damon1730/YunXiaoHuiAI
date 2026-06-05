"""计划导入器测试（E8.1/E8.2）：frontmatter 解析 / 建任务 / 同名不覆盖 / update-plan-only。"""

from pathlib import Path

import pytest

import import_plan
from scheduler import repository, status_store


@pytest.fixture
def epics(tmp_path, monkeypatch):
    ed = tmp_path / "epics"
    ed.mkdir()
    monkeypatch.setattr(repository, "EPICS_DIR", ed)
    monkeypatch.setattr(import_plan, "EPICS_DIR", ed)
    return ed


def _plan(tmp_path: Path, task_id="TASK-0001", git=False, design=False) -> Path:
    p = tmp_path / "计划.md"
    p.write_text(
        "---\n"
        "epic_id: EPIC-0007\n"
        "epic_title: 测试大任务\n"
        "tasks:\n"
        f"  - task_id: {task_id}\n"
        "    title: 冒烟任务\n"
        "    project_path: E:/某目录\n"
        f"    is_git_repo: {str(git).lower()}\n"
        f"    need_design: {str(design).lower()}\n"
        "    reviewers: [codex, hermes]\n"
        "    max_fix_rounds: 2\n"
        "    acceptance:\n"
        "      - 产物存在\n"
        "      - 双 review 均 pass\n"
        "---\n\n"
        "# 正文随意\n",
        encoding="utf-8",
    )
    return p


def test_import_creates_epic_and_task(epics, tmp_path):
    plan = _plan(tmp_path, git=True, design=True)
    processed = import_plan.import_plan(plan)
    assert processed == ["EPIC-0007/TASK-0001"]

    task = repository.find_task("EPIC-0007", "TASK-0001")
    assert task is not None
    st = task.read_status()
    assert st["state"] == "new"
    assert st["is_git_repo"] is True
    assert st["need_design"] is True
    assert st["reviewers"] == ["codex", "hermes"]
    assert st["max_fix_rounds"] == 2
    assert task.product_path("PLAN.md").exists()


def test_import_refuses_overwrite(epics, tmp_path):
    plan = _plan(tmp_path)
    import_plan.import_plan(plan)
    with pytest.raises(import_plan.ImportError_):
        import_plan.import_plan(plan)  # 同名再导入应报错


def test_update_plan_only_keeps_status(epics, tmp_path):
    plan = _plan(tmp_path)
    import_plan.import_plan(plan)
    task = repository.find_task("EPIC-0007", "TASK-0001")
    # 模拟任务已在运行：改个状态
    status_store.update_status(task.status_path, state="need_review", review_round=1)

    import_plan.import_plan(plan, update_plan_only=True)
    st = task.read_status()
    assert st["state"] == "need_review"   # 未被重置
    assert st["review_round"] == 1


def test_update_plan_only_rejects_nonexistent_task(epics, tmp_path):
    """I2.2 / O3.2：update-plan-only 指向不存在任务必须报错，且零副作用——
    不得创建 task 目录，也不得提前创建 Epic 目录 / EPIC_STATUS.json。"""
    plan = _plan(tmp_path, task_id="TASK-0009")  # 从未导入
    with pytest.raises(import_plan.ImportError_):
        import_plan.import_plan(plan, update_plan_only=True)
    epic_dir = epics / "EPIC-0007-测试大任务"
    tdir = epic_dir / "tasks" / "TASK-0009"
    assert not (tdir / "PLAN.md").exists()
    assert not (tdir / "STATUS.json").exists()
    # O3.2：失败操作不得留下空 Epic
    assert not epic_dir.exists()
    assert not (epic_dir / "EPIC_STATUS.json").exists()


def test_update_plan_only_partial_missing_writes_nothing(epics, tmp_path):
    """O3.2：多任务计划里只要有一个任务不存在，整个 update-only 失败且不写任何已存在任务。"""
    # 先正常导入 TASK-0001
    import_plan.import_plan(_plan(tmp_path, task_id="TASK-0001"))
    task1 = repository.find_task("EPIC-0007", "TASK-0001")
    before = task1.product_path("PLAN.md").read_text(encoding="utf-8")
    # 构造含 TASK-0001(存在) + TASK-0002(不存在) 的双任务计划
    p = tmp_path / "two.md"
    p.write_text(
        "---\n"
        "epic_id: EPIC-0007\n"
        "epic_title: 测试大任务\n"
        "tasks:\n"
        "  - task_id: TASK-0001\n"
        "    title: 改过的标题\n"
        "    project_path: E:/某目录\n"
        "    is_git_repo: false\n"
        "    need_design: false\n"
        "    reviewers: [codex, hermes]\n"
        "    max_fix_rounds: 2\n"
        "    acceptance: [产物存在]\n"
        "  - task_id: TASK-0002\n"
        "    title: 不存在的任务\n"
        "    project_path: E:/某目录\n"
        "    is_git_repo: false\n"
        "    need_design: false\n"
        "    reviewers: [codex, hermes]\n"
        "    max_fix_rounds: 2\n"
        "    acceptance: [产物存在]\n"
        "---\n",
        encoding="utf-8",
    )
    with pytest.raises(import_plan.ImportError_):
        import_plan.import_plan(p, update_plan_only=True)
    # TASK-0001 的 PLAN.md 不能被改（全有才写，否则一个都不写）
    assert task1.product_path("PLAN.md").read_text(encoding="utf-8") == before


def test_reviewers_must_be_codex_and_hermes(epics, tmp_path):
    """I2.1 / O3.1 导入层：reviewers 非恰为 [codex, hermes]（含重复）一律拒绝。"""
    for bad in ("[codex]", "[hermes]", "[codex, hermes, claude]",
                "[codex, hermes, codex]", "[]"):
        p = tmp_path / f"bad_{abs(hash(bad))}.md"
        p.write_text(
            "---\n"
            "epic_id: EPIC-0011\n"
            "epic_title: 单审计划\n"
            "tasks:\n"
            "  - task_id: TASK-0001\n"
            "    title: 任务\n"
            "    project_path: E:/某目录\n"
            "    is_git_repo: false\n"
            "    need_design: false\n"
            f"    reviewers: {bad}\n"
            "    max_fix_rounds: 2\n"
            "    acceptance:\n"
            "      - 产物存在\n"
            "---\n",
            encoding="utf-8",
        )
        with pytest.raises(import_plan.ImportError_):
            import_plan.import_plan(p)


def test_missing_required_field_rejected(tmp_path, epics):
    p = tmp_path / "bad.md"
    p.write_text(
        "---\n"
        "epic_id: EPIC-0008\n"
        "epic_title: 缺字段\n"
        "tasks:\n"
        "  - task_id: TASK-0001\n"
        "    title: 缺很多字段\n"
        "---\n",
        encoding="utf-8",
    )
    with pytest.raises(import_plan.ImportError_):
        import_plan.import_plan(p)


def test_no_frontmatter_rejected(tmp_path, epics):
    p = tmp_path / "nofm.md"
    p.write_text("# 没有 frontmatter\n只是正文\n", encoding="utf-8")
    with pytest.raises(import_plan.ImportError_):
        import_plan.import_plan(p)
