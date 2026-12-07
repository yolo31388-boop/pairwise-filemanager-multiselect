"""六项修复的深度行为测试：坐标命中 / 批量事务 / 先校验 / 路径绑定 /
原路径撤销 / 串行队列，外加管线阶段与确定性/重放。

运行：python -m pytest -q
"""

import hashlib
import threading
import time

import pytest

import desktop.fmselect as fm


# ---------------------------------------------------------------------------
# 入口契约：15 个入口 f(1) 都返回带 ok=True 的 dict
# ---------------------------------------------------------------------------

ENTRY_NAMES = [
    "fms_marquee_hit", "fms_drag_transaction", "fms_rename_validate",
    "fms_thumb_bind", "fms_undo_path", "fms_serial_queue",
    "load_fmselect", "build_fmselect", "render_fmselect",
    "validate_fmselect", "metrics_fmselect", "audit_fmselect",
    "fallback_fmselect", "determinism_fmselect", "replay_fmselect",
]


@pytest.mark.parametrize("name", ENTRY_NAMES)
def test_all_entries_return_ok_dict(name):
    r = getattr(fm, name)(1)
    assert isinstance(r, dict)
    assert r["ok"] is True


def test_canonical_scenario_all_requirements_met():
    sc = fm.run_canonical_scenario(1)
    assert sc["all_requirements_met"] is True
    assert sc["checks"]["event_replay_matches_live"] is True
    assert sc["checks"]["duplicate_events_skipped"] is True


# ---------------------------------------------------------------------------
# 修复 1：框选按坐标命中
# ---------------------------------------------------------------------------

def test_marquee_pure_coordinate_mapping_uses_scroll_offset():
    paths = [f"/d/file_{i:02d}.txt" for i in range(24)]
    rows = fm.layout_rows(paths, row_h=30, width=786)
    # 视口矩形 y∈[100,260]，滚动 150 → 内容 y∈[250,410] → 行 8..13
    got = fm.marquee_hit_paths(rows, fm.Rect(100, 100, 785, 260), scroll_y=150)
    assert got == paths[8:14]
    # 不加滚动偏移（旧缺陷）会得到完全不同的行段 3..8
    wrong = fm.marquee_hit_paths(rows, fm.Rect(100, 100, 785, 260), scroll_y=0)
    assert wrong == paths[3:9]


def test_rect_intersection_requires_positive_area():
    a = fm.Rect(0, 0, 10, 10)
    assert fm.rects_intersect(a, fm.Rect(10, 0, 20, 10)) is False  # 仅边界相接
    assert fm.rects_intersect(a, fm.Rect(9, 9, 20, 20)) is True


def test_scrollbar_zone_classification():
    sb = fm.Scrollbar(786, 0, 14, 420)
    assert sb.contains(792, 260) is True
    assert sb.contains(786, 0) is True   # 轨道左上角含边界
    assert sb.contains(700, 260) is False


def test_marquee_canonical_exact_sets_and_legacy_extra_row():
    r = fm.fms_marquee_hit(1)
    assert r["all_requirements_met"] is True
    assert r["fixed_selected_names"] == [f"file_{i:02d}.txt" for i in range(8, 14)]
    assert r["fixed_count"] == 6
    # 旧实现：坐标系错配 + 划过滚动条增量多排
    assert r["legacy_selected_names"] == [f"file_{i:02d}.txt" for i in range(3, 10)]
    assert r["legacy_extra_row_name"] == "file_09.txt"
    assert r["checks"]["fixed_final_exact_coordinate_hit"] is True
    assert r["checks"]["legacy_overselects_one_row"] is True


def test_scrollbar_drag_uses_down_point_as_delta_baseline():
    """滚动条轨道上按下并单次拖动：第一次 move 的位移必须立即生效，
    不能因为按下时未记录基准点而把首段 delta 丢成 0。"""
    paths = [f"/d/f{i}.txt" for i in range(40)]
    rows = fm.layout_rows(paths, row_h=25, width=700)
    ctrl = fm.MarqueeController(
        rows, viewport_w=720, viewport_h=300, row_h=25,
        scroll=fm.ScrollModel(viewport_h=300, content_h=1000, scroll_y=0,
                              viewport_w=720, content_w=700),
        scrollbar_w=20)
    assert ctrl.pointer_down(710, 100) == "scrollbar"
    assert ctrl.current == (710, 100)
    r = ctrl.pointer_move(710, 150)
    assert r["zone"] == "scrollbar"
    assert ctrl.scroll.scroll_y == 50.0  # 150 - 100 的 delta 即时生效
    r2 = ctrl.pointer_move(710, 170)
    assert ctrl.scroll.scroll_y == 70.0  # 再 +20
    ctrl.pointer_up(710, 170)
    assert ctrl.scrollbar_dragging is False


def test_marquee_controller_recomputes_from_geometry_each_move():
    paths = [f"/d/f_{i}.txt" for i in range(10)]
    rows = fm.layout_rows(paths, row_h=20, width=100)
    ctrl = fm.MarqueeController(rows, viewport_w=120, viewport_h=200,
                                row_h=20, scroll=fm.ScrollModel(
                                    viewport_h=200, content_h=200,
                                    scroll_y=0, viewport_w=120, content_w=106),
                                scrollbar_w=14)
    assert ctrl.pointer_down(10, 10) == "marquee"
    sel1 = ctrl.pointer_move(10, 50)["selected"]   # 内容 y 10..50：行0[0,20]、行1[20,40]、行2[40,60] 均相交
    assert sel1 == paths[0:3]
    ctrl.pointer_move(10, 90)                       # 扩大 → 行 0..4
    assert ctrl.selected == paths[0:5]
    assert ctrl.pointer_up() == paths[0:5]
    assert ctrl.recompute_count == 2


def test_marquee_direct_entry_accepts_items_and_rect():
    items = [{"path": f"/d/{n}", "y": i * 10, "height": 10}
             for i, n in enumerate("abcdef")]
    r = fm.fms_marquee_hit(items, (0, 0, 500, 25), scroll_y=0)
    assert r["ok"] is True
    assert r["selected"] == ["/d/a", "/d/b", "/d/c"]


# ---------------------------------------------------------------------------
# 修复 2：拖拽按批量事务
# ---------------------------------------------------------------------------

def _drag_world():
    fs = fm.VirtualFS()
    fs.mkdir(fm.DRAG_DIR)
    fs.mkdir(fm.DRAG_DEST)
    for i, p in enumerate(fm.DRAG_FILES, start=1):
        fs.add_file(p, f"body-{i}".encode())
    fs.add_file(f"{fm.DRAG_DIR}/keep.txt", b"keep")
    return fs


def test_drag_ten_files_commit_as_one_transaction():
    fs = _drag_world()
    res = fm.BatchMoveTransaction(fs).execute(fm.DRAG_FILES, fm.DRAG_DEST)
    assert res.ok is True
    assert res.committed == 10
    assert len(res.records) == 10 and res.txn_id
    for p in fm.DRAG_FILES:
        assert fs.exists(f"{fm.DRAG_DEST}/{fm.base_name(p)}")
        assert not fs.exists(p)
    assert fs.exists(f"{fm.DRAG_DIR}/keep.txt")  # 未选中的不动


def test_drag_failure_at_seventh_rolls_back_all_six():
    fs = _drag_world()
    fp = fs.fingerprint()
    res = fm.BatchMoveTransaction(fs, faults={6}).execute(fm.DRAG_FILES, fm.DRAG_DEST)
    assert res.ok is False
    assert res.error_code == "MOVE_IO_FAILED"
    assert len(res.rolled_back) == 6
    assert fs.fingerprint() == fp            # 精确回到事务前状态
    assert all(fs.exists(p) for p in fm.DRAG_FILES)
    assert not any(p.startswith(fm.DRAG_DEST + "/selected_") for p in fs.nodes)


def test_drag_preflight_rejects_self_subtree_and_collision():
    fs = _drag_world()
    fs.mkdir(f"{fm.DRAG_DIR}/sub/deep")
    bad = fm.BatchMoveTransaction(fs).execute(
        [f"{fm.DRAG_DIR}/sub"], f"{fm.DRAG_DIR}/sub/deep")
    assert bad.ok is False
    assert any(e["code"] == "DESTINATION_INSIDE_SOURCE" for e in bad.preflight_errors)
    assert fs.exists(f"{fm.DRAG_DIR}/sub")  # 零变更

    fs.add_file(f"{fm.DRAG_DEST}/selected_01.txt", b"occupied")
    coll = fm.BatchMoveTransaction(fs).execute([fm.DRAG_FILES[0]], fm.DRAG_DEST)
    assert any(e["code"] == "NAME_COLLISION" for e in coll.preflight_errors)
    assert fs.get(f"{fm.DRAG_DEST}/selected_01.txt").content == b"occupied"
    assert fs.exists(fm.DRAG_FILES[0])


def test_legacy_drag_moves_only_anchor():
    fs = _drag_world()
    legacy = fm.naive_drag_move_anchor_only(fs, fm.DRAG_FILES, fm.DRAG_DEST)
    assert legacy["moved_count"] == 1
    assert legacy["remaining_count"] == 9
    assert all(fs.exists(p) for p in fm.DRAG_FILES[1:])


def test_drag_canonical_witness_all_checks():
    r = fm.fms_drag_transaction(1)
    assert r["all_requirements_met"] is True
    assert r["committed"] == 10
    assert r["failure_case"]["rolled_back"] and r["rollback_restored_state"] is True


def test_drag_direct_entry():
    fs = _drag_world()
    r = fm.fms_drag_transaction(fm.DRAG_FILES[0:2], fm.DRAG_DEST, fs=fs)
    assert r["ok"] is True
    assert r["result"]["committed"] == 2


# ---------------------------------------------------------------------------
# 修复 3：重命名按先校验
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,code", [
    ("a/b.txt", "NAME_CONTAINS_SEPARATOR"),
    ("a\\b.txt", "NAME_CONTAINS_SEPARATOR"),
    ("", "EMPTY_NAME"),
    ("   ", "EMPTY_NAME"),
    ("bad:name?.txt", "ILLEGAL_CHARACTER"),
    ("con", "RESERVED_NAME"),
    ("trailing.", "TRAILING_DOT_OR_SPACE"),
    ("x" * 256, "NAME_TOO_LONG"),
])
def test_rename_validation_codes(raw, code):
    v = fm.validate_new_name(raw)
    assert v["valid"] is False
    assert v["code"] == code


def test_rename_collision_checked_against_siblings():
    v = fm.validate_new_name("existing.txt", sibling_names=["existing.txt", "a.md"])
    assert v["code"] == "NAME_EXISTS"
    assert fm.validate_new_name("new.txt", sibling_names=["existing.txt"])["valid"] is True


def test_slash_rename_failure_preserves_old_name_and_path():
    fs = fm.VirtualFS()
    fs.add_file(fm.RENAME_TARGET, b"Q3")
    before = fs.fingerprint()
    r = fm.rename_file(fs, fm.RENAME_TARGET, "reports/2026/q3.txt")
    assert r.ok is False and r.code == "NAME_CONTAINS_SEPARATOR"
    assert fs.fingerprint() == before
    node = fs.get(fm.RENAME_TARGET)
    assert node.name == "report.txt" and node.content == b"Q3"


def test_valid_rename_applies_and_record_can_undo():
    fs = fm.VirtualFS()
    fs.add_file(fm.RENAME_TARGET, b"Q3")
    r = fm.rename_file(fs, fm.RENAME_TARGET, "report-final.txt")
    assert r.ok is True
    assert r.new_path == "/home/user/Documents/report-final.txt"
    assert fs.exists(r.new_path) and not fs.exists(fm.RENAME_TARGET)
    r.record.inverse(fs)
    assert fs.exists(fm.RENAME_TARGET)


def test_rename_canonical_witness_and_legacy_loss():
    r = fm.fms_rename_validate(1)
    assert r["all_requirements_met"] is True
    assert r["codes_match"] is True
    assert r["slash_case"]["code"] == "NAME_CONTAINS_SEPARATOR"
    assert r["legacy_case"]["old_name_lost"] is True
    assert r["rename_restored_after_undo"] is True


def test_legacy_mutate_first_loses_name():
    fs = fm.VirtualFS()
    fs.add_file(fm.RENAME_TARGET, b"x")
    legacy = fm.legacy_rename_mutate_first(fs, fm.RENAME_TARGET, "a/b.txt")
    assert legacy["old_name_lost"] is True
    assert legacy["corrupted_name"] == "a/b.txt"


# ---------------------------------------------------------------------------
# 修复 4：缩略图按路径绑定
# ---------------------------------------------------------------------------

def test_thumb_late_response_after_recycle_is_discarded():
    paths = fm.THUMB_FILES
    loader = fm.FakeThumbLoader()
    binder = fm.ThumbnailBinder(loader=loader)
    tokens = {}
    for i, p in enumerate(paths):
        tokens[binder.bind_cell(f"cell-{i}", p, 1)] = (p, 1)
    # 先完成除 IMG_0 外的全部（乱序）
    for tok, (p, ver) in list(tokens.items()):
        if p != paths[0]:
            thumb = loader.load(p, ver)
            binder.complete(tok, thumb)
    # cell-0 被滚动回收给 IMG_5（缓存命中直接上屏）
    assert binder.bind_cell("cell-0", paths[5], 1) == -1
    assert binder.cells["cell-0"].thumb.path == paths[5]
    # 最慢的 IMG_0 晚到 → 归属校验失败，丢弃
    slow_tok = next(t for t, (p, _) in tokens.items() if p == paths[0])
    record = binder.complete(slow_tok, loader.load(paths[0], 1))
    assert record is None
    assert any(e["reason"] == "cell_rebound" for e in binder.stale_discarded)
    assert binder.cells["cell-0"].thumb.path == paths[5]
    # 每个单元格上的图都等于当前绑定路径
    for cid, cell in binder.cells.items():
        assert cell.thumb is not None
        assert cell.thumb.path == cell.path


def test_thumb_version_invalidation():
    binder = fm.ThumbnailBinder(loader=fm.FakeThumbLoader())
    p = fm.THUMB_FILES[2]
    t1 = binder.bind_cell("c", p, 1)
    binder.complete(t1, binder.loader.load(p, 1))
    assert binder.cache.get(p, 1) is not None
    assert binder.cache.get(p, 2) is None  # 版本变化 → 旧缓存不可用
    t2 = binder.bind_cell("c", p, 2)
    binder.complete(t2, binder.loader.load(p, 2))
    assert binder.cells["c"].thumb.version == 2


def test_thumb_failure_placeholder_then_retry():
    p = fm.THUMB_FILES[4]
    loader = fm.FakeThumbLoader(fail_paths={p}, fail_times={p: 1})
    binder = fm.ThumbnailBinder(loader=loader)
    tok = binder.bind_cell("c", p, 1)
    binder.pump_loader({tok: (p, 1)}, [tok])
    assert binder.cells["c"].placeholder is True
    assert binder.cells["c"].thumb.path == p
    retry = binder.bind_cell("c", p, 1)
    binder.pump_loader({retry: (p, 1)}, [retry])
    assert binder.cells["c"].placeholder is False
    assert binder.cells["c"].thumb.path == p
    assert len(binder.errors) == 1


def test_legacy_index_binder_cross_paints():
    paths = fm.THUMB_FILES
    legacy = fm.LegacyThumbBinder(paths)
    tokens = {p: legacy.bind(f"cell-{i}", p) for i, p in enumerate(paths)}
    for p in paths[1:]:
        legacy.complete(tokens[p], p)
    legacy.bind("cell-0", paths[5])
    legacy.complete(tokens[paths[0]], paths[0])  # 慢图晚到
    assert any(m["cell"] == "cell-0" and m["label_path"] == paths[5]
               and m["painted_thumb_path"] == paths[0]
               for m in legacy.mismatches)


def test_thumb_canonical_witness():
    r = fm.fms_thumb_bind(1)
    assert r["all_requirements_met"] is True
    assert r["all_correct"] is True
    assert r["stale_count"] >= 1
    assert r["legacy_cross_paint"] is True
    assert r["checks"]["png_payloads_are_real"] is True


def test_placeholder_png_is_valid_signature():
    png = fm.make_placeholder_png(8, 8, (1, 2, 3))
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert b"IHDR" in png and b"IDAT" in png and png.endswith(b"IEND\xaeB`\x82")


# ---------------------------------------------------------------------------
# 修复 5：撤销按原路径
# ---------------------------------------------------------------------------

def test_delete_undo_restores_nested_original_path_with_content():
    fs = fm.VirtualFS()
    um = fm.UndoManager()
    nested = "/home/user/Pictures/2026/June/photo.png"
    body = b"nested-photo-bytes"
    fs.add_file(nested, body)
    fm.delete_file(fs, "/home/user/Pictures/2026/June", um, recursive=True)
    assert not fs.exists(nested)
    out = um.undo(fs)
    assert out["undone"] is True
    assert fs.exists(nested)
    assert fs.get(nested).content == body
    assert fs.is_dir("/home/user/Pictures/2026/June")
    assert not fs.exists("/photo.png")  # 没有跑到根目录


def test_batch_move_undo_returns_all_to_original_paths():
    fs = fm.VirtualFS()
    um = fm.UndoManager()
    for p in fm.UNDO_BATCH_FILES:
        fs.add_file(p, b"x")
    fs.mkdir(fm.UNDO_BATCH_DEST)
    res = fm.BatchMoveTransaction(fs).execute(fm.UNDO_BATCH_FILES, fm.UNDO_BATCH_DEST)
    assert res.ok
    um.push(fm.MoveRecordBatch(kind="batch-move", description="t",
                               original_path=fm.UNDO_BATCH_DIR, records=res.records))
    um.undo(fs)
    assert all(fs.exists(p) for p in fm.UNDO_BATCH_FILES)
    assert not any(fs.exists(f"{fm.UNDO_BATCH_DEST}/{fm.base_name(p)}")
                   for p in fm.UNDO_BATCH_FILES)


def test_rename_undo_restores_old_name():
    fs = fm.VirtualFS()
    um = fm.UndoManager()
    fs.add_file("/n/old.txt", b"n")
    r = fm.rename_file(fs, "/n/old.txt", "new.txt")
    um.push(fm.RenameUndoRecord(kind="rename", description="r",
                               original_path=r.old_path, old_path=r.old_path,
                               new_path=r.new_path))
    um.undo(fs)
    assert fs.exists("/n/old.txt") and not fs.exists("/n/new.txt")


def test_undo_canonical_witness():
    r = fm.fms_undo_path(1)
    assert r["all_requirements_met"] is True
    assert r["legacy_wrong_location"] is True
    assert r["checks"]["undo_stack_lifo"] is True
    assert r["checks"]["batch_move_undo_returns_all_ten"] is True


# ---------------------------------------------------------------------------
# 修复 6：操作按队列串行
# ---------------------------------------------------------------------------

def test_queue_fifo_and_failure_isolation():
    q = fm.SerialQueue()
    order = []

    def job(name, fail=False):
        def fn():
            order.append(name)
            if fail:
                raise fm.FMSelectError("boom", code="INJECTED")
            return name
        return fn

    ids = [q.submit(job("a"), name="a"),
           q.submit(job("b", fail=True), name="b"),
           q.submit(job("c"), name="c")]
    results = q.run_pending()
    assert order == ["a", "b", "c"]
    assert q.execution_order == ids
    assert q.max_concurrency == 1 and q.active == 0
    assert results[1].ok is False and results[1].error_code == "INJECTED"
    assert results[0].ok and results[2].ok  # 坏任务不拖垮队列


def test_queue_real_thread_worker_is_serial():
    q = fm.SerialQueue()
    lock = threading.Lock()
    state = {"active": 0, "max_active": 0}

    def work(i):
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        time.sleep(0.01)
        with lock:
            state["active"] -= 1
        return i

    for i in range(10):
        q.submit(work, i)
    q.start_worker()
    deadline = time.monotonic() + 10
    while len(q.results()) < 10 and time.monotonic() < deadline:
        time.sleep(0.01)
    q.stop_worker()
    assert len(q.results()) == 10
    assert state["max_active"] == 1


def test_serial_queue_canonical_witness():
    r = fm.fms_serial_queue(1)
    assert r["all_requirements_met"] is True
    assert r["execution_order"] == ["rename", "batch-move", "delete", "bad-job",
                                     "thumb", "undo-delete"]
    assert r["max_concurrency"] == 1
    assert r["thread_witness"]["max_concurrency"] == 1
    assert r["checks"]["delete_then_undo_restores_original_path"] is True


# ---------------------------------------------------------------------------
# 管线：校验 / 指标 / 审计 / 降级 / 确定性 / 重放 / 渲染
# ---------------------------------------------------------------------------

def test_validate_spec_accepts_default_and_rejects_nine_bad():
    r = fm.validate_fmselect(1)
    assert r["valid_accepted"] is True
    assert r["rejected_count"] == 9
    assert r["expected_codes_match"] is True
    assert r["bad_config_rejected"] is True


def test_validate_spec_direct():
    assert fm.validate_spec(fm.DEFAULT_SPEC) == []
    bad = json_loads(fm.DEFAULT_SPEC)
    bad["queue"]["concurrency"] = 2
    codes = [e["code"] for e in fm.validate_spec(bad)]
    assert "QUEUE_NOT_SERIAL" in codes


def json_loads(obj):
    import json
    return json.loads(json.dumps(obj))


def test_determinism_two_runs_identical():
    r = fm.determinism_fmselect(1)
    assert r["deterministic"] is True
    assert r["fingerprint_a"] == r["fingerprint_b"]
    assert len(r["fingerprint_a"]) == 64


def test_replay_matches_live_and_skips_duplicates():
    r = fm.replay_fmselect(1)
    assert r["matches_live"] is True
    assert r["duplicate_callbacks_skipped"] >= 1
    assert r["b_txt_restored"] is True
    assert r["renamed_a"] is True
    assert r["archive_has_three"] is True


def test_audit_covers_all_stages_with_hash_chain():
    r = fm.audit_fmselect(1)
    assert r["all_stages_ran"] is True
    assert {"marquee", "drag", "rename", "thumb", "undo", "queue",
            "determinism", "replay"} <= set(r["stages_covered"])
    assert len(r["chain_tip"]) == 64
    assert all(e["status"] == "passed" for e in r["events"])


def test_metrics_all_requirements_met():
    r = fm.metrics_fmselect(1)
    assert r["all_requirements_met"] is True
    assert r["metrics"]["drag_batch_committed"] == 10
    assert r["metrics"]["queue_max_concurrency"] == 1
    assert r["metrics"]["undo_batch_files_restored"] == 10


def test_fallback_resilience():
    r = fm.fallback_fmselect(1)
    assert r["all_safe"] is True
    assert r["all_errors_structured"] is True
    assert r["transient_recovered"] is True
    assert r["persistent_keeps_path_placeholder"] is True


def test_render_view_model_binds_thumbs_by_path():
    r = fm.render_fmselect(1)
    assert r["row_count"] == 24
    assert r["checks"]["thumb_each_bound_to_own_path"] is True
    assert r["checks"]["render_selection_coordinate_exact"] is True
    names = [row["name"] for row in r["rows"]]
    assert names[8:14] == [f"file_{i:02d}.txt" for i in range(8, 14)]


def test_load_and_build_pipeline():
    loaded = fm.load_fmselect(1)
    assert loaded["files_loaded"] == 24
    built = fm.build_fmselect(1)
    assert built["spec_valid"] is True
    assert built["items_count"] == 24
    rt = fm.FMSelectRuntime(built.get("spec") or loaded["spec"])
    assert isinstance(rt, fm.FMSelectRuntime)
    assert len(rt.rows()) == 24


def test_event_replay_unknown_op_rejected():
    events = [{"id": "x1", "op": "frobnicate"}]
    with pytest.raises(fm.ValidationError):
        fm.replay_events(events)


def test_path_helpers_and_real_tmp_path_sanity(tmp_path):
    assert fm.normalize_path("/a/b/../c") == "/a/c"
    assert fm.parent_path("/a/b/c.txt") == "/a/b"
    assert fm.is_within("/a/b/c", "/a") is True
    assert fm.is_within("/ab/c", "/a") is False
    # 真实临时目录路径上的重命名校验：斜杠一律拒绝
    target = tmp_path / "report.txt"
    verdict = fm.validate_new_name("sub/dir.txt")
    assert verdict["valid"] is False
    assert verdict["code"] == "NAME_CONTAINS_SEPARATOR"
    assert hashlib.sha256(str(target).encode()).hexdigest()  # 路径可用作绑定键

