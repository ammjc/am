"""config 模块单元测试：参数解析与内存单位换算（不依赖 root、不碰系统资源）。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from minibox.config import BoxConfig, build_parser, parse_args, parse_size  # noqa: E402


class TestParseSize(unittest.TestCase):
    """内存字符串解析。"""

    def test_units(self) -> None:
        """各单位的换算正确。"""
        self.assertEqual(parse_size("1b"), 1)
        self.assertEqual(parse_size("1k"), 1024)
        self.assertEqual(parse_size("1m"), 1024 ** 2)
        self.assertEqual(parse_size("1g"), 1024 ** 3)

    def test_decimal_and_spaces(self) -> None:
        """支持小数与空白。"""
        self.assertEqual(parse_size(" 256 m "), 256 * 1024 ** 2)
        self.assertEqual(parse_size("1.5g"), int(1.5 * 1024 ** 3))

    def test_int_passthrough(self) -> None:
        """整数原样返回。"""
        self.assertEqual(parse_size(4096), 4096)

    def test_invalid(self) -> None:
        """非法输入抛 ValueError。"""
        for bad in ("abc", "12x", "-5m", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_size(bad)


class TestBoxConfig(unittest.TestCase):
    """配置对象校验。"""

    def test_valid(self) -> None:
        """合法配置通过校验。"""
        cfg = BoxConfig(name="web-1", rootfs="/tmp/rfs", command=["/bin/sh"])
        cfg.validate()  # 不抛异常即通过

    def test_bad_name(self) -> None:
        """容器名非法（含下划线）应抛错。"""
        cfg = BoxConfig(name="web_1", rootfs="/tmp/rfs", command=["/bin/sh"])
        with self.assertRaises(ValueError):
            cfg.validate()

    def test_missing_fields(self) -> None:
        """缺 rootfs 或命令应抛错。"""
        with self.assertRaises(ValueError):
            BoxConfig(name="web", command=["/bin/sh"]).validate()
        with self.assertRaises(ValueError):
            BoxConfig(name="web", rootfs="/tmp/rfs").validate()


class TestParser(unittest.TestCase):
    """命令行解析。"""

    def test_all_commands_registered(self) -> None:
        """28 个子命令全部注册。"""
        parser = build_parser()
        sub_actions = [a for a in parser._actions if hasattr(a, "choices") and a.choices]
        cmds: set[str] = set()
        for action in sub_actions:
            cmds |= set(action.choices.keys())
        self.assertIn("run", cmds)
        self.assertIn("build", cmds)
        self.assertIn("monitor", cmds)
        self.assertGreaterEqual(len(cmds), 28)

    def test_run_with_limits(self) -> None:
        """run 命令的配额与位置参数解析。"""
        cmd, ns = parse_args([
            "run", "--name", "web", "--cpus", "0.5", "-m", "256m",
            "busybox", "/bin/sh",
        ])
        self.assertEqual(cmd, "run")
        self.assertEqual(ns.name, "web")
        self.assertEqual(ns.mem_limit, 256 * 1024 ** 2)
        self.assertEqual(ns.cpu_quota, 50000)
        self.assertEqual(ns.image, "busybox")
        self.assertEqual(ns.command, ["/bin/sh"])

    def test_legacy_rootfs_form(self) -> None:
        """旧写法 --rootfs ./rfs -- /bin/sh 的命令归一。"""
        _, ns = parse_args(["run", "--rootfs", "./rfs", "--", "/bin/sh", "-c", "echo hi"])
        self.assertEqual(ns.command, ["/bin/sh", "-c", "echo hi"])

    def test_bad_name_rejected(self) -> None:
        """非法容器名在解析阶段被拒。"""
        with self.assertRaises(ValueError):
            parse_args(["run", "--name", "bad_name", "busybox"])


if __name__ == "__main__":
    unittest.main()
