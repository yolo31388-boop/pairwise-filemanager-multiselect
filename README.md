# pairwise-filemanager-multiselect

## 领域

应用开发

## 主题

文件管理器框选与批量操作

## 说明

框选按坐标、拖拽按事务、撤销按原路径。

## 目录

- `desktop/__init__.py`
- `desktop/fmselect.py`：15 个契约入口 + 六项修复的完整确定性实现（仅依赖标准库）
- `tests/test_fmselect.py`：15 个参数化契约用例（`fn(1) is not None`）
- `tests/test_fmselect_fixes.py`：66 个深度行为用例（六项修复 + 管线，含真实线程串行见证与滚动条拖拽回归）
- `conftest.py`：把仓库根目录加入 `sys.path`

## 六项反馈与修复对应

| 用户反馈的现象 | 修复原则 | 实现位置 |
| --- | --- | --- |
| 框选划过滚动条时选框跑偏、多选一排 | 框选按坐标命中：视口坐标加滚动偏移映射到内容坐标求交；滚动条分区识别；每次移动全量几何重建 | `Rect` / `marquee_hit_paths` / `MarqueeController` / `fms_marquee_hit` |
| 选中十个文件拖到另一文件夹，只有第一个移动，其余回原位 | 拖拽按批量事务：整批预检 + 移动日志 + 失败逆序回滚，全成或全退 | `BatchMoveTransaction` / `MoveRecord` / `fms_drag_transaction` |
| 重命名输入斜杠提示失败，但旧名字已经丢了 | 重命名按先校验：分隔符/非法字符/空名/保留名/冲突/长度全部通过后才变更，失败零写入 | `validate_new_name` / `RenameService` / `fms_rename_validate` |
| 缩略图加载慢，滚动时图片错位到别的文件名 | 缩略图按路径绑定：`(path, version)` 键控缓存与单元格绑定，过期回调按令牌归属丢弃 | `ThumbCache` / `ThumbnailBinder` / `fms_thumb_bind` |
| 误删后撤销，文件跑到根目录而不是原位置 | 撤销按原路径：记录完整绝对路径与内容快照，撤销时重建父目录并原位恢复 | `DeleteRecord` / `RenameUndoRecord` / `MoveRecordBatch` / `UndoManager` / `fms_undo_path` |
| 各类操作互相交错引发竞态 | 操作按队列串行：FIFO 单 worker，并发度恒为 1，单任务失败隔离不阻断后续 | `SerialQueue` / `fms_serial_queue` |

每个领域入口调用 `fms_* (1)` 都会运行内置的确定性场景，返回带
`ok` 与 `checks` 证据字段的 dict；场景中同时包含“旧缺陷实现”的对照
见证（如 `LegacyMarquee`、`naive_drag_move_anchor_only`、
`legacy_rename_mutate_first`、`LegacyThumbBinder`、旧撤销落根目录）。

另有 9 个管线入口：`load_fmselect` / `build_fmselect` /
`render_fmselect` / `validate_fmselect` / `metrics_fmselect` /
`audit_fmselect` / `fallback_fmselect` / `determinism_fmselect` /
`replay_fmselect`，以及端到端总场景 `run_canonical_scenario` 与
事件重放 `replay_events`。

## 运行

```bash
python -m pytest -q
# 81 passed：15 个契约用例 + 66 个深度行为用例
```

仓库外独立行为验证（不依赖 pytest，逐条核对证据字段）：

```bash
python /home/zhangfeng/feedback/uidreczz28hucjg6EFa_verify/verify_fixes.py
# 末尾输出 ALL CHECKS PASSED，退出码 0
```

## 设计要点

- 全部场景基于内存 `VirtualFS`（带内容哈希与指纹），无外部文件/网络依赖，
  固定时钟与确定性事件顺序，`determinism_fmselect(1)` 两次运行指纹一致。
- 队列同时提供 `run_pending()` 同步排空（测试与确定性场景）与
  `start_worker()` 后台单线程消费（`test_queue_real_thread_worker_is_serial`
  用共享并发计量证明真实线程下最大并发度为 1）。
- 事务回滚、撤销、事件重放共用同一套路径与记录模型，批量移动的一次撤销
  可把 10 个文件全部还原到各自原路径。
