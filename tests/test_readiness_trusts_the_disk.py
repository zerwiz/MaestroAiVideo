"""Model readiness must trust the disk, not the catalogue.

Regression for MiniMax H3 Omni (Pruned): the catalogue reported
``is_downloaded = true`` while the int8_convrot transformer the loader opens
was not on disk. Two faults:

1. Any variant of the main group counted, so a bf16 file on disk made the
   int8 branch "ready" though the loader never opens the bf16 file.
2. A file still being downloaded (an ``.aria2`` sidecar beside it) counted.
"""

import ast
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[1]
_LAUNCH_PATH = _ROOT / "app" / "launch.py"

INT8 = "MiniMax-H3-Ref2VA-pruned_rank8_int8_convrot.safetensors"
BF16 = "MiniMax-H3-Ref2VA-pruned_rank8_bf16.safetensors"
FP8 = "minimax_h3_ref2va_pruned_fp8_scaled.safetensors"
URLS = [f"https://huggingface.invalid/{name}" for name in (BF16, INT8, FP8)]


class _Locator:
    def __init__(self, root):
        self.root = Path(root)

    def locate_file(self, filename, error_if_none=True):
        path = self.root / os.path.basename(filename)
        return str(path) if os.path.lexists(path) else None


def _load(model_def, locator, loader_choice):
    tree = ast.parse(_LAUNCH_PATH.read_text(encoding="utf-8"), filename=str(_LAUNCH_PATH))
    wanted = {"_variant_group_filenames", "_variant_group_downloaded", "_check_model_downloaded"}
    selected = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    fake_wgp = SimpleNamespace(
        get_model_def=lambda _mt: model_def,
        get_model_recursive_prop=lambda *_a, **_k: [],
        resolve_lora_path=lambda *_a, **_k: "",
        get_model_filename=lambda *_a, **_k: loader_choice,
        transformer_quantization="int8",
        transformer_dtype_policy="",
        fl=locator,
    )
    namespace = {
        "os": os,
        "wgp": fake_wgp,
        "_model_weight_groups": lambda _mt: [model_def["URLs"]],
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[])), str(_LAUNCH_PATH), "exec"), namespace)
    return namespace["_check_model_downloaded"]


class TestReadinessTrustsTheDisk(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.model_def = {"URLs": URLS}

    def tearDown(self):
        self.tmp.cleanup()

    def check(self):
        return _load(self.model_def, _Locator(self.root), URLS[1])("minimax_h3_ref2va")

    def test_bf16_on_disk_does_not_make_the_int8_branch_ready(self):
        (self.root / BF16).write_bytes(b"bf16 weights")
        self.assertFalse(self.check())

    def test_int8_on_disk_is_ready(self):
        (self.root / INT8).write_bytes(b"int8 weights")
        self.assertTrue(self.check())

    def test_partial_download_is_not_ready(self):
        (self.root / INT8).write_bytes(b"int8 wei")
        (self.root / (INT8 + ".aria2")).write_bytes(b"control")
        self.assertFalse(self.check())

    def test_empty_file_is_not_ready(self):
        (self.root / INT8).write_bytes(b"")
        self.assertFalse(self.check())

    def test_stamp_with_wrong_size_is_not_ready(self):
        (self.root / INT8).write_bytes(b"int8 weights")
        (self.root / (INT8 + ".sha256")).write_text("0" * 64 + " 999 0\n")
        self.assertFalse(self.check())

    def test_stamp_with_right_size_is_ready(self):
        data = b"int8 weights"
        (self.root / INT8).write_bytes(data)
        (self.root / (INT8 + ".sha256")).write_text("0" * 64 + f" {len(data)} 0\n")
        self.assertTrue(self.check())

    def test_symlink_to_complete_file_is_ready(self):
        store = self.root / "store"
        store.mkdir()
        (store / INT8).write_bytes(b"int8 weights")
        (self.root / INT8).symlink_to(store / INT8)
        self.assertTrue(self.check())

    def test_dangling_symlink_is_not_ready(self):
        (self.root / INT8).symlink_to(self.root / "nowhere" / INT8)
        self.assertFalse(self.check())

    def test_without_a_loader_choice_any_complete_variant_still_counts(self):
        (self.root / BF16).write_bytes(b"bf16 weights")
        check = _load(self.model_def, _Locator(self.root), None)
        self.assertTrue(check("minimax_h3_ref2va"))


if __name__ == "__main__":
    unittest.main()
