"""util 模块单元测试：进程存活判断的边界行为。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from minibox.util import is_pid_alive, log_err, log_info  # noqa: E402


class TestIsPidAlive(unittest.TestCase):
    """is_pid_alive 的健壮性。"""

    def test_falsy_pid(self) -> None:
        """空 pid 一律 False。"""
        self.assertFalse(is_pid_alive(None))
        self.assertFalse(is_pid_alive(0))

    def test_nonexistent_pid(self) -> None:
        """不存在的 pid 返回 False。"""
        self.assertFalse(is_pid_alive(99999999))

    def test_negative_pid(self) -> None:
        """负数 pid 返回 False。"""
        self.assertFalse(is_pid_alive(-1))

    def test_current_process_alive(self) -> None:
        """当前进程自身应被判定为存活。"""
        import os

        self.assertTrue(is_pid_alive(os.getpid()))

    def test_wrong_start_ticks(self) -> None:
        """传入错误的 start_ticks 应判定为 PID 复用（False）。

        仅在有 /proc 的 Linux 上生效；Windows 无 /proc 时跳过。
        """
        import os

        if not Path(f"/proc/{os.getpid()}/stat").exists():
            self.skipTest("无 /proc，跳过 PID 复用校验")
        self.assertFalse(is_pid_alive(os.getpid(), start_ticks=-1))


class TestLogging(unittest.TestCase):
    """日志函数不抛异常。"""

    def test_log_functions(self) -> None:
        """普通日志与错误日志都能调用。"""
        log_info("test info")
        log_err("test error")  # 输出到 stderr，测试不失败即可


if __name__ == "__main__":
    unittest.main()
