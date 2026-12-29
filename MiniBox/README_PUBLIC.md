# MiniBox 公网控制台（任何人可远程使用）

> 一个公网网址 + 一条本机命令，让**世界上任何人**都能通过网页终端真实操作你 Linux 上的 MiniBox 容器。

---

## 一、它是怎么做到"公网可用"的

MiniBox 的终端必须在**有 root、支持 namespace/cgroup 的 Linux**上才能真跑容器，而公网网站托管沙箱没有 root。所以本方案把两件事拆开：

```
   任何人（浏览器）                      你的 Linux / WSL2（有 root）
        │                                        │
        │ ① 打开公网网址                          │ ④ 运行一条命令启动 agent
        ▼                                        ▼
   ┌─────────────┐   ② WebSocket 中继    ┌──────────────┐
   │  公网 relay  │ ◀──────────────────▶ │ 本地 agent    │
   │ （无 root）  │   命令下行/输出上行   │ agent.py      │
   └─────────────┘                       └──────┬───────┘
                                                │ ⑤ 真实执行
                                         ┌──────▼───────┐
                                         │ minibox.py   │
                                         │ 真容器/镜像  │
                                         └──────────────┘
```

- **relay（中继）**：部署在公网的 Python 服务，只负责转发网页和命令，**不需要 root**。
- **agent（执行器）**：跑在你自己的 root Linux 上，**主动出站**连接 relay。

关键点：**agent 是主动连出去的**，所以你的机器不需要公网 IP、不需要端口映射、不需要 cloudflared/ngrok 账号，也不怕 NAT/防火墙。

---

## 二、公网网址

```
sk-6fVK0s4n1MA2o3uWytg9cEMwPlnGtXxAH5rA46KTw5nFXG7t
```

把这个链接发给任何人，他们打开就能看到控制台。**但只有当你本机 agent 在线时，终端命令才会真正执行**——页面顶部横幅会显示绿色"执行器已连接"。

> 说明：链接里的 `sharecode` 是访问凭证，请只分享给可信的人（拿到它就能使用你机器的终端）。

---

## 三、你本机只需运行一条命令

在有 root 的 Linux / WSL2 上，进入 MiniBox 项目目录，执行：

```bash
cd MiniBox
sudo python3 agent.py --relay "wss://<你的relay域名>/ws?sharecode=<你的凭证>"
```

看到输出 `MiniBox 本地执行器` / `已连接 relay`，并刷新网页确认顶部横幅变绿即可。

> 捷径：打开公网网址后，点右上角 **"如何连接我的 Linux？"**，页面会自动生成并允许一键复制这条命令（含当前 relay 地址）。

agent 特性：

- 只用 Python 标准库，**无需 pip 安装任何依赖**
- 断线自动重连（每 3 秒）
- 每 5 秒上报一次容器/镜像/事件状态，网页面板实时刷新
- 复用 Web 版的安全层：命令白名单 + shell 元字符拦截 + 审计日志

停止 agent：`Ctrl + C`。

---

## 四、让别人真正用起来（完整演示流程）

1. 你在本机准备好 rootfs（见主 README），例如 `./rootfs`（busybox）。
2. 你启动 agent（上面那条命令），确认网页横幅变绿。
3. 把公网链接发给同学/老师。
4. 对方在浏览器终端输入命令，例如：

```
run --name demo --rootfs ./rootfs --cpus 0.5 -m 256m -- /bin/sh
ps -a
stats --no-stream
images
```

1. 命令在你的 Linux 上真实执行，输出实时回显到对方浏览器；左侧容器列表同步刷新。

---

## 五、文件说明

```
MiniBox/
├── agent.py                ← 【本地执行器】在你 root Linux 上运行，出站连 relay（★公网新增）
├── relay/                  ← 【云端中继源码】部署到公网的就是这个目录
│   ├── main.py             ← 中继服务：静态托管 + REST API + 两类 WebSocket
│   └── web/                ← 公网控制台前端（带"如何连接"引导）
├── minibox_web/            ← 原本地 Web 版后端（agent 复用其 security/shell/state_reader）
├── web/                    ← 原本地 Web 版前端
└── README_PUBLIC.md        ← 本文档
```

relay 的三类接口：

|   |   |   |   |   |
| - | - | - | - | - |

- `GET /api/health|info|containers|images|events`：只读状态（来自 agent 上报缓存）
- `WS /ws?role=browser&session=<id>`：浏览器终端
- `WS /ws?role=agent`：本地执行器

---

## 六、安全说明

- 公网 relay 本身**不执行任何命令**，只是一个哑中继；真正执行发生在你机器上，且受白名单约束。
- `sharecode` 是访问凭证，泄露等于把终端给别人，请妥善保管。
- agent-key 用于区分执行器（本教学版本不校验其合法性，仅作标识）。
- 这是**课程设计/教学演示**方案，不是生产级容器云平台；生产场景需再加 HTTPS 客户端证书、用户体系与资源配额。

---

## 七、本地等价方案（不想用公网时）

如果你只在本机/局域网演示，不需要 relay，直接用原版 Web 控制台即可：

```bash
cd MiniBox
sudo bash scripts/start_web.sh
# 浏览器打开 http://127.0.0.1:8080/?token=<启动时打印的令牌>
```

详见 `README_WEB.md`。
