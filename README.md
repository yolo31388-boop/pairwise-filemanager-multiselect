# pairwise-filemanager-multiselect

## 领域

应用开发

## 主题

文件管理器框选与批量操作

## 说明

框选按坐标、拖拽按事务、撤销按原路径。

## 目录

- `desktop/__init__.py`
- `desktop/fmselect.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_fmselect.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
