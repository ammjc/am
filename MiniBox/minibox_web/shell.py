"""PTY 子进程管理：让网页终端拥有和真实终端一样的交互体验。

为什么要用 PTY（伪终端）：
- minibox run -it 这类命令需要 TTY 才能正常交互（命令行编辑、Ctrl+C、颜色输出）
- 直接 subprocess.PIPE 会让程序误判为「非终端」，导致交互命令失效或输出被缓冲
- PTY 把浏览器WebSocket 和子进程的标准输入输出连起来，等价于在桌面前开了个终端

工作流程：
    WebSocket 文本 ──写──> pty 主端 ──> 子进程 stdin
    子进程 stdout ──读──> pty 主端 ──> WebSocket 文本 ──> 浏览器终端显示
"""
import os
import struct
import signal
import threading
import subprocess

# PTY 相关模块只在类 Unix 系统存在（Linux / WSL2 / macOS）。
# 这里延迟导入：Windows 上也能加载本模块并启动 HTTP 服务用于自测，
# 只有真正创建终端会话时才需要这些模块。
_pty = _fcntl = _termios = _select = None


def _load_pty() -> None:
    """延迟加载平台相关的 PTY 模块，缺失时给出清晰错误。"""
    global _pty, _fcntl, _termios, _select
    if _pty is not None:
        return
    try:
        import pty as _pty_mod
        import fcntl as _fcntl_mod
        import termios as _termios_mod
        import select as _select_mod
    except ImportError as e:
        raise RuntimeError(
            "当前系统不支持 PTY，无法创建交互式终端。请在 Linux / WSL2 上运行本服务。"
        ) from e
    _pty, _fcntl = _pty_mod, _fcntl_mod
    _termios, _select = _termios_mod, _select_mod


class ShellSession:
    """代表一个 WebSocket 连接对应的交互式 shell 会话。

    每个会话在自己的线程里循环读取 PTY 输出，通过 on_output 回调推给前端。
    前端发送的输入写入 PTY 主端，等价于用户在键盘上敲字。
    """

    def __init__(self, argv, env, cwd, on_output, on_exit):
        """
        argv: 要执行的命令及参数列表（已通过安全校验）
        env: 环境变量字典
        cwd: 工作目录（MiniBox 项目根目录）
        on_output: 回调函数，参数为 bytes，用于把 PTY 输出发给前端
        on_exit: 回调函数，子进程退出时调用
        """
        self.argv = argv
        self.env = env
        self.cwd = cwd
        self.on_output = on_output
        self.on_exit = on_exit

        # 创建伪终端：master 由本进程读写，slave 作为子进程的 stdin/stdout/stderr
        _load_pty()
        self.master_fd, self.slave_fd = _pty.openpty()
        self.proc = None
        self._closed = False
        self._send_lock = threading.Lock()
        self._reader_thread = None

    def start(self) -> object:
        """启动子进程与输出读取线程。"""
        # 在新进程组中启动，便于 Ctrl+C 时给整组发信号
        self.proc = subprocess.Popen(
            self.argv,
            stdin=self.slave_fd,
            stdout=self.slave_fd,
            stderr=self.slave_fd,
            cwd=self.cwd,
            env=self.env,
            start_new_session=True,   # 独立会话，子进程成为新进程组组长
            close_fds=True,
        )
        os.close(self.slave_fd)       # 父进程不再需要 slave 端
        self.slave_fd = -1

        # 初始终端尺寸（80x24），后续可由前端发 resize 消息调整
        self.resize(80, 24)

        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()
        return self

    def _read_loop(self) -> None:
        """持续读取 PTY 主端输出，直到子进程退出或会话关闭。"""
        while not self._closed:
            try:
                ready, _, _ = _select.select([self.master_fd], [], [], 0.2)
                if not ready:
                    continue
                data = os.read(self.master_fd, 65536)
                if not data:
                    break
                self.on_output(data)
            except (OSError, ValueError):
                break

        # 等待子进程结束并回报退出码
        code = None
        if self.proc is not None:
            try:
                code = self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.signal(signal.SIGKILL)
                code = self.proc.wait()
        self.on_exit(code)

    def write(self, data: bytes | str) -> None:
        """把前端输入写入 PTY 主端（等价于用户敲键盘）。"""
        if self._closed:
            return
        try:
            if isinstance(data, str):
                data = data.encode("utf-8")
            os.write(self.master_fd, data)
        except OSError:
            pass

    def resize(self, rows: int, cols: int) -> None:
        """调整终端窗口大小，让前端全屏/缩放时命令行正确换行。"""
        if self.master_fd < 0:
            return
        try:
            winsize = struct.pack("HHHH", int(rows), int(cols), 0, 0)
            _fcntl.ioctl(self.master_fd, _termios.TIOCSWINSZ, winsize)
        except OSError:
            pass

    def signal(self, sig: int) -> None:
        """向子进程组发信号（Ctrl+C 用 SIGINT）。"""
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(os.getpgid(self.proc.pid), sig)
            except (ProcessLookupError, PermissionError):
                pass

    def close(self) -> None:
        """关闭会话：先结束子进程，再关闭 PTY 文件描述符。"""
        if self._closed:
            return
        self._closed = True
        self.signal(signal.SIGTERM)
        try:
            if self.master_fd >= 0:
                os.close(self.master_fd)
        except OSError:
            pass
        self.master_fd = -1
