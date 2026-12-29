"""state 模块单元测试：用临时目录隔离，验证原子写、事件、CRUD。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from minibox import state  # noqa: E402


class TestState(unittest.TestCase):
    """状态层读写（全部在临时目录中进行，不污染真实状态目录）。"""

    def setUp(self) -> None:
        """为每个用例创建独立临时 MINIBOX_HOME。"""
        self.tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("MINIBOX_HOME")
        os.environ["MINIBOX_HOME"] = self.tmp.name

    def tearDown(self) -> None:
        """恢复环境变量并清理临时目录。"""
        if self._old_home is None:
            os.environ.pop("MINIBOX_HOME", None)
        else:
            os.environ["MINIBOX_HOME"] = self._old_home
        self.tmp.cleanup()

    def test_save_load_container(self) -> None:
        """容器记录保存后可读取，含自动时间戳。"""
        rec = {"name": "web", "image": "busybox:latest", "status": "created"}
        state.save_container(rec)
        loaded = state.load_container("web")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["image"], "busybox:latest")
        self.assertIn("updated", loaded)

    def test_list_and_delete_container(self) -> None:
        """列出与删除容器。"""
        state.save_container({"name": "a", "status": "created"})
        state.save_container({"name": "b", "status": "created"})
        names = {r["name"] for r in state.list_containers()}
        self.assertEqual(names, {"a", "b"})
        self.assertTrue(state.delete_container("a"))
        self.assertIsNone(state.load_container("a"))

    def test_load_corrupted_container(self) -> None:
        """损坏的 JSON 文件读取返回 None 而不抛异常。"""
        state.init_dirs()
        Path(state.container_path("bad")).write_text("{not json", encoding="utf-8")
        self.assertIsNone(state.load_container("bad"))

    def test_events(self) -> None:
        """事件追加并可读回。"""
        state.event("create", "web", "busybox")
        state.event("start", "web")
        evs = state.events()
        self.assertGreaterEqual(len(evs), 2)
        self.assertIn("create", evs[-2])
        self.assertIn("start", evs[-1])

    def test_image_crud(self) -> None:
        """镜像的保存、读取、列表、删除。"""
        meta = state.save_image("demo:v1", {"rootfs": "/tmp/rfs"})
        self.assertEqual(meta["tag"], "demo:v1")
        self.assertIn("id", meta)
        self.assertEqual(state.load_image("demo:v1")["tag"], "demo:v1")
        self.assertTrue(any(r["tag"] == "demo:v1" for r in state.list_images()))
        self.assertTrue(state.delete_image("demo:v1"))
        self.assertIsNone(state.load_image("demo:v1"))

    def test_atomic_write_no_temp_leftover(self) -> None:
        """原子写完成后不残留临时文件。"""
        state.save_container({"name": "atomic", "status": "created"})
        leftovers = list(Path(state.container_path("atomic")).parent.glob(".tmp-*"))
        self.assertEqual(leftovers, [])

    def test_json_ensure_ascii_false(self) -> None:
        """中文元数据不被转义成 \\u 序列。"""
        state.save_container({"name": "web", "note": "中文测试"})
        raw = Path(state.container_path("web")).read_text(encoding="utf-8")
        self.assertIn("中文测试", raw)
        self.assertNotIn("\\u4e2d", raw)


if __name__ == "__main__":
    unittest.main()
