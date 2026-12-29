/* ============================================================
   MiniBox 公网控制台前端逻辑（relay 版）
   - WebSocket 终端：浏览器 -> relay -> 本地 agent -> 真 root MiniBox
   - 面板：轮询 REST API（数据来自 agent 上报）
   - 自动把当前页面的 query（含 sharecode）透传到 WebSocket
   ============================================================ */
(function () {
  'use strict';

  // 继承当前页面 URL 的查询串（网关 sharecode 必须透传，否则 403）
  const SEARCH = location.search || '';
  // 固定一个浏览器会话 id，刷新页面后仍能续上同一终端
  let sid = sessionStorage.getItem('minibox_sid');
  if (!sid) {
    sid = Math.random().toString(36).slice(2) + Date.now().toString(36);
    sessionStorage.setItem('minibox_sid', sid);
  }
  const WS_URL = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws?role=browser&session=${encodeURIComponent(sid)}${SEARCH ? '&' + SEARCH.slice(1) : ''}`;

  const $ = (id) => document.getElementById(id);
  const termOutput = $('termOutput');
  const termInput = $('termInput');
  const terminal = $('terminal');
  const connBadge = $('connBadge');
  const rootBadge = $('rootBadge');

  let ws = null;
  let connected = false;
  let agentOnline = false;
  let history = [];
  let histIndex = -1;

  function scrollBottom() { terminal.scrollTop = terminal.scrollHeight; }
  function addLine(text, cls) {
    const div = document.createElement('div');
    div.className = 'term-line' + (cls ? ' ' + cls : '');
    div.textContent = text;
    termOutput.appendChild(div);
    scrollBottom();
  }
  function addRich(parts) {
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
    try {
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      return new TextDecoder('utf-8').decode(bytes);
    } catch (e) { return ''; }
  }

  function setConn(state) {
    connected = state === 'ok';
    connBadge.textContent = state === 'ok' ? '已连接' : (state === 'connecting' ? '连接中' : '未连接');
    connBadge.className = 'badge ' + (connected ? 'badge-ok' : (state === 'connecting' ? 'badge-warn' : 'badge-off'));
  }
  function setAgent(online, name) {
    agentOnline = !!online;
    const banner = $('agentBanner');
    banner.classList.toggle('online', agentOnline);
    $('agentBannerText').textContent = agentOnline
      ? `执行器已连接${name ? '：' + name : ''} · 终端命令将在你的 Linux 上真实执行`
      : '执行器未连接 · 终端暂时无法执行命令，点右侧按钮查看连接方法';
  }

  function connect() {
    setConn('connecting');
    try { ws = new WebSocket(WS_URL); }
    catch (e) { setConn('off'); addLine('[错误] WebSocket 地址非法：' + e.message, 'err'); return; }

    ws.onopen = function () {
      setConn('ok');
      addRich([{ text: '已连接公网中继。', color: '#7FD1A6' }]);
      addLine('输入 help 查看可用命令；若执行器未连接，请点顶部"如何连接我的 Linux？"。', 'info');
      termInput.focus();
      sendResize();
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
      } else if (msg.type === 'status') {
        setAgent(msg.agent_online, msg.agent_name);
        if (msg.agent_online) refreshPanel();
      } else if (msg.type === 'pong') {
        // 心跳
      }
    };
    ws.onerror = function () { addLine('[网络错误] 连接异常。', 'err'); };
    ws.onclose = function () {
      setConn('off');
      addLine('[连接已断开] 3 秒后自动重连…', 'sys');
      setTimeout(connect, 3000);
    };
  }

  function wsSend(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) { ws.send(JSON.stringify(obj)); return true; }
    addLine('[提示] 终端未连接，命令未发送。', 'err');
    return false;
  }

  function runCommand(cmd) {
    cmd = (cmd || '').trim();
    if (!cmd) return;
    if (!agentOnline) {
      addLine('[提示] 本地执行器尚未连接，命令无处执行。点顶部按钮查看连接方法。', 'err');
    }
    addRich([{ text: 'minibox ❯ ', color: '#5FA8F5' }, { text: cmd, color: '#7FD1A6' }]);
    history.push(cmd);
    histIndex = history.length;
    wsSend({ type: 'start', command: cmd });
  }

  termInput.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') {
      e.preventDefault();
      const cmd = termInput.value; termInput.value = '';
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
      e.preventDefault(); wsSend({ type: 'signal', sig: 'SIGINT' }); addLine('^C', 'sys');
    } else if (e.ctrlKey && e.key.toLowerCase() === 'l') {
      e.preventDefault(); clearTerminal();
    }
  });
  termInput.addEventListener('input', function () {
    const val = termInput.value;
    if (val.length === 1 && connected) wsSend({ type: 'input', data: val });
  });
  terminal.addEventListener('click', function () { termInput.focus(); });
  function clearTerminal() { termOutput.innerHTML = ''; }

  async function api(path) {
    try {
      const res = await fetch(path + (path.includes('?') ? '&' : '?') + SEARCH.slice(1));
      if (!res.ok) return null;
      return await res.json();
    } catch (e) { return null; }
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
            <div class="ct-top"><span class="ct-name">${escapeHtml(c.name)}</span>
              <span class="ct-status ${running ? 'st-run' : 'st-stop'}">${running ? '运行中' : '已停止'}</span></div>
            <div class="ct-meta">镜像 ${escapeHtml(c.image || '-')} · 内存 ${mem}</div></div>`;
        }).join('');
        listEl.querySelectorAll('.ct').forEach((el) => {
          el.addEventListener('click', function () { runCommand(`inspect ${this.dataset.name}`); });
        });
      }
    }
    const imgs = await api('/api/images');
    if (imgs && Array.isArray(imgs.images)) $('statImages').textContent = imgs.images.length;
    const info = await api('/api/info');
    if (info) {
      $('rootBadge').textContent = info.is_root ? 'root 环境' : '非 root';
      $('rootBadge').className = 'badge ' + (info.is_root ? 'badge-ok' : 'badge-warn');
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

  /* ---- 引导：生成 agent 启动命令（自动带上本页 relay 地址与 sharecode） ---- */
  function agentCommand() {
    const relay = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws${SEARCH}`;
    return `sudo python3 agent.py --relay "${relay}"`;
  }
  function updateGuide() {
    $('agentCmd').textContent = agentCommand();
  }
  $('setupBtn').addEventListener('click', function () { updateGuide(); $('guide').classList.add('show'); });
  $('guideClose').addEventListener('click', function () { $('guide').classList.remove('show'); });
  $('guide').addEventListener('click', function (e) { if (e.target === this) this.classList.remove('show'); });
  $('copyBtn').addEventListener('click', async function () {
    const text = agentCommand();
    try { await navigator.clipboard.writeText(text); }
    catch (e) {
      const ta = document.createElement('textarea'); ta.value = text;
      document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
    }
    $('copyTip').textContent = '已复制，粘贴到你的 Linux 终端回车即可。';
  });

  $('refreshBtn').addEventListener('click', refreshPanel);
  $('clearBtn').addEventListener('click', clearTerminal);
  $('reconnectBtn').addEventListener('click', function () { if (ws) ws.close(); setTimeout(connect, 200); });
  document.querySelectorAll('.quick').forEach((btn) => {
    btn.addEventListener('click', function () { runCommand(this.dataset.cmd); termInput.focus(); });
  });
  setInterval(function () { $('clock').textContent = new Date().toLocaleTimeString('zh-CN', { hour12: false }); }, 1000);
  function sendResize() {
    if (!connected) return;
    const cols = Math.max(40, Math.floor(terminal.clientWidth / 8));
    const rows = Math.max(12, Math.floor(terminal.clientHeight / 21));
    wsSend({ type: 'resize', rows: rows, cols: cols });
  }
  window.addEventListener('resize', sendResize);

  connect();
  refreshPanel();
  setInterval(refreshPanel, 5000);
  setTimeout(sendResize, 1200);
  // 每 25 秒发一次 ping，穿透网关空闲超时
  setInterval(function () { if (connected) wsSend({ type: 'ping' }); }, 25000);
})();
