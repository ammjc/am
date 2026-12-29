/* ============================================================
   MiniBox Web 控制台前端逻辑（纯原生 JS，无外部依赖）
   - WebSocket 终端：输入 -> 后端 PTY -> 输出回显
   - 管理面板：轮询 REST API 获取容器/镜像/事件/资源
   - 快捷命令、历史记录、Ctrl+C / Ctrl+L 等终端快捷键
   ============================================================ */

(function () {
  'use strict';

  // 从 URL 读取 token（服务端启动时会给出带 token 的完整地址）
  const params = new URLSearchParams(location.search);
  const TOKEN = params.get('token') || '';
  const WS_URL = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws?token=${encodeURIComponent(TOKEN)}`;

  // DOM 元素
  const $ = (id) => document.getElementById(id);
  const termOutput = $('termOutput');
  const termInput = $('termInput');
  const terminal = $('terminal');
  const connBadge = $('connBadge');
  const rootBadge = $('rootBadge');

  // 状态
  let ws = null;
  let connected = false;
  let history = [];
  let histIndex = -1;
  let cmdBuffer = '';   // 当前正在输入的命令（用于回车发送）

  /* ---------------- 终端输出工具 ---------------- */

  function scrollBottom() {
    terminal.scrollTop = terminal.scrollHeight;
  }

  function addLine(text, cls) {
    const div = document.createElement('div');
    div.className = 'term-line' + (cls ? ' ' + cls : '');
    div.textContent = text;
    termOutput.appendChild(div);
    scrollBottom();
  }

  function addRich(parts) {
    // parts: [{text, color}]，用于彩色输出
    const div = document.createElement('div');
    div.className = 'term-line';
    parts.forEach((p) => {
      const span = document.createElement('span');
      if (p.color) span.style.color = p.color;
      span.textContent = p.text;
      div.appendChild(span);
    });
    termOutput.appendChild(div);
    scrollBottom();
  }

  function bytesToText(b64) {
    // Base64 -> UTF-8 字符串（二进制安全）
    try {
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      return new TextDecoder('utf-8').decode(bytes);
    } catch (e) {
      return '';
    }
  }

  /* ---------------- WebSocket 连接 ---------------- */

  function setConn(state) {
    connected = state === 'ok';
    connBadge.textContent = state === 'ok' ? '已连接' : (state === 'connecting' ? '连接中' : '未连接');
    connBadge.className = 'badge ' + (connected ? 'badge-ok' : (state === 'connecting' ? 'badge-warn' : 'badge-off'));
  }

  function connect() {
    if (!TOKEN) {
      addLine('[错误] 缺少访问令牌。请使用服务端打印的完整地址（带 ?token=...）打开本页。', 'err');
      return;
    }
    setConn('connecting');
    try {
      ws = new WebSocket(WS_URL);
    } catch (e) {
      setConn('off');
      addLine('[错误] WebSocket 地址非法：' + e.message, 'err');
      return;
    }

    ws.onopen = function () {
      setConn('ok');
      addRich([
        { text: 'MiniBox Web 终端已连接。', color: '#7FD1A6' },
      ]);
      addLine('输入 help 查看可用命令；输入 run 在容器内运行程序。', 'info');
      termInput.focus();
    };

    ws.onmessage = function (evt) {
      let msg;
      try { msg = JSON.parse(evt.data); } catch (e) { return; }
      if (msg.type === 'output') {
        const text = bytesToText(msg.data);
        if (text) addLine(text.replace(/\n$/, ''));
      } else if (msg.type === 'started') {
        addLine('▶ 执行：' + msg.command, 'info');
      } else if (msg.type === 'exit') {
        addLine(`[进程退出，代码 ${msg.code}]`, 'sys');
      } else if (msg.type === 'error') {
        addLine(msg.message, 'err');
      } else if (msg.type === 'pong') {
        // 心跳响应，忽略
      }
    };

    ws.onerror = function () {
      addLine('[网络错误] 连接异常，请检查服务是否运行。', 'err');
    };

    ws.onclose = function () {
      setConn('off');
      addLine('[连接已断开] 3 秒后自动重连…', 'sys');
      setTimeout(connect, 3000);
    };
  }

  function wsSend(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(obj));
      return true;
    }
    addLine('[提示] 终端未连接，命令未发送。', 'err');
    return false;
  }

  /* ---------------- 命令输入与历史 ---------------- */

  function runCommand(cmd) {
    cmd = (cmd || '').trim();
    if (!cmd) return;
    addRich([
      { text: 'minibox ❯ ', color: '#5FA8F5' },
      { text: cmd, color: '#7FD1A6' },
    ]);
    history.push(cmd);
    histIndex = history.length;
    wsSend({ type: 'start', command: cmd });
  }

  termInput.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') {
      e.preventDefault();
      const cmd = termInput.value;
      termInput.value = '';
      runCommand(cmd);
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (histIndex > 0) histIndex--;
      if (histIndex >= 0) termInput.value = history[histIndex];
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (histIndex < history.length - 1) histIndex++;
      termInput.value = histIndex < history.length ? history[histIndex] : '';
    } else if (e.ctrlKey && e.key.toLowerCase() === 'c') {
      e.preventDefault();
      wsSend({ type: 'signal', sig: 'SIGINT' });
      addLine('^C', 'sys');
    } else if (e.ctrlKey && e.key.toLowerCase() === 'l') {
      e.preventDefault();
      clearTerminal();
    }
  });

  // 回车外的输入：若有活动会话，把按键实时送给 PTY（支持交互式 -it）
  termInput.addEventListener('input', function () {
    cmdBuffer = termInput.value;
    // 单字符输入转发给后端，令交互式程序能看到按键
    const val = termInput.value;
    if (val.length === 1 && connected) {
      wsSend({ type: 'input', data: val });
    }
  });

  // 点击终端区域聚焦输入框
  terminal.addEventListener('click', function () { termInput.focus(); });

  function clearTerminal() {
    termOutput.innerHTML = '';
  }

  /* ---------------- 面板数据刷新 ---------------- */

  async function api(path) {
    try {
      const res = await fetch(path, { headers: { 'X-Token': TOKEN } });
      if (!res.ok) return null;
      return await res.json();
    } catch (e) {
      return null;
    }
  }

  function fmtBytes(n) {
    if (!n) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB'];
    let i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return n.toFixed(i ? 1 : 0) + ' ' + units[i];
  }

  async function refreshPanel() {
    const data = await api('/api/containers');
    const listEl = $('containerList');
    if (data && Array.isArray(data.containers)) {
      const cs = data.containers;
      $('statTotal').textContent = cs.length;
      $('statRunning').textContent = cs.filter((c) => c.running).length;
      if (cs.length === 0) {
        listEl.innerHTML = '<div class="empty">暂无容器，试试 run 命令</div>';
      } else {
        listEl.innerHTML = cs.map((c) => {
          const running = c.running;
          const mem = c.metrics ? fmtBytes(c.metrics.mem_bytes) : '-';
          return `<div class="ct" data-name="${escapeHtml(c.name)}">
            <div class="ct-top">
              <span class="ct-name">${escapeHtml(c.name)}</span>
              <span class="ct-status ${running ? 'st-run' : 'st-stop'}">${running ? '运行中' : '已停止'}</span>
            </div>
            <div class="ct-meta">镜像 ${escapeHtml(c.image || '-')} · 内存 ${mem}</div>
          </div>`;
        }).join('');
        listEl.querySelectorAll('.ct').forEach((el) => {
          el.addEventListener('click', function () {
            const name = this.dataset.name;
            runCommand(`inspect ${name}`);
          });
        });
      }
    }

    const imgs = await api('/api/images');
    if (imgs && Array.isArray(imgs.images)) {
      $('statImages').textContent = imgs.images.length;
    }

    const info = await api('/api/info');
    if (info) {
      rootBadge.textContent = info.is_root ? 'root 环境' : '非 root';
      rootBadge.className = 'badge ' + (info.is_root ? 'badge-ok' : 'badge-warn');
      const cg = info.cgroup_available ? 'cgroup 可用' : 'cgroup 不可用';
      const kernel = (info.kernel || '').split(' ').slice(0, 3).join(' ');
      $('hostLine').textContent = `${kernel} · ${cg} · 状态目录 ${info.home || ''}`;
    }

    const evs = await api('/api/events');
    if (evs && Array.isArray(evs.events)) {
      const recent = evs.events.slice(-8).reverse();
      $('eventList').innerHTML = recent.length
        ? recent.map((e) => `<div class="ev">${escapeHtml(e)}</div>`).join('')
        : '<div class="ev">（暂无事件）</div>';
    }
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  /* ---------------- 按钮绑定 ---------------- */

  $('refreshBtn').addEventListener('click', refreshPanel);
  $('clearBtn').addEventListener('click', clearTerminal);
  $('reconnectBtn').addEventListener('click', function () {
    if (ws) ws.close();
    setTimeout(connect, 200);
  });
  document.querySelectorAll('.quick').forEach((btn) => {
    btn.addEventListener('click', function () {
      runCommand(this.dataset.cmd);
      termInput.focus();
    });
  });

  // 时钟
  setInterval(function () {
    $('clock').textContent = new Date().toLocaleTimeString('zh-CN', { hour12: false });
  }, 1000);

  /* ---------------- 窗口尺寸同步给 PTY ---------------- */
  function sendResize() {
    if (!connected) return;
    const cols = Math.max(40, Math.floor(terminal.clientWidth / 8));
    const rows = Math.max(12, Math.floor(terminal.clientHeight / 21));
    wsSend({ type: 'resize', rows: rows, cols: cols });
  }
  window.addEventListener('resize', sendResize);

  /* ---------------- 启动 ---------------- */
  connect();
  refreshPanel();
  setInterval(refreshPanel, 5000);   // 每 5 秒刷新面板
  setTimeout(sendResize, 1200);
})();
