"""MiniBox Web 控制台后端包。

提供：
- app：HTTP + WebSocket 服务，静态站点与 API
- security：命令白名单校验、shell 元字符拦截、token 认证
- shell：PTY 子进程管理，真实执行 minibox.py
- state_reader：读取 MiniBox 持久化状态与 cgroup 指标，供面板展示
"""

__version__ = "1.0.0"
