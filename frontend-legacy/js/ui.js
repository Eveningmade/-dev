/* 通用 UI 组件与工具 */

export function esc(value) {
  if (value === null || value === undefined) return '';
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function node(htmlStr) {
  const tpl = document.createElement('template');
  tpl.innerHTML = htmlStr.trim();
  return tpl.content.firstElementChild;
}

export function $(sel, root = document) {
  return root.querySelector(sel);
}

export function $$(sel, root = document) {
  return Array.from(root.querySelectorAll(sel));
}

export function on(root, sel, event, handler) {
  root.addEventListener(event, (ev) => {
    const target = ev.target.closest(sel);
    if (target && root.contains(target)) handler(ev, target);
  });
}

/* ---------------- 图标 ---------------- */
const ICONS = {
  dashboard: 'M3 13h8V3H3v10zm0 8h8v-6H3v6zm10 0h8V11h-8v10zm0-18v6h8V3h-8z',
  script: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8l-6-6zm-1 7V3.5L18.5 9H13z',
  run: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm-1 14.5v-9l7 4.5-7 4.5z',
  schedule: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 10.6l4 2.4-.9 1.5-5.1-3V6h2v6.6z',
  bell: 'M12 22a2.5 2.5 0 0 0 2.45-2h-4.9A2.5 2.5 0 0 0 12 22zm7-5v-1l-1.5-2v-4.5A7.5 7.5 0 0 0 13 3.2V2h-2v1.2A7.5 7.5 0 0 0 6.5 9.5V14L5 16v1h14z',
  key: 'M12.6 10a4.5 4.5 0 1 0-4.1 4.47V20h2.5v-2h2v-2h-1.9v-1.2a4.5 4.5 0 0 0 1.5-4.8zM8.5 8a1.3 1.3 0 1 1 0 2.6 1.3 1.3 0 0 1 0-2.6z',
  database: 'M12 2C7.6 2 4 3.4 4 5.2v13.6C4 20.6 7.6 22 12 22s8-1.4 8-3.2V5.2C20 3.4 16.4 2 12 2zm0 2c3.9 0 6 .9 6 1.2S15.9 6.4 12 6.4 6 5.5 6 5.2 8.1 4 12 4zm6 14.8c0 .3-2.1 1.2-6 1.2s-6-.9-6-1.2v-2.2c1.4.7 3.6 1 6 1s4.6-.3 6-1v2.2zm0-5c0 .3-2.1 1.2-6 1.2s-6-.9-6-1.2v-2.2c1.4.7 3.6 1 6 1s4.6-.3 6-1v2.2z',
  server: 'M4 3h16a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1zm0 11h16a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-5a1 1 0 0 1 1-1zm2 1.5a1 1 0 1 0 0 2 1 1 0 0 0 0-2zm0-11a1 1 0 1 0 0 2 1 1 0 0 0 0-2z',
  settings: 'M19.4 13a7.9 7.9 0 0 0 0-2l2-1.6-2-3.4-2.4 1a8 8 0 0 0-1.7-1L14.9 3h-3.8l-.4 2.6a8 8 0 0 0-1.7 1l-2.4-1-2 3.4L6.6 11a7.9 7.9 0 0 0 0 2l-2 1.6 2 3.4 2.4-1a8 8 0 0 0 1.7 1l.4 2.6h3.8l.4-2.6a8 8 0 0 0 1.7-1l2.4 1 2-3.4-2-1.6zM13 15.5a3.5 3.5 0 1 1 0-7 3.5 3.5 0 0 1 0 7z',
  plus: 'M11 5h2v6h6v2h-6v6h-2v-6H5v-2h6V5z',
  search: 'M15.5 14h-.8l-.3-.3a6.5 6.5 0 1 0-.7.7l.3.3v.8l5 5 1.5-1.5-5-5zm-6 0a4.5 4.5 0 1 1 0-9 4.5 4.5 0 0 1 0 9z',
  refresh: 'M17.6 6.4A8 8 0 1 0 20 12h-2a6 6 0 1 1-1.8-4.3L13 11h7V4l-2.4 2.4z',
  play: 'M8 5v14l11-7L8 5z',
  stop: 'M6 6h12v12H6z',
  file: 'M6 2h8l6 6v14H6V2zm7 1.5V9h5.5L13 3.5z',
  import: 'M12 3v10.6l3.3-3.3 1.4 1.4L12 17.4l-4.7-5.7 1.4-1.4L12 13.6V3zM5 19h14v2H5v-2z',
  export: 'M12 17.4V6.8L8.7 10.1 7.3 8.7 12 3l4.7 5.7-1.4 1.4L12 6.8v10.6zM5 19h14v2H5v-2z',
  trash: 'M9 3h6l1 2h4v2H4V5h4l1-2zM5 9h14l-1 12H6L5 9z',
  edit: 'M3 17.2V21h3.8L18.3 9.5l-3.8-3.8L3 17.2zM20.7 7.1a1 1 0 0 0 0-1.4l-2.4-2.4a1 1 0 0 0-1.4 0l-1.6 1.6 3.8 3.8 1.6-1.6z',
  close: 'M6.4 5 12 10.6 17.6 5 19 6.4 13.4 12 19 17.6 17.6 19 12 13.4 6.4 19 5 17.6 10.6 12 5 6.4 6.4 5z',
  check: 'M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4L9 16.2z',
  download: 'M12 16 6 10l1.4-1.4L11 12.2V3h2v9.2l3.6-3.6L18 10l-6 6zM5 19h14v2H5v-2z',
  terminal: 'M3 4h18v16H3V4zm2 2v12h14V6H5zm2.5 2.3 2.7 2.7-2.7 2.7 1.1 1.1L12.5 11 8.6 7.2 7.5 8.3zm5.5 5.2h5v1.5h-5v-1.5z',
  users: 'M16 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM8 12a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zm8 1.5c-2.7 0-5 1.3-5 3V19h10v-2.5c0-1.7-2.3-3-5-3zm-8 .5c-3 0-5.5 1.4-5.5 3.2V19H9v-2c0-1.1.6-2.1 1.6-2.9-.5-.1-1.1-.1-1.6-.1z',
  chart: 'M4 20h16v2H4v-2zm2-9h3v7H6v-7zm4.5-5h3v12h-3V6zM15 9h3v9h-3V9z',
  info: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z',
  warn: 'M12 2 1 21h22L12 2zm1 15h-2v-2h2v2zm0-4h-2V9h2v4z',
  logout: 'M16 13v-2H7V8l-5 4 5 4v-3h9zm3-10h-6V1h6a2 2 0 0 1 2 2v18a2 2 0 0 1-2 2h-6v-2h6V3z',
  link: 'M10.6 13.4a1 1 0 0 1 0-1.4l1.4-1.4a1 1 0 0 1 1.4 1.4l-1.4 1.4a1 1 0 0 1-1.4 0zM7.8 16.2a4 4 0 0 1 0-5.6l2.8-2.8 1.4 1.4-2.8 2.8a2 2 0 0 0 2.8 2.8l2.8-2.8 1.4 1.4-2.8 2.8a4 4 0 0 1-5.6 0zm8.4-8.4-1.4-1.4 1.4-1.4a4 4 0 0 1 5.6 5.6l-1.4 1.4-1.4-1.4 1.4-1.4a2 2 0 0 0-2.8-2.8l-1.4 1.4z',
  copy: 'M16 1H4a2 2 0 0 0-2 2v14h2V3h12V1zm3 4H8a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2z',
  eye: 'M12 5c-5 0-9 4.5-9 7s4 7 9 7 9-4.5 9-7-4-7-9-7zm0 11.5a4.5 4.5 0 1 1 0-9 4.5 4.5 0 0 1 0 9zm0-2a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z',
  send: 'M22 2 11 13 M22 2l-7 20-4-9-9-4 20-7z',
  sparkles: 'M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9L12 3z M19 15l.8 2.2 2.2.8-2.2.8L19 21l-.8-2.2-2.2-.8 2.2-.8L19 15z',
  'chevron-down': 'M6 9l6 6 6-6',
};

export function icon(name, size = 16, cls = '') {
  const path = ICONS[name] || ICONS.info;
  return `<svg class="${cls}" viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>`;
}

/* ---------------- 格式化 ---------------- */
export function fmtTime(value, withSeconds = true) {
  if (!value) return '-';
  const text = String(value).replace('T', ' ');
  return withSeconds ? text.slice(0, 19) : text.slice(0, 16);
}

export function fmtRelative(value) {
  if (!value) return '-';
  const time = new Date(String(value).replace(' ', 'T')).getTime();
  if (Number.isNaN(time)) return value;
  const diff = Math.floor((Date.now() - time) / 1000);
  if (diff < 5) return '刚刚';
  if (diff < 60) return diff + ' 秒前';
  if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
  if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
  if (diff < 86400 * 7) return Math.floor(diff / 86400) + ' 天前';
  return fmtTime(value, false);
}

export function fmtDuration(ms) {
  if (!ms) return '-';
  if (ms < 1000) return ms + 'ms';
  const sec = ms / 1000;
  if (sec < 60) return sec.toFixed(1) + 's';
  const min = Math.floor(sec / 60);
  const rest = Math.round(sec % 60);
  if (min < 60) return `${min}分${rest}秒`;
  const hour = Math.floor(min / 60);
  return `${hour}小时${min % 60}分`;
}

export function fmtBytes(size) {
  if (!size) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let index = 0;
  let value = size;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return value.toFixed(index === 0 ? 0 : 1) + ' ' + units[index];
}

export const STATUS_TEXT = {
  queued: '排队中',
  running: '执行中',
  success: '成功',
  warning: '抓取不完整',
  failed: '失败',
  timeout: '超时',
  canceled: '已取消',
  skipped: '已跳过',
  online: '在线',
  offline: '离线',
  disabled: '已停用',
};

export function statusBadge(status) {
  const text = STATUS_TEXT[status] || status || '-';
  const cls = ['success', 'warning', 'failed', 'running', 'queued', 'timeout', 'canceled', 'online', 'offline'].includes(status)
    ? status
    : '';
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}

export const TYPE_TEXT = { python: 'Python 脚本', yingdao: '影刀流程', sql: 'SQL 语句' };
export const TRIGGER_TEXT = { manual: '手动', schedule: '定时', api: '接口', retry: '重跑', auto: '自动' };
export const KIND_TEXT = { run: '业务运行', login: '登录', check: '登录态检测', pipeline: '接口取数' };

export function kindBadge(kind) {
  const tone = kind === 'login' ? 'primary' : kind === 'check' ? 'timeout' : kind === 'pipeline' ? 'success' : '';
  return `<span class="badge plain ${tone}">${esc(KIND_TEXT[kind] || kind || '业务运行')}</span>`;
}

export const LOGIN_STATUS_TEXT = {
  valid: '登录有效',
  invalid: '登录失效',
  logging: '登录中',
  manual: '等待人工登录',
  unknown: '未登录',
};

/** 获取 Cookie 的通道（逐级降级）：自动登录 → 影刀流程 → 人工登录 */
export const CHANNEL_TEXT = { auto: '自动登录', yingdao: '影刀流程', manual: '人工登录' };
export const CHANNEL_TEXT_FULL = {
  auto: '自动登录（无头浏览器）',
  yingdao: '影刀流程登录（开放接口 / HTTP 调用）',
  manual: '人工登录（弹出浏览器窗口）',
};
export const CHANNEL_ORDER = ['auto', 'yingdao', 'manual'];

/** 登录任务使用的通道（平台写入 params._login_channel） */
export function loginChannel(run) {
  const params = (run && run.params) || {};
  if (CHANNEL_TEXT[params._login_channel]) return params._login_channel;
  return params.headless === false ? 'manual' : 'auto';
}

/** 登录任务的降级链路（平台写入 params._login_chain.channels） */
export function loginChain(run) {
  const params = (run && run.params) || {};
  const chain = ((params._login_chain || {}).channels || []).filter((item) => CHANNEL_TEXT[item]);
  return chain.length ? chain : [loginChannel(run)];
}

/** 链路文本，当前通道用【】标出 */
export function loginChainText(run) {
  const current = loginChannel(run);
  return loginChain(run)
    .map((item) => (item === current ? `【${CHANNEL_TEXT[item]}】` : CHANNEL_TEXT[item]))
    .join(' → ');
}

export function channelBadge(run) {
  const channel = loginChannel(run);
  const tone = channel === 'yingdao' ? 'primary' : channel === 'manual' ? 'queued' : '';
  return `<span class="badge plain ${tone}">${esc(CHANNEL_TEXT[channel] || channel)}</span>`;
}

/** 登录任务是否由「无头登录失败自动转人工」发起 */
export function isManualRun(run) {
  const params = (run && run.params) || {};
  return params.headless === false;
}

/** 登录任务是否由「上一通道失败自动降级」发起 */
export function isFallbackRun(run) {
  const params = (run && run.params) || {};
  return Boolean(((params._login_chain || {}).origin) || params._login_fallback);
}

export function typeBadge(type) {
  const color = type === 'yingdao' ? 'primary' : type === 'sql' ? 'timeout' : 'success';
  return `<span class="badge plain ${color}" style="background:var(--gray-100)">${esc(TYPE_TEXT[type] || type)}</span>`;
}

export function jsonPretty(value) {
  try {
    return JSON.stringify(value, null, 2);
  } catch (e) {
    return String(value);
  }
}

export function parseJsonSafe(text, fallback = null) {
  if (text === undefined || text === null || text === '') return fallback;
  try {
    return JSON.parse(text);
  } catch (e) {
    return fallback;
  }
}

/* ---------------- Toast ---------------- */
export function toast(message, type = 'info', timeout = 3200) {
  const root = document.getElementById('toast-root');
  const glyph = type === 'error' ? icon('warn', 14) : type === 'success' ? icon('check', 14) : icon('info', 14);
  const box = node(`<div class="toast ${type}">${glyph}<span>${esc(message)}</span></div>`);
  root.appendChild(box);
  setTimeout(() => {
    box.style.transition = 'opacity .2s, transform .2s';
    box.style.opacity = '0';
    box.style.transform = 'translateX(12px)';
    setTimeout(() => box.remove(), 220);
  }, timeout);
}

/* ---------------- Modal ---------------- */
export function openModal({ title, body, footer = '', width = '', onMount, closeOnMask = true }) {
  const root = document.getElementById('modal-root');
  const mask = node(`
    <div class="modal-mask">
      <div class="modal ${width}">
        <div class="modal-head">
          <h3>${esc(title || '')}</h3>
          <button class="x" data-close>&times;</button>
        </div>
        <div class="modal-body"></div>
        ${footer ? `<div class="modal-foot">${footer}</div>` : ''}
      </div>
    </div>`);
  const bodyEl = $('.modal-body', mask);
  if (typeof body === 'string') bodyEl.innerHTML = body;
  else if (body) bodyEl.appendChild(body);

  function close() {
    mask.remove();
    document.removeEventListener('keydown', onKey);
  }
  function onKey(ev) {
    if (ev.key === 'Escape') close();
  }
  document.addEventListener('keydown', onKey);
  mask.addEventListener('click', (ev) => {
    if (ev.target === mask && closeOnMask) close();
    if (ev.target.closest('[data-close]')) close();
  });
  root.appendChild(mask);
  const handle = { root: mask, body: bodyEl, close };
  if (onMount) onMount(handle);
  return handle;
}

export function confirmBox(message, { title = '请确认', danger = false, okText = '确定' } = {}) {
  return new Promise((resolve) => {
    const modal = openModal({
      title,
      width: 'slim',
      body: `<div style="font-size:13.5px;line-height:1.75;color:var(--gray-700)">${message}</div>`,
      footer: `<button class="btn" data-close>取消</button>
               <button class="btn ${danger ? 'danger' : 'primary'}" data-ok>${esc(okText)}</button>`,
      onMount({ root, close }) {
        $('[data-ok]', root).addEventListener('click', () => {
          close();
          resolve(true);
        });
        root.addEventListener('click', (ev) => {
          if (ev.target.closest('[data-close]') || ev.target === root) {
            setTimeout(() => resolve(false), 0);
          }
        });
      },
    });
    void modal;
  });
}

/* ---------------- 动态表单 ---------------- */
export function fieldHtml(field, value) {
  const name = field.name;
  const label = esc(field.label || name);
  const required = field.required ? '<span class="required">*</span>' : '';
  const help = field.help ? `<div class="help">${field.help}</div>` : '';

  // 自定义块：用于把复杂控件（如平台 + 多选列表）插进表单的指定位置
  if (field.type === 'html') {
    return `<div class="field full" style="grid-column:1/-1">${field.html || ''}${help}</div>`;
  }
  const attr = `data-field="${esc(name)}"`;
  if (field.type === 'checkbox' || field.type === 'bool') {
    return `<label class="checkline ${field.full ? 'full' : ''}">
      <input type="checkbox" ${attr} ${value ? 'checked' : ''}> <span>${label}</span>
      ${field.required ? '<span class="required">*</span>' : ''}
    </label>${help}`;
  }
  if (field.type === 'select') {
    const options = (field.options || [])
      .map((opt) => {
        const val = typeof opt === 'object' ? opt.value : opt;
        const text = typeof opt === 'object' ? opt.label : opt;
        return `<option value="${esc(val)}" ${String(val) === String(value ?? '') ? 'selected' : ''}>${esc(text)}</option>`;
      })
      .join('');
    return `<div class="field ${field.full ? 'full' : ''}">
      <label>${label} ${required}</label>
      <select ${attr}>${options}</select>${help}</div>`;
  }
  if (field.type === 'textarea' || field.type === 'code') {
    const current = value === undefined || value === null ? '' : String(value);
    return `<div class="field ${field.full ? 'full' : ''}" style="grid-column:1/-1">
      <label>${label} ${required}</label>
      <textarea ${attr} rows="${field.rows || 6}" placeholder="${esc(field.placeholder || '')}">${esc(current)}</textarea>${help}</div>`;
  }
  if (field.type === 'number') {
    return `<div class="field ${field.full ? 'full' : ''}">
      <label>${label} ${required}</label>
      <input type="number" ${attr} value="${esc(value ?? field.default ?? '')}" placeholder="${esc(field.placeholder || '')}">${help}</div>`;
  }
  const inputType = field.type === 'password' ? 'password' : 'text';
  return `<div class="field ${field.full ? 'full' : ''}">
    <label>${label} ${required}</label>
    <input type="${inputType}" ${attr} value="${esc(value ?? field.default ?? '')}" placeholder="${esc(
    field.placeholder || ''
  )}" autocomplete="off">${help}</div>`;
}

export function collectForm(root) {
  const data = {};
  $$('[data-field]', root).forEach((el) => {
    const key = el.dataset.field;
    if (el.type === 'checkbox') data[key] = el.checked;
    else if (el.type === 'number') data[key] = el.value === '' ? null : Number(el.value);
    else data[key] = el.value;
  });
  return data;
}

export function formModal({ title, fields, values = {}, submitText = '保存', width = '', onSubmit, extra = '', onMount: afterMount }) {
  const body = `<div class="form-grid">${(fields || [])
    .map((field) => fieldHtml(field, values[field.name] !== undefined ? values[field.name] : field.default))
    .join('')}</div>${extra}`;
  return openModal({
    title,
    width,
    body,
    footer: `<button class="btn" data-close>取消</button>
             <button class="btn primary" data-submit>${esc(submitText)}</button>`,
    onMount(handle) {
      const { root, close } = handle;
      const button = $('[data-submit]', root);
      button.addEventListener('click', async () => {
        const data = collectForm(root);
        for (const field of fields || []) {
          if (field.required) {
            const value = data[field.name];
            if (value === '' || value === null || value === undefined || value === false) {
              toast(`请填写「${field.label || field.name}」`, 'warn');
              return;
            }
          }
        }
        button.disabled = true;
        button.textContent = '处理中...';
        try {
          await onSubmit(data, { close, root });
        } catch (err) {
          toast(err.message || '操作失败', 'error');
        } finally {
          button.disabled = false;
          button.textContent = submitText;
        }
      });
      // 调用方传入的 onMount：用于给表单挂自定义控件（下拉、级联、预览等）
      if (typeof afterMount === 'function') afterMount(handle);
    },
  });
}

export function showJson(title, data, subtitle = '') {
  return openModal({
    title,
    width: 'wide',
    body: `${subtitle ? `<div class="hint-bar">${icon('info')}<span>${esc(subtitle)}</span></div>` : ''}
      <pre class="code">${esc(jsonPretty(data))}</pre>`,
    footer: `<button class="btn" data-close>关闭</button>`,
  });
}

export function copyText(text) {
  const run = async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast('已复制到剪贴板', 'success');
    } catch (e) {
      const area = document.createElement('textarea');
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand('copy');
      area.remove();
      toast('已复制到剪贴板', 'success');
    }
  };
  return run();
}

export function empty(htmlStr, tip = '暂无数据') {
  return `<div class="empty"><div class="big">◌</div>${htmlStr || tip}</div>`;
}

/** 把平台内部标记渲染成更易读的日志文本（下载的原始日志不受影响）。 */
export function formatLog(text) {
  return String(text || '')
    .replace(/##SP_PROGRESS##\s*(\{[^\n]*\})/g, (m, json) => {
      try {
        return '[进度] ' + (JSON.parse(json).percent ?? '') + '%';
      } catch (e) {
        return m;
      }
    })
    .replace(/##SP_RESULT##\s*/g, '[结果] ')
    .replace(/##SP_DONE##[^\n]*\n?/g, '');
}

/** 二维表渲染（取数结果、预览、SQL 结果共用）。 */
export function tableHtml(columns, rows, maxHeight = 360, minWidth = 600) {
  if (!columns || !columns.length) return '<div class="empty">暂无数据</div>';
  const data = rows || [];
  return `<div class="table-wrap" style="max-height:${maxHeight}px;overflow:auto">
      <table class="tbl" style="min-width:${Math.max(minWidth, columns.length * 130)}px">
        <thead><tr>${columns.map((c) => `<th>${esc(c)}</th>`).join('')}</tr></thead>
        <tbody>${
          data
            .map(
              (row) =>
                `<tr>${row
                  .map((v) => {
                    const text = v === null || v === undefined ? '' : typeof v === 'object' ? jsonPretty(v) : String(v);
                    return `<td class="mono" style="max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(
                      text
                    )}">${esc(text)}</td>`;
                  })
                  .join('')}</tr>`
            )
            .join('') || ''
        }</tbody>
      </table>
      <div class="cell-sub" style="padding:8px 12px">共 ${data.length} 行${
    data.length >= 50 ? '（预览最多显示 50 行）' : ''
  }</div>
    </div>`;
}

export function progressBar(percent) {
  return `<div class="progress"><i style="width:${Math.max(0, Math.min(100, percent || 0))}%"></i></div>`;
}
