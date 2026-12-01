/* 智能助手：结构化意图输出 + 生成式 UI 卡片 */
import { api, download, getToken } from '../api.js';
import { $, esc, icon } from '../ui.js';
import { navigate } from '../router.js';

const QUICK = ['帮我抓取今天的数据', '今天巨量引擎的消耗怎么样？', '生成昨日抓取日报', '有哪些取数任务'];
const SKILL_ICON = {
  daily_fetch: 'refresh', run_status: 'chart', list_pipelines: 'file',
  data_query: 'chart', bi_summary: 'chart', daily_digest: 'file',
};
const STATUS_LABEL = {
  success: '执行成功',
  failed: '执行失败',
  running: '正在执行',
  queued: '排队中',
  timeout: '执行超时',
  canceled: '已取消',
};

function badge(status, text) {
  const cls = ['success', 'failed', 'running', 'queued', 'timeout', 'canceled'].includes(status) ? status : 'plain';
  return `<span class="badge ${cls}" data-run-status>${esc(text || STATUS_LABEL[status] || status || '未知')}</span>`;
}

function linkCard(card) {
  return `<div class="chat-card wide" data-card-type="link">
    <div class="chat-card-head"><span>${esc(card.title)}</span><span class="chat-card-count">${esc(card.summary || '')}</span></div>
    <div class="chat-card-body">
      <div class="chat-card-row"><span>关联指标</span><b>${esc(card.metric || '')}</b></div>
      <div class="chat-card-row"><span>下钻方式</span><span>保持 BI 深度分析体验</span></div>
    </div>
    <div class="chat-card-foot"><button class="btn xs primary" data-open-insights>${icon('link', 12)} ${esc(card.label || '查看详情')}</button></div>
  </div>`;
}

function tableCard(card) {
  const cols = card.columns || [];
  const rows = (card.rows || []).slice(0, 20);
  return `<div class="chat-card wide" data-card-type="table">
    <div class="chat-card-head"><span>${esc(card.title)}</span><span class="chat-card-count">${esc(card.summary || '')}</span></div>
    <div class="chat-table-wrap"><table class="tbl">
      <thead><tr>${cols.map((c) => `<th>${esc(c.label)}</th>`).join('')}</tr></thead>
      <tbody>${rows.map((row) => `<tr>${cols.map((c) => `<td title="${esc(row[c.key])}">${esc(String(row[c.key] ?? '-')).slice(0, 60)}</td>`).join('')}</tr>`).join('')}</tbody>
    </table></div>
    <details class="chat-sql"><summary>查看 SQL（只读）</summary><pre>${esc(card.sql || '')}</pre></details>
    <div class="chat-card-foot"><button class="btn xs" data-open-insights>${icon('chart', 12)} 在数据洞察中继续分析</button></div>
  </div>`;
}

function digestCard(card) {
  return `<div class="chat-card wide" data-card-type="digest">
    <div class="chat-card-head"><span>${esc(card.title)}</span><span class="chat-card-count">${esc(card.summary || '')}</span></div>
    <div class="chat-digest-list">
      ${(card.items || []).map((item) => `<div class="chat-digest-item"><span></span>${esc(item)}</div>`).join('')}
    </div>
    <div class="chat-card-foot"><button class="btn xs" data-open-insights>${icon('chart', 12)} 打开数据洞察</button></div>
  </div>`;
}

function miniChart(card) {
  const rows = (card.rows || []).slice(0, 12);
  if (!rows.length) return '<div class="empty">暂无数据</div>';
  const values = rows.map((r) => Number(r.value) || 0);
  const max = Math.max(...values, 1);
  const width = 640;
  const height = 180;
  const pad = 28;
  const step = (width - pad * 2) / rows.length;
  const bars = rows.map((row, i) => {
    const value = Number(row.value) || 0;
    const h = Math.max((value / max) * (height - pad * 2), 1);
    return `<rect x="${pad + i * step + step * 0.2}" y="${height - pad - h}" width="${step * 0.6}" height="${h}" rx="3" fill="#2563eb"><title>${esc(row.dim)}: ${esc(row.value)}</title></rect>
      <text x="${pad + i * step + step / 2}" y="${height - 8}" text-anchor="middle" font-size="10" fill="#6b7280">${esc(String(row.dim).slice(-5))}</text>`;
  }).join('');
  return `<svg class="chat-chart-svg" viewBox="0 0 ${width} ${height}" preserveAspectRatio="xMidYMid meet">
    <line x1="${pad}" y1="${height - pad}" x2="${width - pad}" y2="${height - pad}" stroke="#e5e7eb" />
    ${bars}
  </svg>`;
}

function chartCard(card) {
  const s = card.semantic || {};
  const params = new URLSearchParams();
  if (s.pipeline_id) params.set('pipeline_id', s.pipeline_id);
  if (s.date_start) params.set('start', s.date_start);
  if (s.date_end) params.set('end', s.date_end);
  return `<div class="chat-card wide" data-card-type="chart">
    <div class="chat-card-head">
      <span>${esc(card.title)}</span>
      <span class="chat-card-count">${esc(card.summary || '')}</span>
    </div>
    <div class="chat-chart-wrap">${miniChart(card)}</div>
    <div class="chat-card-body chat-chart-semantic">
      <div><span>语义映射</span><b>${esc(s.metric_cn || '')}</b> · <code class="inline">${esc(s.metric || '')}</code></div>
      <div><span>维度</span><b>${esc(s.dimension_cn || '')}</b> · <code class="inline">${esc(s.dimension || '')}</code></div>
    </div>
    <details class="chat-sql"><summary>查看 SQL（只读）</summary><pre>${esc(card.sql || '')}</pre></details>
    <div class="chat-card-foot">
      <button class="btn xs" data-open-insights>打开数据洞察</button>
      ${s.pipeline_id ? `<button class="btn xs" data-export="/api/export/result?${esc(params.toString())}" data-export-name="${esc(s.table || 'data')}_结果.xlsx">${icon('download', 12)} 导出数据</button>` : ''}
    </div>
  </div>`;
}

function listCard(card) {
  const items = card.items || [];
  return `<div class="chat-card wide" data-card-type="list">
    <div class="chat-card-head">
      <span>${esc(card.title)}</span>
      <span class="chat-card-count" data-list-count>${items.length} 项</span>
    </div>
    <div class="chat-card-tools">
      <input class="chat-search" type="search" placeholder="搜索任务名称或编号…" data-list-search />
      <span class="cell-sub">点击「运行」抓取今天的数据</span>
    </div>
    <div class="chat-task-list">
      ${items.map((item) => `<div class="chat-task-row" data-task-row data-search="${esc((item.name + ' ' + (item.code || '') + ' ' + item.id).toLowerCase())}">
        <div class="chat-task-name">
          <span class="chat-task-id">#${item.id}</span>
          <strong>${esc(item.name)}</strong>
          <small>${esc(item.code || '')}</small>
        </div>
        <div class="chat-task-meta">
          ${badge(item.status, item.status_label)}
          <span class="cell-sub">${esc(item.last_run_at || '未运行')}</span>
        </div>
        <button class="btn xs primary" data-run-pipeline="${item.id}" data-run-name="${esc(item.name)}" title="运行「${esc(item.name)}」今天的数据">${icon('play', 12)} 运行</button>
      </div>`).join('')}
      ${items.length ? '' : '<div class="empty">还没有可用任务</div>'}
    </div>
    ${card.hint ? `<div class="chat-card-foot">${esc(card.hint)}</div>` : ''}
  </div>`;
}

function runCard(card) {
  const done = !['queued', 'running'].includes(card.status);
  return `<div class="chat-card wide" data-run-id="${esc(card.run_id || '')}" data-done="${done}">
    <div class="chat-card-head">
      <span>${esc(card.title)}</span>
      ${badge(card.status)}
    </div>
    <div class="chat-card-progress">
      <div class="chat-progress-line">
        <span data-run-stage>${esc(stageText(card))}</span>
        <b data-run-progress>${esc(card.progress || 0)}%</b>
      </div>
      <div class="chat-progress-track"><i data-run-bar style="width:${esc(card.progress || 0)}%"></i></div>
      <pre class="chat-log-tail" data-run-log>${esc(card.log_tail || '')}</pre>
    </div>
    <div class="chat-card-body">
      <div class="chat-card-row"><span>任务编号</span><code class="inline">#${esc(card.run_id)}</code></div>
      <div class="chat-card-row"><span>入库条数</span><b data-run-rows>${esc(card.rows || 0)}</b></div>
      ${card.error ? `<div class="chat-card-error">${esc(card.error)}</div>` : ''}
    </div>
    <div class="chat-card-foot">
      <button class="btn xs" data-open-run="${esc(card.run_id)}">${icon('terminal', 12)} 查看日志</button>
      <div class="chat-export-links">
        ${card.exports && card.exports.result ? `<button class="btn xs" data-export="${esc(card.exports.result)}" data-export-name="run_${esc(card.run_id)}_结果.xlsx">${icon('download', 12)} 导出 Excel</button>` : ''}
        ${card.exports && card.exports.dict ? `<button class="btn xs" data-export="${esc(card.exports.dict)}" data-export-name="任务字典表.xlsx">${icon('file', 12)} 字典表</button>` : ''}
      </div>
    </div>
  </div>`;
}

function suggestCard(card) {
  return `<div class="chat-card wide" data-card-type="suggest">
    <div class="chat-card-head"><span>${esc(card.title)}</span></div>
    <div class="chat-card-body chat-suggest-pills">
      ${(card.items || []).map((item) => `<button class="chat-pill" data-quick="${esc(item.text)}">${esc(item.text)}</button>`).join('')}
    </div>
  </div>`;
}

function cardHtml(card) {
  if (!card) return '';
  if (card.type === 'list') return listCard(card);
  if (card.type === 'suggest') return suggestCard(card);
  if (card.type === 'chart') return chartCard(card);
  if (card.type === 'link') return linkCard(card);
  if (card.type === 'table') return tableCard(card);
  if (card.type === 'digest') return digestCard(card);
  return runCard(card);
}

function stageText(card) {
  const name = card.title || '取数任务';
  if (card.status === 'queued') return `正在为您调度「${name}」，排队中…`;
  if (card.status === 'running') return `正在抓取「${name}」，进度 ${card.progress || 0}%…`;
  if (card.status === 'success') return `「${name}」执行完成`;
  if (card.status === 'failed') return `「${name}」执行失败，请查看日志`;
  return `「${name}」${STATUS_LABEL[card.status] || card.status || '准备中'}`;
}

function messageHtml(msg) {
  const who = msg.role === 'user' ? '我' : '智能助手';
  return `<div class="chat-msg ${msg.role}">
    <div class="chat-avatar">${msg.role === 'user' ? 'U' : 'AI'}</div>
    <div class="chat-message">
      <div class="chat-meta">${esc(who)}${msg.skill ? ` · ${esc(msg.skill)}` : ''} · ${esc(msg.time || '')}</div>
      <div class="chat-text">${esc(msg.text).replace(/\n/g, '<br>')}</div>
      ${msg.card ? cardHtml(msg.card) : ''}
    </div>
  </div>`;
}

export default {
  title: '智能助手',
  async render(container, args, ctx) {
    ctx.setTitle('智能助手');
    ctx.setSubtitle('用一句话调用后台取数脚本，执行结果会返回到这里');

    let skills = [];
    try {
      skills = await api.get('/api/agent/skills');
    } catch (e) {
      /* 接口未就绪时仍可打开页面 */
    }

    const messages = [{
      role: 'assistant',
      text: '你好，我是平台的智能助手。可以直接说「帮我抓取今天的数据」，我会调用对应的取数任务并把执行结果回传给你。',
      time: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
    }];
    const timers = new Map();
    let sending = false;
    let dryRun = false;

    function quickList() {
      if (!skills.length) return QUICK;
      const items = skills.map((s) => s.examples && s.examples[0]).filter(Boolean);
      return items.length ? items.slice(0, 4) : QUICK;
    }

    function skillChips() {
      if (!skills.length) return '<span class="cell-sub">加载中…</span>';
      return skills.map((s) => `<button class="skill-chip" data-skill-example="${esc(s.examples[0] || s.name)}" title="${esc(s.description)}">
        ${icon(SKILL_ICON[s.name] || 'terminal', 13)} ${esc(s.label || s.name)}
      </button>`).join('');
    }

    function draw() {
      container.innerHTML = `<div class="chat-shell">
        <div class="chat-head">
          <div class="chat-head-title">${icon('chart', 15)} 可调用的 Skill</div>
          <div class="chat-skills">${skillChips()}</div>
        </div>
        <div class="chat-log" id="chat-log">
          <div class="chat-log-inner">${
            messages.length === 1
              ? `<div class="chat-welcome">
                   <div class="chat-welcome-icon">${icon('sparkles', 26)}</div>
                   <h2>你好，我是智能助手</h2>
                   <p>用一句话描述需求，我会调用后台取数任务并把结果回传给你</p>
                 </div>`
              : messages.map(messageHtml).join('')
          }</div>
        </div>
        <div class="chat-quick">
          ${quickList().map((q) => `<button class="chat-pill" data-quick="${esc(q)}">${esc(q)}</button>`).join('')}
        </div>
        <div class="chat-compose-wrap">
          <div class="chat-settings-panel" id="chat-settings-panel" hidden>
            <label class="checkline"><input type="checkbox" id="chat-dry" ${dryRun ? 'checked' : ''} /> 试运行（只抓取不写业务库）</label>
            <span class="cell-sub">试运行仍会创建任务记录，便于查看日志</span>
          </div>
          <div class="chat-composer">
            <button class="btn ghost sm" id="chat-settings" title="发送设置">${icon('settings', 15)}</button>
            <textarea id="chat-input" rows="1" placeholder="输入指令，例如：帮我抓取今天的数据"></textarea>
            <button class="btn primary round" id="chat-send">${icon('play', 14)} 发送</button>
          </div>
        </div>
      </div>`;
      const log = $('#chat-log', container);
      log.scrollTop = log.scrollHeight;
      messages.forEach((m) => {
        if (m.card && ['queued', 'running'].includes(m.card.status)) watchRun(m.card);
      });
    }

    function updateCard(card, run) {
      const root = container.querySelector(`[data-run-id="${card.run_id}"]`);
      if (!root) return;
      const status = run.status || card.status;
      const progress = Number(run.progress || 0);
      const rows = (run.summary || {})['入库成功'] || (run.summary || {})['提取条数'] || 0;
      const badgeEl = root.querySelector('[data-run-status]');
      if (badgeEl) {
        badgeEl.className = 'badge ' + (['success', 'failed', 'running', 'queued', 'timeout', 'canceled'].includes(status) ? status : 'plain');
        badgeEl.textContent = STATUS_LABEL[status] || status;
      }
      const stage = root.querySelector('[data-run-stage]');
      if (stage) stage.textContent = stageText({ ...card, status, progress });
      const percent = root.querySelector('[data-run-progress]');
      if (percent) percent.textContent = progress + '%';
      const bar = root.querySelector('[data-run-bar]');
      if (bar) bar.style.width = progress + '%';
      const logTail = root.querySelector('[data-run-log]');
      if (logTail && run.log_tail) logTail.textContent = run.log_tail;
      const rowsEl = root.querySelector('[data-run-rows]');
      if (rowsEl) rowsEl.textContent = rows;
      if (!['queued', 'running'].includes(status)) root.dataset.done = 'true';
      card.status = status;
      card.progress = progress;
      card.rows = rows;
      card.log_tail = run.log_tail || card.log_tail;
    }

    function startFallback(card, handle) {
      if (handle.fallback) return;
      handle.fallback = setInterval(async () => {
        try {
          const run = await api.get(`/api/agent/runs/${card.run_id}`);
          updateCard(card, run);
          if (!['queued', 'running'].includes(run.status)) handle.close();
        } catch (e) {
          handle.close();
        }
      }, 2000);
    }

    function watchRun(card) {
      if (timers.has(card.run_id)) return;
      const handle = { socket: null, fallback: null };
      handle.close = () => {
        if (handle.fallback) clearInterval(handle.fallback);
        if (handle.socket) handle.socket.close();
        timers.delete(card.run_id);
      };
      timers.set(card.run_id, handle);

      const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
      const url = `${scheme}://${location.host}/ws/runs/${card.run_id}?token=${encodeURIComponent(getToken())}`;
      try {
        const socket = new WebSocket(url);
        handle.socket = socket;
        socket.onmessage = (ev) => {
          const run = JSON.parse(ev.data);
          if (run.error && !run.status) return;
          updateCard(card, run);
          if (run.done) handle.close();
        };
        socket.onerror = () => startFallback(card, handle);
        socket.onclose = () => {
          if (timers.has(card.run_id) && !handle.fallback) startFallback(card, handle);
        };
      } catch (e) {
        startFallback(card, handle);
      }
    }

    async function send(text, options = {}) {
      if (sending) return;
      const input = $('#chat-input', container);
      const value = (text || (input && input.value) || '').trim();
      if (!value) return;
      sending = true;
      const time = new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
      messages.push({ role: 'user', text: options.display || value, time });
      messages.push({ role: 'assistant', text: '正在理解您的指令…', time });
      draw();
      try {
        const body = { message: value, dry_run: dryRun };
        if (options.pipeline_id) body.pipeline_id = options.pipeline_id;
        const result = await api.post('/api/agent/chat', body);
        const last = messages[messages.length - 1];
        last.text = result.reply || '已处理。';
        last.card = result.card;
        last.skill = result.skill;
      } catch (err) {
        messages[messages.length - 1].text = '调用失败：' + err.message;
      } finally {
        sending = false;
        draw();
      }
    }

    function onClick(ev) {
      const quick = ev.target.closest('[data-quick]');
      if (quick) { send(quick.dataset.quick); return; }
      const skill = ev.target.closest('[data-skill-example]');
      if (skill) { send(skill.dataset.skillExample); return; }
      const runBtn = ev.target.closest('[data-run-pipeline]');
      if (runBtn) {
        const name = runBtn.dataset.runName || '该任务';
        send('帮我抓取今天的数据', { pipeline_id: Number(runBtn.dataset.runPipeline), display: `运行「${name}」今天的数据` });
        return;
      }
      const open = ev.target.closest('[data-open-run]');
      if (open) { navigate('/runs/' + open.dataset.openRun); return; }
      const exp = ev.target.closest('[data-export]');
      if (exp) { download(exp.dataset.export, exp.dataset.exportName || 'download'); return; }
      if (ev.target.closest('[data-open-insights]')) { navigate('/insights'); return; }
      if (ev.target.closest('#chat-send')) { send(); return; }
      if (ev.target.closest('#chat-settings')) {
        const panel = $('#chat-settings-panel', container);
        if (panel) panel.hidden = !panel.hidden;
      }
    }

    function onInput(ev) {
      if (!ev.target.matches('[data-list-search]')) return;
      const query = ev.target.value.trim().toLowerCase();
      const card = ev.target.closest('[data-card-type="list"]');
      if (!card) return;
      let count = 0;
      card.querySelectorAll('[data-task-row]').forEach((row) => {
        const hit = (row.dataset.search || '').includes(query);
        row.hidden = !hit;
        if (hit) count += 1;
      });
      const label = card.querySelector('[data-list-count]');
      if (label) label.textContent = count + ' 项';
    }

    function onChange(ev) {
      if (ev.target.id === 'chat-dry') dryRun = ev.target.checked;
    }

    function onKeydown(ev) {
      if (ev.target.id === 'chat-input' && ev.key === 'Enter' && !ev.shiftKey) {
        ev.preventDefault();
        send();
      }
    }

    container.addEventListener('click', onClick);
    container.addEventListener('input', onInput);
    container.addEventListener('change', onChange);
    container.addEventListener('keydown', onKeydown);
    draw();

    return () => {
      timers.forEach((handle) => {
        if (handle && typeof handle.close === 'function') handle.close();
        else clearInterval(handle);
      });
      timers.clear();
      container.removeEventListener('click', onClick);
      container.removeEventListener('input', onInput);
      container.removeEventListener('change', onChange);
      container.removeEventListener('keydown', onKeydown);
    };
  },
};
