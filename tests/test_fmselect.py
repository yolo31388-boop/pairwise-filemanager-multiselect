import pytest
import desktop.fmselect as mod

CASES = [
    ("fms_marquee_hit", (1,)),
    ("fms_drag_transaction", (1,)),
    ("fms_rename_validate", (1,)),
    ("fms_thumb_bind", (1,)),
    ("fms_undo_path", (1,)),
    ("fms_serial_queue", (1,)),
    ("load_fmselect", (1,)),
    ("build_fmselect", (1,)),
    ("render_fmselect", (1,)),
    ("validate_fmselect", (1,)),
    ("metrics_fmselect", (1,)),
    ("audit_fmselect", (1,)),
    ("fallback_fmselect", (1,)),
    ("determinism_fmselect", (1,)),
    ("replay_fmselect", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
