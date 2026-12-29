"""无需特权，覆盖副本、参数、握手失败、HTTP 鉴权、实验与基准统计。"""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import lab
from benchmarks.bench_start import measure, summary
from minibox import config, net, runtime, snapshot, state
from minibox_web import app, security


class PortableTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"MINIBOX_HOME": str(self.root / "store")})
        env.start()
        self.addCleanup(env.stop)

    def test_lab_files_and_concurrency(self):
        f = lab.portable()
        self.assertEqual(f["checks"], [True] * 3)
        self.assertEqual(f["accepted"], 1)

    def test_reservation_preserves_original(self):
        state.reserve_container({"name": "x", "id": "first"})
        with self.assertRaises(RuntimeError):
            state.reserve_container({"name": "x", "id": "second"})
        self.assertEqual(state.load_container("x")["id"], "first")

    def test_snapshot_guard(self):
        rec = {"id":state.new_id(), "rootfs":str(self.root), "private_root":True}
        with self.assertRaises(ValueError):
            snapshot.discard(rec)
        self.assertTrue(self.root.exists())

    def test_snapshot_recursive_source(self):
        with self.assertRaises(ValueError):
            snapshot.prepare({"id":state.new_id()}, self.root)

    def test_inside(self):
        self.assertEqual(Path(snapshot.inside(self.root, "/abc")), self.root.resolve() / "abc")
        with self.assertRaises(ValueError):
            snapshot.inside(self.root, "../abc")

    def test_state_components(self):
        for name in ("..", "../data", "/abc", ".", ""):
            with self.assertRaises(ValueError):
                state._d("volumes", name)

    def test_network_lease(self):
        a = net.lease("a")
        b = net.lease("b")
        self.assertNotEqual(a, b)
        with patch.object(net, "_run"):
            net.cleanup({"name": "a", "bridge_ip": a})
        self.assertEqual(net.lease("c"), a)

    def test_run_input(self):
        self.assertEqual(config.parse_size("65536"), 65536)
        for args in (["--cpus", "inf"], ["-p", "0:80"], ["-p", "8080:65536"],
                     ["-p", "80:1", "-p", "80:2"], ["-p", "80:80", "--network", "none"]):
            with self.assertRaises(ValueError):
                config.parse_args(["run", *args, "busybox"])

    def test_handshake(self):
        for joined in (True, False):
            proc = Mock(pid=123)
            proc.poll.return_value = None
            gate, child = MagicMock(), MagicMock()
            gate.recv.side_effect = [b"I", b"R"]
            rec = {"name":"abc", "rootfs":"/tmp/example", "network":"none"}
            with (patch.object(runtime.subprocess, "Popen", return_value=proc),
                  patch.object(runtime, "_child_pid", return_value=456),
                  patch.object(runtime, "read_proc_stat", return_value=("S", 55)),
                  patch.object(runtime.socket, "socketpair", return_value=(gate, child)),
                  patch.object(runtime.cgroup, "add_pid", return_value=joined) as add):
                child.fileno.return_value = 4
                if joined:
                    gate.sendall.side_effect = lambda _: add.assert_called_once_with("abc",456)
                    self.assertIs(runtime._spawn(rec, None), proc)
                    gate.sendall.assert_called_once_with(b"G")
                else:
                    with self.assertRaises(RuntimeError):
                        runtime._spawn(rec, None)
                    gate.sendall.assert_not_called()
                    proc.kill.assert_called_once()
                    proc.wait.assert_called_once()

    def test_trial_missing_evidence(self):
        item = dict(member=True, quota=.25, mean=.24, throttle=15,
                    limits=["25000 100000", "67108864", "16"],
                    ns={k:["a", "b"] for k in lab.NAMESPACES})
        self.assertTrue(lab.valid_trial(item))
        for key, val in [("member",False), ("mean",.7), ("throttle",0)]:
            self.assertFalse(lab.valid_trial(dict(item, **{key: val})))
        item["ns"]["mnt"][1] = "a"
        self.assertFalse(lab.valid_trial(item))

    def test_benchmark_failures(self):
        self.assertEqual(summary([(True, 10, ""), (False, 1, ""), (True, 30, "")]), (20, 30))
        with patch("benchmarks.bench_start.subprocess.run", return_value=SimpleNamespace(returncode=1,stderr="bad")):
            self.assertEqual(summary(measure(["example"],3)), ("", ""))

    def test_token_check(self):
        self.assertFalse(security.check_token("", ""))
        self.assertFalse(security.check_token("错误", "abc"))
        self.assertTrue(security.check_token("abc", "abc"))

    def test_http_access(self):
        state.save_container(dict(name="demo", env={"test":"private"}, pid=None))
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        server.app_state = SimpleNamespace(token="demo-test")
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                for path, headers, expected in [("/api/health",{},200),("/api/containers",{},401),
                                                ("/api/containers",{"X-Token":"demo-test"},200)]:
                    conn = HTTPConnection(*server.server_address, timeout=3)
                    conn.request("GET", path, headers=headers)
                    res = conn.getresponse()
                    self.assertEqual(res.status, expected)
                    body = res.read()
                    self.assertNotIn(b"private", body)
                    if headers:
                        self.assertEqual(json.loads(body)["containers"][0]["name"], "demo")
                    conn.close()
        finally:
            server.shutdown()
            server.server_close()
            th.join()
