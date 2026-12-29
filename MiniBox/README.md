# MiniBox 1.1 · Linux 容器隔离实验台

面向操作系统与系统软件类竞赛。用尽可能少的运行时依赖，把进程启动、目录副本、资源配额与可回放的内核证据放进同一套实验。

## 先看效果

解压后双击 **web/lab.html**，使用 Edge 或 Chrome 打开。页面不依赖网络、后端和外部字体。内置记录来自 Windows 上的临时文件实验，CPU 滑块展示理论预算，命名空间页在缺少内核记录时显示未测。导入报告会在本机解析并核对数据结构和区间平均值，不能证明报告来源可信。

- 快速复现文件隔离与同名登记：在项目根目录运行 Python 3.10+ 的 `python lab.py`，导入 `evidence/portable.json`。Linux 下使用 python3。
- 上台讲解请看 [参赛答辩](参赛答辩.md)。实测与待测项目见 [测试记录](evidence/验证记录.md)。
- 电脑上没有 Python 也可以直接打开实验页，查看已保留的记录。

## Linux 实验

建议在干净的 Ubuntu 22.04 / 24.04 x86_64 虚拟机上，以普通用户将代码解压到自己的 Linux 文件系统。需要 root、可写 cgroup v2 和 cpu、memory、pids 委派，支持 mount、unshare、pivot_root、mknod。只处理自己审核过的目录、镜像和命令。WSL2 需要单独检查系统支持情况。

```bash
sudo apt-get update
sudo apt-get install -y python3 busybox-static util-linux libcap2 iproute2
sudo python3 lab.py --doctor
sudo bash scripts/verify.sh
```

脚本先预检、运行单测，再串行启动两个 --network none 的实验容器。每组预热 0.3 秒，默认采样 16 个间隔，每个约 250 ms。读取时钟与内核累计计数器，记录五类命名空间、进程归属和限额，最后清理本次实验容器。初次运行会在状态目录生成 BusyBox 镜像。预检只判断必要条件，真实挂载和系统调用仍可能受宿主限制。

单独采样可用 `sudo python3 lab.py --linux`。导入本次 **evidence/linux.json**，切换两组检查。退出码 0 表示全部判据满足，1 表示记录完成但有检查未通过，2 表示中止，此时旧报告可能还在。检查时间戳和退出码。失败时先检查 cgroup.controllers、父级 subtree_control、busybox 是否为静态版本和终端报错。

## 运行时与控制台

```bash
sudo python3 minibox.py run --rm --network none --name hello busybox /bin/hostname
sudo python3 minibox.py run -d --network none --name demo --cpus 0.5 -m 64m busybox /bin/sleep 120
sudo python3 minibox.py stats demo --no-stream
sudo python3 minibox.py inspect demo
sudo python3 minibox.py rm -f demo
sudo bash scripts/start_web.sh --no-browser
```

服务只接受本机回环地址。浏览器使用启动时给出的带令牌地址。**控制台具有宿主高权限，只适用于专用教学机。** 不要共享令牌、对外转发或执行未知输入。公开演示用独立的实验页。可用 `python3 minibox.py --help` 查看命令。

## 代码导航

| 入口 | 可以验证的行为 |
| --- | --- |
| minibox/runtime.py、bootstrap.py | socketpair 同步启动，进程加入控制组后放行，启动失败清理 |
| minibox/ns.py、cap.py、cgroup.py | 切根、挂载、能力收敛和控制文件读写 |
| minibox/snapshot.py、state.py | 以容器 ID 区分写副本，同名登记采用不覆盖的原子操作 |
| minibox/net.py | 分配单机地址，使用参数列表调用系统工具，避免全局放行转发流量 |
| lab.py、web/lab.html | 采集、核对与离线查看 JSON |
| tests/unit、tests/lab_ui.cjs | 标准库单元测试、Node.js 视图逻辑测试 |
| benchmarks/bench_start.py | 从启动 CLI 到结束与回收的完整耗时，失败组留空，不作为成功样本 |

## 复测与基准

```bash
python3 -m unittest discover -s tests/unit -v
node tests/lab_ui.cjs                  # 可选，Node.js 18+
sudo bash scripts/make_rootfs.sh
sudo bash tests/run_all.sh
sudo python3 benchmarks/bench_start.py 20
```

基准使用 /bin/true，MiniBox 自动生成名称并使用 --rm。输出 evidence/perf.csv 和 samples.csv。P50 取中位数，P95 取最近秩。可显式追加 --docker 对照已缓存的本地 busybox 镜像。每组首个错误即中止该组，不计算不完整分位数。结果包含 Python 解释器、CLI、完整目录复制和清理开销。未提供任何预填速度或性能提升比例。

## 限制与版本范围

- 这是同一 Linux 内核上的教学用原型。无 user namespace、seccomp、完整 OCI 兼容或不可信工作负载保证。exec 通过 nsenter 进入命名空间，未实现与初始进程相同的所有限制，实验负载一律经 run 创建。
- 独立目录使用全量复制，提升写入隔离，成本随基础镜像大小增长。仅为 MiniBox BusyBox 根目录设计。数据卷是显式共享，不能用来证明私有副本隔离。
- 后台运行没有持久守护进程。后台任务自然退出后不保证自动回收、退出码或重启，需用 rm 清理。不要在多个终端并发修改同一活动容器。默认状态目录 /var/lib/minibox，避免复用旧版状态。
- 网桥是单机实验能力。可用模式为 none 和 bridge。网络定义管理仅记录元数据。端口映射仅支持 HOST:PORT，依赖 iptables、宿主转发设置与防火墙，未验证外部访问。本次对照实验不修改网络转发策略。
- 专项提交包只带本地运行时、Web 控制台、实验台及其测试和说明。原课程文档、公网中继与访问凭证、个人路径依赖、IDE 配置和历史测试截图留在原包。
