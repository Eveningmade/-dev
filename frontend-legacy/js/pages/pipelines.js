/* 接口取数：配置请求 → 提取 JSON 字段 → 可选 Python 处理 → 字段映射入库 */
import { api, canEdit, download } from '../api.js';
import {
  $,
  $$,
  confirmBox,
  copyText,
  esc,
  fmtDuration,
  fmtTime,
  icon,
  jsonPretty,
  node,
  openModal,
  statusBadge,
  tableHtml,
  toast,
} from '../ui.js';
import { navigate } from '../router.js';

// 任务截图：带登录态取图并支持点击放大（<img src> 直接请求接口会 401）
const _noteImgCache = {};
const loadNoteImg = (pipelineId, noteId) => {
  const key = `${pipelineId}/${noteId}`;
  if (_noteImgCache[key]) return Promise.resolve(_noteImgCache[key]);
  return api.blobUrl(`/api/pipelines/${pipelineId}/notes/${noteId}/file`).then((url) => {
    _noteImgCache[key] = url;
    return url;
  });
};
const previewNoteImg = (url, title) =>
  openModal({
    title: title || '截图预览',
    width: 'xwide',
    body: `<div style="text-align:center"><img src="${url}" style="max-width:100%;max-height:72vh;object-fit:contain"></div>`,
    footer: `<button class="btn" data-close>关闭</button>`,
  });

const HTTP_METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'];
const EMPTY_ROW = (attrs) => `<div class="kv-row" ${attrs}>`;

/* ---------------- 粘贴请求 → 接口配置（类似影刀「智能识别填入」） ---------------- */
// 拆分命令行参数：支持单引号/双引号、\" 转义
function splitCmdTokens(line) {
  const out = [];
  let cur = '';
  let quote = null;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (quote) {
      if (ch === '\\' && quote === '"' && i + 1 < line.length) {
        cur += line[i + 1];
        i += 1;
        continue;
      }
      if (ch === quote) {
        quote = null;
        continue;
      }
      cur += ch;
    } else if (ch === "'" || ch === '"') {
      quote = ch;
    } else if (/\s/.test(ch)) {
      if (cur) out.push(cur);
      cur = '';
    } else {
      cur += ch;
    }
  }
  if (cur) out.push(cur);
  return out;
}

const DROP_HEADERS = new Set(['cookie', 'content-length', 'host', 'connection', 'accept-encoding']);

function looksLikeDate(key, value) {
  // 只有「日期类字段 + 形似日期」的值才替换成占位符，避免误伤商品编码等数字
  if (!/(date|day|日期|时间|period|stat|dt)/i.test(String(key || ''))) return '';
  const text = String(value || '').trim();
  if (/^\d{8}$/.test(text)) {
    const y = Number(text.slice(0, 4));
    const m = Number(text.slice(4, 6));
    const d = Number(text.slice(6, 8));
    if (y >= 2020 && y <= 2035 && m >= 1 && m <= 12 && d >= 1 && d <= 31) return '{{date_compact}}';
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return '{{date}}';
  if (/^\d{4}\/\d{2}\/\d{2}$/.test(text)) return '{{date_slash}}';
  return '';
}

function fillDatePlaceholders(node, counter) {
  if (Array.isArray(node)) {
    node.forEach((item) => fillDatePlaceholders(item, counter));
    return node;
  }
  if (node && typeof node === 'object') {
    Object.keys(node).forEach((key) => {
      const value = node[key];
      if (value && typeof value === 'object') {
        fillDatePlaceholders(value, counter);
        return;
      }
      const holder = looksLikeDate(key, value);
      if (holder) {
        node[key] = holder;
        counter.count += 1;
      }
    });
  }
  return node;
}

function parseBodyContent(type, raw) {
  const text = String(raw || '').trim();
  if (!text) return { bodyType: 'none', body: '' };
  const isJsonType = /json/i.test(type || '');
  if (isJsonType || text.startsWith('{') || text.startsWith('[')) {
    try {
      return { bodyType: 'json', body: JSON.parse(text) };
    } catch (err) {
      return { bodyType: 'json', body: text };
    }
  }
  if (/x-www-form-urlencoded/i.test(type || '') || (/^[^=&<>\s]+=[^&]*/.test(text) && !/<[a-z]/i.test(text))) {
    const obj = {};
    new URLSearchParams(text).forEach((value, key) => {
      obj[key] = value;
    });
    return { bodyType: 'form', body: obj };
  }
  return { bodyType: 'text', body: text };
}

function parseCurlRequest(text) {
  const flat = text
    .replace(/\\\r?\n/g, ' ')
    .replace(/\^\r?\n/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  const tokens = splitCmdTokens(flat);
  let method = '';
  let url = '';
  const headers = {};
  const dataParts = [];
  const take = (index) => tokens[index] || '';
  for (let i = 1; i < tokens.length; i += 1) {
    const token = tokens[i];
    if (/^(-X|--request)$/i.test(token)) {
      method = take(i + 1).toUpperCase();
      i += 1;
    } else if (/^(-H|--header)$/i.test(token)) {
      const header = take(i + 1);
      const pos = header.indexOf(':');
      if (pos > 0) {
        const name = header.slice(0, pos).trim();
        const value = header.slice(pos + 1).trim();
        if (!DROP_HEADERS.has(name.toLowerCase())) headers[name] = value;
      }
      i += 1;
    } else if (/^(-d|--data|--data-raw|--data-binary|--data-urlencode)$/i.test(token)) {
      dataParts.push(take(i + 1));
      i += 1;
    } else if (/^--url$/i.test(token)) {
      url = take(i + 1);
      i += 1;
    } else if (/^(-b|--cookie|-c|--cookie-jar|-o|--output|-x|--proxy)$/i.test(token)) {
      i += 1; // 忽略值
    } else if (!token.startsWith('-') && !url && /^https?:\/\//i.test(token)) {
      url = token;
    }
  }
  if (!url) throw new Error('没有识别到接口地址（需要完整 http/https 链接）');
  const rawBody = dataParts.filter(Boolean).join('&');
  const contentType = Object.keys(headers).find((k) => k.toLowerCase() === 'content-type');
  const parsed = parseBodyContent(contentType ? headers[contentType] : '', rawBody);
  return {
    method: method || (rawBody ? 'POST' : 'GET'),
    url,
    headers,
    ...parsed,
  };
}

function parseRawHttpRequest(text) {
  const normalized = text.replace(/\r\n/g, '\n');
  const [head, ...rest] = normalized.split('\n\n');
  const lines = head.split('\n');
  const first = lines.shift() || '';
  const matched = first.match(/^([A-Z]+)\s+(\S+)/i);
  if (!matched) throw new Error('无法识别请求行（应为 METHOD URL HTTP/1.1）');
  const headers = {};
  lines.forEach((line) => {
    const pos = line.indexOf(':');
    if (pos <= 0) return;
    const name = line.slice(0, pos).trim();
    const value = line.slice(pos + 1).trim();
    if (!DROP_HEADERS.has(name.toLowerCase())) headers[name] = value;
  });
  const contentType = Object.keys(headers).find((k) => k.toLowerCase() === 'content-type');
  const parsed = parseBodyContent(contentType ? headers[contentType] : '', rest.join('\n\n'));
  return { method: matched[1].toUpperCase(), url: matched[2], headers, ...parsed };
}

// 支持：cURL（浏览器/Postman/Fiddler 复制）、原始 HTTP 报文、纯 JSON（只识别请求体）、纯 URL
function parsePastedRequest(raw) {
  const text = String(raw || '').trim();
  if (!text) throw new Error('请先粘贴请求内容');
  if (text.startsWith('{') || text.startsWith('[')) {
    const parsed = parseBodyContent('application/json', text);
    return { method: 'POST', url: '', headers: {}, ...parsed, partial: true };
  }
  if (/^curl\b/i.test(text) || /["']?curl(\.exe)?["']?\s+-/i.test(text)) return parseCurlRequest(text);
  if (/^[A-Z]+\s+\S+\s+HTTP\/\d/i.test(text)) return parseRawHttpRequest(text);
  if (/^https?:\/\//i.test(text)) {
    return { method: 'GET', url: text, headers: {}, bodyType: 'none', body: '' };
  }
  throw new Error('无法识别：支持 cURL 命令（浏览器/Postman 的 Copy as cURL）、原始 HTTP 报文、纯 JSON 请求体');
}

/* ---------------- 通用：键值对编辑器 ---------------- */
function kvEditor(name, obj, keyPlaceholder = '参数名', valuePlaceholder = '值', hint = '') {
  const entries = Object.entries(obj || {});
  const rows = (entries.length ? entries : [['', '']])
    .map(
      ([key, value]) => `<div class="kv-row" data-kv>
        <input type="text" data-k placeholder="${esc(keyPlaceholder)}" value="${esc(key)}">
        <input type="text" data-v placeholder="${esc(valuePlaceholder)}" value="${esc(
        typeof value === 'object' ? JSON.stringify(value) : value
      )}">
        <button class="btn xs danger" data-kv-remove>${icon('trash', 13)}</button>
      </div>`
    )
    .join('');
  return `<div data-kvwrap="${name}">${rows}
      <button class="btn sm" data-kv-add="${name}">${icon('plus', 14)} 添加一行</button>
      ${hint ? `<div class="help" style="margin-top:6px">${hint}</div>` : ''}
    </div>`;
}

function collectKv(root, name) {
  const wrap = $(`[data-kvwrap="${name}"]`, root);
  const result = {};
  if (!wrap) return result;
  $$('[data-kv]', wrap).forEach((row) => {
    const key = $('[data-k]', row).value.trim();
    const value = $('[data-v]', row).value;
    if (key) result[key] = value;
  });
  return result;
}

function bindKv(root) {
  root.addEventListener('click', (ev) => {
    const addBtn = ev.target.closest('[data-kv-add]');
    if (addBtn) {
      const wrap = $(`[data-kvwrap="${addBtn.dataset.kvAdd}"]`, root);
      const row = node(`<div class="kv-row" data-kv>
          <input type="text" data-k placeholder="参数名">
          <input type="text" data-v placeholder="值">
          <button class="btn xs danger" data-kv-remove>${icon('trash', 13)}</button>
        </div>`);
      wrap.insertBefore(row, addBtn);
      return;
    }
    const removeBtn = ev.target.closest('[data-kv-remove]');
    if (removeBtn) removeBtn.closest('[data-kv]').remove();
  });
}

/* ---------------- Python 处理：运行结果表格 ---------------- */
function renderProcResult(data) {
  const cols = data.columns || [];
  const rows = (data.rows || []).map((r) => cols.map((c) => r[c]));
  if (!cols.length) return '<div class="cell-sub">（没有可展示的结果列）</div>';
  return `<div class="table-wrap" style="max-height:300px;overflow:auto">
      <table class="tbl"><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join('')}</tr></thead>
      <tbody>${rows
        .map(
          (r) =>
            `<tr>${r
              .map((v) => `<td>${esc(v === null || v === undefined ? '' : String(v))}</td>`)
              .join('')}</tr>`
        )
        .join('')}</tbody></table></div>`;
}

/* ---------------- 预览结果弹窗 ---------------- */
function showPreviewResult(data, title = '接口预览结果') {
  const result = data.pipeline_result || {};
  const sample = data.response_sample || {};
  const rawText = sample.json ? jsonPretty(sample.json) : sample.text || '（没有捕获到响应内容）';
  const raw = rawText.length > 60000 ? rawText.slice(0, 60000) + '\n... （已截断）' : rawText;
  const columns = (data.sample_rows || {}).columns || [];
  const rows = (data.sample_rows || {}).rows || [];

  openModal({
    title,
    width: 'xwide',
    body: `
      <div class="row" style="margin-bottom:12px">
        ${statusBadge(data.status)}
        <span class="badge plain">请求 ${esc(result.请求次数 ?? 1)} 次</span>
        <span class="badge plain">抓取 ${esc(result.抓取条数 ?? 0)} 条</span>
        <span class="badge plain">本页提取 ${esc(rows.length)} 行</span>
        <span class="badge plain">耗时 ${esc(fmtDuration(data.duration_ms))}</span>
        <div class="spacer"></div>
        <button class="btn sm" id="pv-log">${icon('terminal', 14)} 完整日志</button>
        <button class="btn sm" id="pv-download">${icon('download', 14)} 原始响应</button>
      </div>
      ${
        data.status !== 'success'
          ? `<div class="hint-bar danger">${icon('warn')}<span>${esc(data.error || '执行失败，请查看日志')}</span></div>`
          : ''
      }
      <div class="tabs">
        <div class="tab active" data-pvtab="json">返回的 JSON（原样）</div>
        <div class="tab" data-pvtab="table">提取后的数据表</div>
        <div class="tab" data-pvtab="meta">字段与分页</div>
      </div>
      <div id="pv-body"></div>`,
    footer: `<button class="btn" data-close>关闭</button>`,
    onMount({ root, close }) {
      const body = $('#pv-body', root);
      const renderTab = (tab) => {
        $$('.tab', root).forEach((t) => t.classList.toggle('active', t.dataset.pvtab === tab));
        if (tab === 'json') {
          body.innerHTML = `
            <div class="help" style="margin-bottom:8px">接口原样返回的内容（首次请求）。确认字段结构后，在「提取」中填写数据路径。</div>
            <pre class="code" style="max-height:460px">${esc(raw)}</pre>
            <div class="row" style="margin-top:10px"><button class="btn sm" id="pv-copy-json">${icon('copy', 14)} 复制 JSON</button></div>`;
          $('#pv-copy-json', body).addEventListener('click', () => copyText(raw));
        } else if (tab === 'table') {
          body.innerHTML = `
            <div class="help" style="margin-bottom:8px">按提取规则与字段选择后的二维表（最多显示 ${rows.length} 行）。</div>
            ${tableHtml(columns, rows, 460)}`;
        } else {
          const sources = (data.source_columns || []).map((c) => `<span class="tag">${esc(c)}</span>`).join('');
          body.innerHTML = `
            <dl class="desc">
              <dt>源字段</dt><dd>${sources || '（未识别）'}</dd>
              <dt>提取路径</dt><dd class="mono">${esc(result.接口 || '-')}</dd>
              <dt>使用账号</dt><dd>${esc(result.账号 || '（未使用）')}</dd>
              <dt>分页统计</dt><dd>${esc(jsonPretty(result.每页统计 || []))}</dd>
              <dt>入库情况</dt><dd>成功 ${esc(result.入库成功 ?? 0)} 行 / 失败 ${esc(result.入库失败 ?? 0)} 行${
            result.目标表 ? ` → ${esc(result.目标表)}` : ''
          }</dd>
            </dl>
            ${
              (result.入库错误 || []).length
                ? `<div class="hint-bar danger" style="margin-top:12px">${icon('warn')}<span>${esc(
                    result.入库错误.join('\n')
                  )}</span></div>`
                : ''
            }
            <div class="row" style="margin-top:14px">
              <button class="btn sm" id="pv-copy-fields">${icon('copy', 14)} 复制源字段</button>
            </div>`;
          const copyBtn = $('#pv-copy-fields', body);
          if (copyBtn)
            copyBtn.addEventListener('click', () => copyText((data.source_columns || []).join(',')));
        }
      };
      $$('.tab', root).forEach((tab) =>
        tab.addEventListener('click', () => renderTab(tab.dataset.pvtab))
      );
      renderTab('json');
      $('#pv-log', root).addEventListener('click', () => {
        close();
        navigate('/runs/' + data.id);
      });
      const artifacts = (data.pipeline_result || {}).附件 || [];
      const downloadBtn = $('#pv-download', root);
      if (artifacts.length) {
        downloadBtn.addEventListener('click', () => {
          window.open(`/api/runs/${data.id}/artifacts/${encodeURIComponent(artifacts[0])}`, '_blank');
        });
      } else {
        downloadBtn.disabled = true;
      }
    },
  });
}

/* ---------------- 主页面 ---------------- */
export default {
  title: '接口取数',
  async render(container, args, ctx) {
    let meta = null;
    let state = {
      keyword: '',
      category: '',
      platform: '',
      table: '', // 入库表名筛选（后端按 config.db.table 模糊匹配）
    };
    let items = [];

    async function load() {
      if (!meta) meta = await api.get('/api/pipelines/meta');
      // 账号 → 平台 映射：用于按「接口账号所在平台」筛选与展示
      // 优先用后端给的 account_platforms（含仓库子账号 + Cookie 存储表引用），
      // 老接口没有时用账号列表 / Cookie 表账号兜底拼出来。
      const acctPlatform = { ...(meta.account_platforms || {}) };
      (meta.accounts || []).forEach((a) => {
        if (a.name && !acctPlatform[a.name]) acctPlatform[a.name] = a.platform || '';
      });
      (meta.cookie_accounts || []).forEach((c) => {
        if (c.ref && !acctPlatform[c.ref]) acctPlatform[c.ref] = c.platform_name || '';
      });
      const knownPlatforms = Array.from(
        new Set(
          (meta.accounts || [])
            .map((a) => a.platform || '')
            .concat((meta.cookie_accounts || []).map((c) => c.platform_name || ''))
            .filter(Boolean)
        )
      );
      const data = await api.get(
        '/api/pipelines?' +
          new URLSearchParams({
            keyword: state.keyword,
            category: state.category,
            table: state.table,
          }).toString()
      );
      items = data.items || [];
      const tableOptions = (data.tables || []).slice().sort();
      // 管道用到的平台 —— 一律取「Cookie 存储表里写的平台名称」，有多种兜底：
      //   1) summary.platforms（后端按账号列表算好，最准，多账号任一命中）；
      //   2) summary.accounts（原始账号引用）→ 映射；
      //   3) summary.account 是 Cookie 存储表账号时被格式化成「平台 / 店铺 / 子店铺」，首段就是平台。
      // 账号名没登记时按「平台名前缀」猜：如 示例平台-示例店铺-严选商家仓寄售 → 电商平台A
      const platformByPrefix = (text) => {
        let best = '';
        knownPlatforms.forEach((p) => {
          if (text.startsWith(p) && p.length > best.length) best = p;
        });
        return best;
      };
      const platformsOf = (it) => {
        const s = it.summary || {};
        const out = [];
        const push = (name) => {
          const text = String(name || '').trim();
          if (text && !out.includes(text)) out.push(text);
        };
        if (Array.isArray(s.platforms) && s.platforms.length) return s.platforms;
        (Array.isArray(s.accounts) ? s.accounts : []).forEach((a) => push(acctPlatform[a]));
        if (!out.length && s.account) {
          const text = String(s.account).trim();
          if (acctPlatform[text]) push(acctPlatform[text]);
          else {
            // Cookie 存储表账号在摘要里被格式化成了「平台 / 店铺 / 子店铺」，首段就是平台
            const head = text.split(' / ')[0].trim();
            if (knownPlatforms.includes(head)) push(head);
            else push(platformByPrefix(text));
          }
        }
        return out;
      };
      let visible = items;
      if (state.platform) {
        visible = items.filter((it) => platformsOf(it).includes(state.platform));
      }
      const editable = canEdit();

      // 平台筛选下拉项：优先列「当前管道实际用到的平台」（不在有任何任务的平台就不出现），
      // 没有任务时退回账号里的平台全集；当前已选但没命中的选项也保留，避免筛选条件被吞掉。
      const usedPlatforms = Array.from(new Set(items.flatMap((it) => platformsOf(it))));
      const platformList = (usedPlatforms.length ? usedPlatforms : knownPlatforms).slice().sort();
      if (state.platform && !platformList.includes(state.platform)) platformList.unshift(state.platform);
      const platformOptions = platformList
        .map((p) => `<option value="${esc(p)}" ${p === state.platform ? 'selected' : ''}>${esc(p)}</option>`)
        .join('');

      container.innerHTML = `
        <div class="hint-bar">${icon('info')}<span>
          取数管道 = <b>请求接口（可翻页）</b> → <b>看到返回的 JSON</b> → <b>按路径只取需要的字段</b> →
          （可选）<b>Python/pandas 处理</b> → <b>按字段映射写库</b>。
          默认「全部抓完合并后再处理与入库」，也可切换为「抓一页 → 处理 → 入库 → 下一页」。
        </span></div>

        <div class="toolbar">
          <input type="text" class="search" id="f-keyword" placeholder="搜索管道名称 / 编码 / 说明" value="${esc(state.keyword)}">
          <button class="btn" id="btn-search">${icon('search', 14)} 查询</button>
          <select class="search" id="f-platform" title="按管道所用账号的平台筛选（Cookie 存储表账号取表里写的平台名称）">
            <option value="">全部平台</option>${platformOptions}
          </select>
          <input type="text" class="search" id="f-table" list="table-list"
                 placeholder="按入库表名筛选，如 ods_orders" value="${esc(state.table)}"
                 title="按入库目标表名筛选（可只填一段，不区分大小写）">
          <datalist id="table-list">${tableOptions
            .map((t) => `<option value="${esc(t)}"></option>`)
            .join('')}</datalist>
          <button class="btn" id="btn-table">${icon('search', 14)} 按表查询</button>
          <div class="spacer"></div>
          <button class="btn primary" id="btn-new" ${editable ? '' : 'disabled'}>${icon('plus', 15)} 新建取数管道</button>
          <button class="btn" id="btn-tpl">${icon('script', 15)} 从模板创建</button>
          <button class="btn" id="btn-recycle">${icon('trash', 15)} 回收站</button>
          <button class="btn" id="btn-refresh">${icon('refresh', 15)}</button>
        </div>

        <div class="card">
          <div class="card-body tight">
            <div class="table-wrap">
              <table class="tbl" style="min-width:1250px">
                <thead><tr>
                  <th style="min-width:180px">管道</th>
                  <th style="min-width:230px">接口 / 分页</th>
                  <th style="min-width:150px">提取字段</th>
                  <th style="min-width:165px">入库</th>
                  <th style="width:140px">上次运行</th>
                  <th style="width:330px">操作</th>
                </tr></thead>
                <tbody>
                  ${
                    visible.length
                      ? visible
                          .map((item) => {
                            const s = item.summary || {};
                            const plats = platformsOf(item);
                            const accCount = (s.accounts || []).length;
                            return `<tr>
                      <td><div class="cell-main" style="white-space:normal">${esc(item.name)}</div>
                          <div class="cell-sub">${esc(item.category || '')} · ${esc(item.code)}</div>
                          <div class="cell-sub" style="white-space:normal">${esc(item.description || '')}</div></td>
                      <td>
                          <div class="nowrap" style="max-width:320px;overflow:hidden;text-overflow:ellipsis" title="${esc(s.url)}">
                            <span class="badge plain primary">${esc(s.method)}</span>
                            <span class="mono">${esc(s.url || '-')}</span>
                          </div>
                          <div class="cell-sub">${s.account ? '账号：' + esc(s.account) : '未使用账号 Cookie'}${
                            accCount > 1 ? `（共 ${accCount} 个）` : ''
                          }${
                            plats.length ? ` · <span class="tag">${esc(plats.join(' / '))}</span>` : ''
                          }</div>
                          <div class="cell-sub">${esc(s.paging)} · 最多 ${esc(s.max_pages)} 次请求</div></td>
                      <td>${s.field_count ? `${s.field_count} 个字段` : '全部字段'}
                          <div class="cell-sub mono" title="${esc(s.extract_path || '')}">${esc(s.extract_path || '响应本身')}</div>
                          <div class="cell-sub">${
                            s.process
                              ? `<span class="badge primary">Python ${s.process_timing === 'page' ? '每页' : '全部'}</span>`
                              : '未启用处理'
                          }</div></td>
                      <td>${
                        s.db_enabled
                        ? `<div class="cell-main">${esc(s.table || '自定义 SQL')}</div>
                           <div class="cell-sub">${s.db_mode === 'page' ? '逐页入库' : '全部抓完入库'} · ${
                            s.mapping_count || 0
                          } 列映射${s.dry_run ? ' · 试运行' : ''}</div>${
                            s.online_enabled
                              ? `<div class="cell-sub">＋ 在线表（${s.online_mode === 'append' ? '追加' : '覆盖'}）→ ${esc(s.online_target || '')}</div>`
                              : ''
                          }`
                        : `<span class="cell-sub">仅输出二维表</span>${
                            s.online_enabled
                              ? `<div class="cell-sub">＋ 在线表（${s.online_mode === 'append' ? '追加' : '覆盖'}）→ ${esc(s.online_target || '')}</div>`
                              : ''
                          }`
                      }</td>
                      <td>${
                        item.last_run
                          ? `${statusBadge(item.last_run.status)}<div class="cell-sub">${esc(
                              item.last_run.started_at || item.last_run.queued_at || ''
                            )}</div><div class="cell-sub">${esc(item.last_rows || 0)} 条</div>`
                          : '<span class="cell-sub">未运行</span>'
                      }</td>
                      <td>
                        <div class="op-actions">
                          <button class="btn xs primary" data-run="${item.id}" ${editable ? '' : 'disabled'}>${icon(
                              'play',
                              13
                            )} 运行</button>
                          <button class="btn xs" data-edit="${item.id}" ${editable ? '' : 'disabled'}>${icon('edit', 13)} 配置</button>
                          <div class="op-menu">
                            <button class="btn xs ghost" data-op-more title="更多操作">···</button>
                            <div class="op-menu-list">
                              <button data-dry="${item.id}" ${editable ? '' : 'disabled'}>试运行</button>
                              ${
                                s.db_enabled
                                  ? `<button data-dict="${item.id}">字典表</button>
                              <button data-exportdata="${item.id}">导出数据</button>`
                                  : ''
                              }
                              <button data-notes="${item.id}">截图备注</button>
                              <button data-runs="${item.id}">运行记录</button>
                              <button class="danger" data-del="${item.id}" ${editable ? '' : 'disabled'}>${icon('trash', 12)} 删除</button>
                            </div>
                          </div>
                        </div>
                      </td>
                    </tr>`;
                          })
                          .join('')
                      : `<tr><td colspan="6"><div class="empty">
                           ${
                             state.table
                               ? `没有写入「${esc(state.table)}」这张表的取数管道，换个表名或清空筛选试试。`
                               : state.platform
                               ? `没有「${esc(state.platform)}」平台的取数管道，换一个平台或清空筛选试试。`
                               : '还没有取数管道。点击「新建取数管道」，按向导配置：接口 → 提取字段 → 处理 → 入库。'
                           }
                         </div></td></tr>`
                  }
                </tbody>
              </table>
            </div>
          </div>
        </div>`;

      ctx.setSubtitle(
        `共 ${visible.length} 个管道` +
          (state.platform ? ` · 平台：${state.platform}` : '') +
          (state.table ? ` · 入库表含「${state.table}」` : '') +
          ' · 支持分页抓取、字段筛选、Python 处理与映射入库'
      );

      $('#btn-search', container).addEventListener('click', () => {
        state.keyword = $('#f-keyword', container).value.trim();
        load();
      });
      $('#f-platform', container).addEventListener('change', (ev) => {
        state.platform = ev.target.value;
        load();
      });
      // 按入库表名筛选（后端按 config.db.table 模糊匹配，支持只填一段）
      const applyTable = () => {
        state.table = $('#f-table', container).value.trim();
        load();
      };
      $('#btn-table', container).addEventListener('click', applyTable);
      $('#f-table', container).addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') applyTable();
      });
      $('#f-table', container).addEventListener('change', applyTable);
      $('#f-keyword', container).addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') $('#btn-search', container).click();
      });
      $('#btn-refresh', container).addEventListener('click', load);
      $('#btn-new', container).addEventListener('click', () => openEditor(null, null));
      $('#btn-tpl', container).addEventListener('click', openTemplates);
      $('#btn-recycle', container).addEventListener('click', () => openRecycleBin());

      container.querySelectorAll('[data-edit]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const pipeline = await api.get('/api/pipelines/' + btn.dataset.edit);
          openEditor(pipeline, null);
        })
      );
      const startRun = async (pipelineId, payload) => {
        try {
          const run = await api.post(`/api/pipelines/${pipelineId}/run`, payload);
          const n = run.sub_runs;
          toast(
            n ? `已提交取数任务：按 ${n} 个仓库账号并行运行（#${run.id}）` : `已提交取数任务 #${run.id}`,
            'success',
            7000
          );
          navigate('/runs/' + run.id);
        } catch (err) {
          toast(err.message, 'error');
        }
      };
      // 运行前确认：按天抓取的管道可指定「本次」日期区间；按月抓取的管道可指定「年+月」；
      // 带仓库子账号的可勾选账号。这些都只对本次运行生效，不改管道配置。
      const openRunOptions = (pipelineId, info, summary) => {
        const subs = (info && info.subs) || [];
        const isMonth = !!summary.monthly;
        const isDate = !isMonth && (summary.paging_mode || '') === 'date';
        openModal({
          title: `运行取数管道${
            isMonth ? '：选择抓取月份' : isDate ? '：可选择日期区间' : '：选择要运行的账号'
          }`,
          width: 'wide',
          body: `
            ${
              isMonth
                ? `<div class="card" style="margin-bottom:12px">
                    <div class="card-head"><h3>本次运行的月份</h3>
                      <div class="actions"><span class="cell-sub">留空 = 按管道默认（上月）</span></div></div>
                    <div class="card-body">
                      <div class="row" style="gap:10px;align-items:center;flex-wrap:wrap">
                        <input type="month" id="run-month" value="" style="max-width:180px">
                        <button class="btn xs" data-month="0">本月</button>
                        <button class="btn xs" data-month="-1">上月</button>
                        <button class="btn xs" data-month="-2">上上月</button>
                        <span class="cell-sub" id="run-month-hint"></span>
                      </div>
                      <div class="help">按月抓取的任务整月只运行一次，业务月份按所选月份计算（如 2026-09）。
                        例如要补 9 月和 10 月，分别选对应月份各运行一次；<b>只对本次运行生效，不改管道配置</b>。</div>
                    </div>
                  </div>`
                : ''
            }
            ${
              isDate
                ? `<div class="card" style="margin-bottom:12px">
                    <div class="card-head"><h3>本次运行的日期区间</h3>
                      <div class="actions"><span class="cell-sub">留空 = 只跑前一天</span></div></div>
                    <div class="card-body">
                      <div class="row" style="gap:10px;align-items:center;flex-wrap:wrap">
                        <input type="date" id="run-date-start" value="${esc(summary.date_start || '')}">
                        <span class="cell-sub">~</span>
                        <input type="date" id="run-date-end" value="${esc(summary.date_end || '')}">
                        <span class="cell-sub" id="run-date-hint"></span>
                      </div>
                      <div class="help">按天逐日抓取（每天一次请求，条数多会继续翻页），业务日期按当天写入数据库。
                        回补历史就填区间，例如 10-01 ~ 10-19；<b>只对本次运行生效，不改管道配置</b>。</div>
                    </div>
                  </div>`
                : ''
            }
            ${
              subs.length
                ? `<div class="hint-bar">${icon('info')}<span>
                     账号「${esc(info.account)}」下有 ${subs.length} 个仓库子账号，每个仓库各抓一遍、并行执行；勾选本次需要运行的账号。
                   </span></div>
                   <div class="row" style="margin:8px 0">
                     <label class="checkline"><input type="checkbox" id="sub-all" checked> 全选（${subs.length} 个）</label>
                   </div>
                   <div id="sub-list">
                     ${subs
                       .map(
                         (s) => `<label class="checkline" style="display:flex;gap:10px;align-items:center;margin:6px 0">
                        <input type="checkbox" data-sub="${s.id}" checked>
                        <span>${esc(s.warehouse)}</span>
                        <span class="cell-sub">${s.cookie_count || 0} 个 Cookie · ${
                           s.login_status === 'valid' ? '登录有效' : esc(s.login_status || '未知')
                         }</span>
                      </label>`
                       )
                       .join('')}
                   </div>`
                : ''
            }`,
          footer: `<button class="btn" data-close>取消</button><button class="btn primary" id="run-ok">开始运行</button>`,
          onMount({ root, close }) {
            const boxes = () => $$('[data-sub]', root);
            const allBox = $('#sub-all', root);
            if (allBox)
              allBox.addEventListener('change', (ev) => boxes().forEach((b) => (b.checked = ev.target.checked)));

            const monthEl = $('#run-month', root);
            const monthHint = $('#run-month-hint', root);
            const syncMonthHint = () => {
              if (!monthHint || !monthEl) return;
              monthHint.textContent = monthEl.value ? `将运行 ${monthEl.value} 整月` : '将按管道默认（上月）运行';
            };
            if (monthEl) {
              monthEl.addEventListener('change', syncMonthHint);
              $$('[data-month]', root).forEach((btn) =>
                btn.addEventListener('click', () => {
                  const d = new Date();
                  d.setDate(1);
                  d.setMonth(d.getMonth() + Number(btn.dataset.month));
                  const y = d.getFullYear();
                  const m = String(d.getMonth() + 1).padStart(2, '0');
                  monthEl.value = `${y}-${m}`;
                  syncMonthHint();
                })
              );
              syncMonthHint();
            }

            const startEl = $('#run-date-start', root);
            const endEl = $('#run-date-end', root);
            const hint = $('#run-date-hint', root);
            const syncHint = () => {
              if (!hint || !startEl || !endEl) return;
              const a = startEl.value;
              const b = endEl.value;
              if (!a && !b) {
                hint.textContent = '将只跑前一天';
                return;
              }
              if (!a || !b) {
                hint.textContent = '开始/结束都要填';
                return;
              }
              const days = Math.round((new Date(b) - new Date(a)) / 86400000) + 1;
              hint.textContent = days > 0 ? `共 ${days} 天，逐日抓取` : '结束日期早于开始日期';
            };
            [startEl, endEl].forEach((el) => el && el.addEventListener('change', syncHint));
            syncHint();

            $('#run-ok', root).addEventListener('click', () => {
              const payload = {};
              if (subs.length) {
                const ids = boxes().filter((b) => b.checked).map((b) => Number(b.dataset.sub));
                if (!ids.length) {
                  toast('请至少选择一个账号', 'warn');
                  return;
                }
                payload.sub_ids = ids;
              }
              if (isDate && (startEl.value || endEl.value)) {
                if (!startEl.value || !endEl.value) {
                  toast('请同时填写开始和结束日期', 'warn');
                  return;
                }
                if (startEl.value > endEl.value) {
                  toast('结束日期不能早于开始日期', 'warn');
                  return;
                }
                payload.config = { paging: { date_start: startEl.value, date_end: endEl.value } };
              }
              if (isMonth && monthEl && monthEl.value) {
                payload.config = { ...(payload.config || {}), _backfill_month: monthEl.value };
              }
              close();
              startRun(pipelineId, payload);
            });
          },
        });
      };
      // 操作列「更多」菜单：同一时刻只开一个，点空白处 / Esc 关闭
      const closeOpMenus = () =>
        container.querySelectorAll('.op-menu.open').forEach((el) => el.classList.remove('open'));
      container.querySelectorAll('[data-op-more]').forEach((btn) =>
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const menu = btn.closest('.op-menu');
          const willOpen = !menu.classList.contains('open');
          closeOpMenus();
          if (willOpen) menu.classList.add('open');
        })
      );
      container.addEventListener('click', (ev) => {
        if (ev.target.closest('.op-menu-list button') || !ev.target.closest('.op-menu')) closeOpMenus();
      });
      container.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape') closeOpMenus();
      });

      container.querySelectorAll('[data-run]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const pipelineId = btn.dataset.run;
          const item = items.find((i) => String(i.id) === pipelineId);
          const summary = (item && item.summary) || {};
          let info = null;
          try {
            info = await api.get(`/api/pipelines/${pipelineId}/accounts`);
          } catch (err) {
            info = null;
          }
          const needsDialog =
            (info && info.has_subs) ||
            (summary.paging_mode || '') === 'date' ||
            !!summary.monthly;
          if (needsDialog) {
            openRunOptions(pipelineId, info, summary);
            return;
          }
          await startRun(pipelineId, {});
        })
      );
      container.querySelectorAll('[data-dry]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          try {
            const run = await api.post(`/api/pipelines/${btn.dataset.dry}/run`, { dry_run: true });
            toast(`已提交试运行任务 #${run.id}（不写库）`, 'success');
            navigate('/runs/' + run.id);
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
      container.querySelectorAll('[data-dict]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          try {
            await download(`/api/export/dict?pipeline_id=${btn.dataset.dict}`, '字典表.xlsx');
            toast('字典表已下载', 'success');
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
      container.querySelectorAll('[data-exportdata]').forEach((btn) =>
        btn.addEventListener('click', () => {
          const item = items.find((i) => String(i.id) === btn.dataset.exportdata);
          openModal({
            title: `导出执行结果：${item ? esc(item.name) : ''}`,
            body: `<div class="card"><div class="card-body">
              <div class="row" style="gap:10px;align-items:center;flex-wrap:wrap">
                <input type="date" id="ex-start" value=""> <span class="cell-sub">~</span>
                <input type="date" id="ex-end" value="">
              </div>
              <div class="help">按业务日期从数据库查询数据，列标签取字典表中的中文字段名。留空则导出全部数据。</div>
            </div></div>`,
            footer: `<button class="btn" data-close>取消</button><button class="btn primary" id="ex-go">导出 Excel</button>`,
            onMount({ root, close }) {
              $('#ex-go', root).addEventListener('click', async () => {
                const s = $('#ex-start', root).value;
                const e = $('#ex-end', root).value;
                if (s && e && s > e) { toast('结束日期不能早于开始日期', 'warn'); return; }
                const q = new URLSearchParams({ pipeline_id: btn.dataset.exportdata });
                if (s) q.set('start', s);
                if (e) q.set('end', e);
                try {
                  await download(`/api/export/result?${q}`, '取数结果.xlsx');
                  toast('结果已导出', 'success');
                  close();
                } catch (err) {
                  toast(err.message, 'error');
                }
              });
            },
          });
        })
      );
      container.querySelectorAll('[data-notes]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const item = items.find((i) => String(i.id) === btn.dataset.notes);
          openModal({
            title: `截图与备注：${item ? esc(item.name) : ''}`,
            width: 'wide',
            body: `<div class="row" style="gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px">
                     <input type="file" id="qn-file" accept="image/*" multiple>
                     <input type="text" id="qn-text" placeholder="备注（如：页面路径、筛选条件、核对要点）" style="flex:1;min-width:240px">
                     <button class="btn sm primary" id="qn-add">添加</button>
                   </div>
                   <div id="qn-list" class="card"><div class="card-body">加载中…</div></div>`,
            footer: `<button class="btn" data-close>关闭</button>`,
            onMount({ root, close }) {
              const pid = btn.dataset.notes;
              const load = () => api.get(`/api/pipelines/${pid}/notes`)
                .then((d) => renderList((d && d.items) || []))
                .catch((e) => { $('#qn-list', root).innerHTML = `<div class="card-body">加载失败：${esc(e.message)}</div>`; });
              const renderList = (list) => {
                const el = $('#qn-list', root);
                if (!list.length) {
                  el.innerHTML = '<div class="card-body"><div class="cell-sub">暂无截图与备注。上传页面截图、记录接口来源，便于日后核对数据。</div></div>';
                  return;
                }
                el.innerHTML = list.map((n) => `<div class="card-body" style="border-bottom:1px solid #eee;display:flex;gap:12px;align-items:flex-start">
                  ${n.kind === 'image'
                    ? `<img data-note-img="${n.id}" src="" alt="加载中…" title="点击放大"
                            style="max-width:200px;max-height:140px;border:1px solid #ddd;border-radius:4px;cursor:zoom-in;flex-shrink:0">`
                    : '<span class="badge plain">备注</span>'}
                  <div style="flex:1"><div>${esc(n.content)}</div><div class="cell-sub">${esc(n.created_at || '')}</div></div>
                  <button class="btn xs danger" data-qdel="${n.id}">删除</button>
                </div>`).join('');
                // 异步加载截图（带 token），点击放大
                el.querySelectorAll('[data-note-img]').forEach((img) => {
                  const nid = img.dataset.noteImg;
                  loadNoteImg(pid, nid)
                    .then((url) => {
                      img.src = url;
                      img.addEventListener('click', () => previewNoteImg(url, list.find((x) => String(x.id) === nid)?.content));
                    })
                    .catch(() => { img.alt = '截图加载失败'; });
                });
                el.querySelectorAll('[data-qdel]').forEach((b) =>
                  b.addEventListener('click', async () => {
                    if (!confirm('删除这条截图/备注？')) return;
                    try { await api.del(`/api/pipelines/${pid}/notes/${b.dataset.qdel}`); toast('已删除', 'success'); load(); }
                    catch (e) { toast(e.message, 'error'); }
                  })
                );
              };
              load();
              $('#qn-add', root).addEventListener('click', async () => {
                const text = ($('#qn-text', root).value || '').trim();
                const files = Array.from($('#qn-file', root).files || []);
                if (!text && !files.length) { toast('请填写备注或选择截图', 'warn'); return; }
                try {
                  for (const file of (files.length ? files : [null])) {
                    const fd = new FormData();
                    fd.append('content', text);
                    if (file) fd.append('file', file);
                    await api.upload(`/api/pipelines/${pid}/notes`, fd);
                  }
                  $('#qn-text', root).value = '';
                  $('#qn-file', root).value = '';
                  toast('已添加', 'success');
                  load();
                } catch (e) { toast(e.message, 'error'); }
              });
            },
          });
        })
      );
      container.querySelectorAll('[data-runs]').forEach((btn) =>
        btn.addEventListener('click', () => navigate('/runs?pipeline=' + btn.dataset.runs))
      );
      container.querySelectorAll('[data-del]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const item = items.find((i) => String(i.id) === btn.dataset.del);
          const ok = await confirmBox(
            `把取数管道「${esc(item.name)}」移入回收站？` +
              '<div class="help" style="margin-top:6px">回收站保留 7 天，期间可以恢复；到期后自动彻底删除。</div>',
            { danger: true, okText: '移入回收站' }
          );
          if (!ok) return;
          try {
            const res = await api.del('/api/pipelines/' + item.id);
            toast((res && res.message) || '已移入回收站', 'success', 5000);
            load();
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
    }

    /* ---------------- 回收站：删除的管道先放这里，7 天后自动彻底删除 ---------------- */
    function openRecycleBin() {
      const editable = canEdit();  // 这个函数不在 load() 里，权限要自己取
      const rowsHtml = (list) =>
        list
          .map(
            (it) => `<tr>
              <td><div class="cell-main">${esc(it.name)}</div>
                  <div class="cell-sub">${esc(it.category || '')}</div></td>
              <td><code>${esc(it.code)}</code></td>
              <td>${esc(it.table || '-')}</td>
              <td>${fmtTime(it.deleted_at)}
                  <div class="cell-sub">${esc(it.deleted_by || '')}</div></td>
              <td>${it.days_left > 0 ? `${it.days_left} 天` : '<span class="cell-sub">即将清除</span>'}</td>
              <td>
                <button class="btn xs primary" data-restore="${it.id}" ${editable ? '' : 'disabled'}>恢复</button>
                <button class="btn xs danger" data-purge="${it.id}" ${editable ? '' : 'disabled'}>彻底删除</button>
              </td>
            </tr>`
          )
          .join('');

      openModal({
        title: '取数管道回收站',
        width: 'wide',
        body: '<div class="empty">加载中…</div>',
        footer: `<button class="btn" data-close>关闭</button>
                 <button class="btn danger" id="btn-empty-recycle" ${editable ? '' : 'disabled'}>清空回收站</button>`,
        onMount({ root, body }) {
          const bind = (list) => {
            $$('[data-restore]', body).forEach((btn) =>
              btn.addEventListener('click', async () => {
                try {
                  await api.post(`/api/pipelines/${btn.dataset.restore}/restore`);
                  toast('已恢复到取数管道列表', 'success');
                  refresh();
                  load();
                } catch (err) {
                  toast(err.message, 'error');
                }
              })
            );
            $$('[data-purge]', body).forEach((btn) =>
              btn.addEventListener('click', async () => {
                const ok = await confirmBox('彻底删除后不可恢复，确定删除？', { danger: true, okText: '彻底删除' });
                if (!ok) return;
                try {
                  await api.del(`/api/pipelines/${btn.dataset.purge}/purge`);
                  toast('已彻底删除', 'success');
                  refresh();
                } catch (err) {
                  toast(err.message, 'error');
                }
              })
            );
            return list;
          };

          const refresh = async () => {
            try {
              const data = await api.get('/api/pipelines/recycle-bin');
              const list = (data && data.items) || [];
              const keep = (data && data.keep_days) || 7;
              body.innerHTML = list.length
                ? `<div class="hint-bar">${icon('info')}<span>
                     删除的取数管道先放这里，保留 <b>${keep}</b> 天：期间随时可恢复；到期后自动彻底删除。
                   </span></div>
                   <div class="table-wrap"><table class="tbl">
                     <thead><tr><th>名称</th><th>编码</th><th>入库表</th><th>删除时间</th><th>剩余</th><th>操作</th></tr></thead>
                     <tbody>${rowsHtml(list)}</tbody>
                   </table></div>`
                : '<div class="empty">回收站是空的</div>';
              bind(list);
            } catch (err) {
              body.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
            }
          };

          $('#btn-empty-recycle', root).addEventListener('click', async () => {
            const ok = await confirmBox('清空回收站会彻底删除里面全部管道，不可恢复，确定？', {
              danger: true,
              okText: '清空',
            });
            if (!ok) return;
            try {
              const res = await api.post('/api/pipelines/recycle-bin/empty');
              toast(`已清空回收站（${(res && res.deleted) || 0} 个）`, 'success');
              refresh();
              load();
            } catch (err) {
              toast(err.message, 'error');
            }
          });
          refresh();
        },
      });
    }

    function openTemplates() {
      openModal({
        title: '从模板创建取数管道',
        width: 'wide',
        body: `<div class="hint-bar">${icon('info')}<span>模板只是起点：选择后在向导里替换接口地址、数据路径与字段映射即可。</span></div>
          <div class="grid cols-2">
            ${meta.templates
              .map(
                (t) => `<div class="card" style="cursor:pointer" data-tpl="${esc(t.code)}">
                <div class="card-body">
                  <div class="row"><b>${esc(t.name)}</b></div>
                  <div class="cell-sub" style="margin-top:8px;line-height:1.7">${esc(t.description)}</div>
                </div></div>`
              )
              .join('')}
          </div>`,
        footer: `<button class="btn" data-close>关闭</button>`,
        onMount({ root, close }) {
          root.querySelectorAll('[data-tpl]').forEach((card) =>
            card.addEventListener('click', () => {
              const tpl = meta.templates.find((t) => t.code === card.dataset.tpl);
              close();
              openEditor(null, tpl);
            })
          );
        },
      });
    }

    /* ==================== 向导编辑器 ==================== */
    function openEditor(pipeline, template) {
      const baseConfig = pipeline
        ? JSON.parse(JSON.stringify(pipeline.config || {}))
        : JSON.parse(JSON.stringify((template && template.config) || meta.default_config));
      const draft = {
        name: pipeline ? pipeline.name : (template ? template.name : ''),
        category: pipeline ? pipeline.category : '默认分组',
        description: pipeline ? pipeline.description : (template ? template.description : ''),
        enabled: pipeline ? pipeline.enabled : true,
        config: baseConfig,
      };
      let step = 1;
      let previewData = null;
      let tableColumns = [];
      let tableColsTried = '';   // 已尝试读取过的「数据源|表」，避免反复请求
      // 已识别/已配置的源字段列表：编辑已保存管道时从 config 还原，避免「重新抓一页才能看到勾选列表」
      const seedColumns = () => {
        const ex = draft.config.extract || {};
        const set = new Set();
        (ex._source_columns || []).forEach((c) => set.add(c));
        (ex.keys || []).forEach((k) => k.source && set.add(k.source));
        return Array.from(set);
      };
      let sourceColumns = seedColumns();
      // 接口里「一行数据」的 JSON 键：字段映射的源字段直接从这里选，不用先去「提取字段」加一遍
      let jsonKeys = (baseConfig.extract && baseConfig.extract._json_keys) || [];
      // 自定义列可绑定的数据项：按当前账号动态拉取（账号数据 + 运行时参数）
      let acctFields = { key: null, fields: [], vars: [], loading: false };

      const modal = openModal({
        title: pipeline ? `配置取数管道：${pipeline.name}` : '新建取数管道',
        width: 'xwide',
        body: `
          <div class="tabs" id="wz-tabs">
            <div class="tab active" data-step="1">① 请求接口</div>
            <div class="tab" data-step="2">② 提取字段与分页</div>
            <div class="tab" data-step="3">③ Python 处理（可选）</div>
            <div class="tab" data-step="4">④ 入库配置</div>
            <div class="tab" data-step="5">⑤ 截图与备注</div>
          </div>
          <div id="wz-body"></div>`,
        footer: `
          <span class="cell-sub" id="wz-state" style="margin-right:auto"></span>
          <button class="btn" data-close>关闭</button>
          <button class="btn" id="wz-preview">${icon('search', 14)} 抓一页看看 JSON</button>
          <button class="btn primary" id="wz-save">${icon('check', 14)} 保存</button>`,
        onMount({ root, close }) {
          const body = $('#wz-body', root);
          bindKv(body);

          // 抓一页得到的原始数据：优先 raw_rows，兜底从 pipeline_result['原始行'] 取
          // （兼容后端尚未重启、/preview 还没返回 raw_rows 的情况）
          const previewRawRows = () => {
            if (!previewData) return [];
            if (Array.isArray(previewData.raw_rows) && previewData.raw_rows.length) return previewData.raw_rows;
            const pr = previewData.pipeline_result || {};
            if (Array.isArray(pr['原始行']) && pr['原始行'].length) return pr['原始行'];
            return [];
          };

          // 固定列顺序：字段映射列 + 自定义列 + 行里已有字段（与运行器 ordered_columns 一致）
          const procColumns = () => {
            const order = [];
            const dbc = draft.config.db || {};
            (dbc.mapping || []).forEach((m) => {
              const c = (m.column || '').trim();
              if (c && !order.includes(c)) order.push(c);
            });
            (dbc.columns || []).forEach((c) => {
              const n = (c.name || '').trim();
              if (n && !order.includes(n)) order.push(n);
            });
            previewRawRows().forEach((r) => {
              if (r && typeof r === 'object')
                Object.keys(r).forEach((k) => {
                  if (!order.includes(k)) order.push(k);
                });
            });
            return order;
          };

          /* ---------- 账号多选 ---------- */
          const accountLabelOf = (value) => {
            const c = (meta.cookie_accounts || []).find((x) => x.ref === value);
            if (c) return c.label;
            const s = (meta.sub_accounts || []).find((x) => x.name === value);
            if (s) return `${s.name}（仓库：${s.warehouse || s.shop_name || '-'}）`;
            const a = (meta.accounts || []).find((x) => x.name === value);
            if (a) return `${a.name}${a.shop_name ? '（' + a.shop_name + '）' : ''}`;
            return value;
          };
          const currentChosen = () => {
            const req = draft.config.request || {};
            const list = (req.accounts || []).filter(Boolean);
            return list.length ? list.slice() : req.account ? [req.account] : [];
          };
          const setChosen = (list) => {
            draft.config.request = draft.config.request || {};
            draft.config.request.accounts = list;
            draft.config.request.account = list[0] || '';
          };

          /* ---------- 自定义列可绑定的数据项（按账号动态） ---------- */
          // 内置兜底：account-fields 接口不可用时（后端没重启/读取失败）也要能选，
          // 这些占位符运行器本来就支持，选完直接能用。
          const DEFAULT_ACCOUNT_FIELDS = [
            ['platform_name', '平台名称'],
            ['shop_name', '店铺名称（子店铺/仓库）'],
            ['sub_shop_name', '子店铺名称（仓库）'],
            ['ptzh_shop_name', '父店铺名称'],
            ['warehouse', '仓库名称'],
            ['sub_account_name', '子账号名称'],
            ['sub_account_code', '子账号编码'],
            ['account_name', '账号名称'],
          ];
          const DEFAULT_VARS = [
            ['today', '业务日期（运行当天）'],
            ['yesterday', '业务日期（前一天）'],
            ['date', '取数日期（按天抓取＝当天）'],
            ['statistical_date', '取数日期（同上，兼容旧配置）'],
            ['date_compact', '取数日期（20261001）'],
            ['date_slash', '取数日期（2026/10/01）'],
            ['start_date', '取数区间开始日期'],
            ['end_date', '取数区间结束日期'],
            ['now', '当前时间（yyyy-MM-dd HH:mm:ss）'],
            ['timestamp', '时间戳（秒）'],
            ['platform_name', '平台名称'],
            ['account_name', '账号名称'],
            ['pipeline_name', '管道名称'],
          ];
          const buildDefs = (defs, prefix) =>
            defs.map(([key, label]) => ({
              key,
              label,
              value: '',
              source: prefix + key,
              template: '{{' + key + '}}',
            }));
          // 接口返回的项在前（带该账号的实际值），缺的内置项补在最后，保证任何一项都能选到
          const mergeDefs = (items, defs, prefix) => {
            const list = (items || []).slice();
            const keys = new Set(list.map((i) => i.key));
            buildDefs(defs, prefix).forEach((item) => {
              if (!keys.has(item.key)) list.push(item);
            });
            return list;
          };

          const loadAccountFields = async (force) => {
            const acct = currentChosen()[0] || '';
            if (!force && acctFields.key === acct) return;
            if (acctFields.loading) return;
            acctFields.loading = true;
            try {
              const data = await api.get(
                '/api/pipelines/account-fields?account=' + encodeURIComponent(acct)
              );
              acctFields = {
                key: acct,
                fields: mergeDefs(data.fields, DEFAULT_ACCOUNT_FIELDS, 'account:'),
                vars: mergeDefs(data.vars, DEFAULT_VARS, 'var:'),
                fallback: false,
                loading: false,
              };
            } catch (err) {
              // 接口不通：用内置清单，照样能选、照样能跑
              acctFields = {
                key: acct,
                fields: buildDefs(DEFAULT_ACCOUNT_FIELDS, 'account:'),
                vars: buildDefs(DEFAULT_VARS, 'var:'),
                fallback: true,
                loading: false,
              };
            }
            render();
          };

          // 取值来源只有三类：固定文本 / 运行账号信息（来自 Cookie 存储表）/ 运行时接口参数（日期等）
          const columnSources = () => [
            { label: '固定文本', items: [{ value: 'text', label: '固定文本（手动输入内容）', template: '' }] },
            {
              label: '运行账号信息（来自 Cookie 存储表）',
              items: (acctFields.fields || []).map((f) => ({
                value: f.source,
                label: `${f.label}${f.value ? '：' + f.value : '（空）'}`,
                template: f.template,
              })),
            },
            {
              label: '运行时接口参数（日期等筛选条件）',
              items: (acctFields.vars || []).map((v) => ({
                value: v.source,
                label: `${v.label}${v.value ? '：' + v.value : ''}`,
                template: v.template,
              })),
            },
          ];

          const templateOfSource = (source) => {
            const all = columnSources().reduce((acc, g) => acc.concat(g.items), []);
            const hit = all.find((i) => i.value === source);
            return hit ? hit.template || '' : '';
          };

          // 旧配置（只有 name/value）反推来源：{{x}} 且是账号字段 → 账号数据，否则运行时参数
          const colSourceOf = (col) => {
            if (col && col.source) return col.source;
            const matched = String((col && col.value) || '')
              .trim()
              .match(/^\{\{\s*([\w.]+)\s*\}\}$/);
            if (!matched) return 'text';
            const key = matched[1];
            if ((acctFields.fields || []).some((f) => f.key === key)) return 'account:' + key;
            return 'var:' + key;
          };
          const renderChosenAccounts = () => {
            const box = $('#acct-chosen', body);
            if (!box) return;
            const list = currentChosen();
            box.innerHTML = list.length
              ? list
                  .map(
                    (v) =>
                      `<span class="tag" style="display:inline-flex;gap:6px;align-items:center;padding:2px 8px">${esc(
                        accountLabelOf(v)
                      )}<a href="javascript:void(0)" data-acct-remove="${esc(
                        v
                      )}" style="text-decoration:none;font-weight:700">×</a></span>`
                  )
                  .join('')
              : '<span class="cell-sub">未选择（运行时使用「不使用账号」）</span>';
            const count = $('#acct-count', body);
            if (count) count.textContent = list.length ? `已选 ${list.length} 个账号` : '';
          };
          const accountOptions = () => {
            const opts = [];
            (meta.cookie_accounts || []).forEach((c) =>
              opts.push({
                value: c.ref,
                group: 'Cookie 存储表（平台 / 店铺 / 子店铺）',
                label: `${c.label} · ${c.cookie_count} Cookie`,
              })
            );
            (meta.accounts || []).forEach((a) =>
              opts.push({
                value: a.name,
                group: '平台账号',
                label: `${a.name}${a.shop_name ? '（' + a.shop_name + '）' : ''} · ${
                  a.login_status === 'valid' ? '登录有效' : '登录态异常'
                } · ${a.cookie_count} Cookie`,
              })
            );
            // 仓库子账号（父账号下的仓库）：历史管道用的就是这些账号，和父账号放同一组，方便对照
            (meta.sub_accounts || []).forEach((a) =>
              opts.push({
                value: a.name,
                group: '平台账号',
                label: `${a.name}${a.warehouse ? '（仓库：' + a.warehouse + '）' : ''} · ${
                  a.login_status === 'valid' ? '登录有效' : '登录态异常'
                } · ${a.cookie_count} Cookie`,
              })
            );
            return opts;
          };
          // 粘贴 cURL / 原始 HTTP 报文 → 自动填 方法 / 地址 / 请求体（请求头可选）
          const openPasteImport = () => {
            openModal({
              title: '智能识别请求（粘贴 cURL / 原始报文）',
              width: 'wide',
              body: `
                <div class="hint-bar">${icon('info')}<span>
                  在浏览器开发者工具（Network → 右键 Copy → Copy as cURL）、Postman、Fiddler 里复制请求后粘贴到这里，
                  会自动识别 <b>请求方法 + 接口地址 + 请求体</b>。Cookie 由所选账号自动注入，请求头默认不带。
                </span></div>
                <div class="field" style="margin-top:12px">
                  <label>粘贴内容</label>
                  <textarea id="paste-text" rows="10" style="font-family:var(--mono,monospace);font-size:12px"
                    placeholder="curl --location --request POST 'https://api.example.com/query' \\&#10;  --header 'Content-Type: application/json' \\&#10;  --data-raw '{&quot;start_date&quot;:&quot;20261020&quot;,&quot;pageIndex&quot;:1}'"></textarea>
                </div>
                <div class="row" style="gap:16px;flex-wrap:wrap">
                  <label class="checkline"><input type="checkbox" id="paste-headers">
                    同时填入请求头（默认不带；Cookie 一律用账号里的）</label>
                  <label class="checkline"><input type="checkbox" id="paste-dates" checked>
                    把日期参数换成占位符（<code class="inline">{{date_compact}}</code> / <code class="inline">{{date}}</code>）</label>
                </div>
                <div class="help">识别范围：cURL 命令（含 Windows 版 ^ 换行）、原始 HTTP 报文、纯 JSON（只填请求体）、纯 URL。
                  日期只在「字段名像日期」时才替换（start_date / date_c / 日期…），商品编码之类的数字不会被误改。</div>`,
              footer: `<button class="btn" data-close>取消</button>
                       <button class="btn primary" id="paste-ok">识别并填入</button>`,
              onMount({ root, close }) {
                const textarea = $('#paste-text', root);
                $('#paste-ok', root).addEventListener('click', () => {
                  let parsed;
                  try {
                    parsed = parsePastedRequest(textarea.value);
                  } catch (err) {
                    toast(err.message, 'error');
                    return;
                  }
                  readForm(); // 保留当前表单已填的其它内容
                  const request = draft.config.request || {};
                  request.method = HTTP_METHODS.includes(parsed.method) ? parsed.method : 'POST';
                  if (parsed.url) request.url = parsed.url;
                  if ($('#paste-headers', root).checked) request.headers = { ...(parsed.headers || {}) };

                  const counter = { count: 0 };
                  if ($('#paste-dates', root).checked) {
                    if (parsed.body && typeof parsed.body === 'object') fillDatePlaceholders(parsed.body, counter);
                    if (request.url) {
                      // URL 里的查询串同样处理（如 ?startDate=20261001）
                      try {
                        const u = new URL(request.url);
                        const params = new URLSearchParams(u.search);
                        let changed = false;
                        params.forEach((value, key) => {
                          const holder = looksLikeDate(key, value);
                          if (holder) {
                            params.set(key, holder);
                            changed = true;
                            counter.count += 1;
                          }
                        });
                        if (changed) {
                          // URLSearchParams 会把 {{ }} 编码成 %7B%7D，还原成占位符原样
                          const query = params
                            .toString()
                            .replace(/%7B%7B/gi, '{{')
                            .replace(/%7D%7D/gi, '}}');
                          request.url = `${u.origin}${u.pathname}?${query}`;
                        }
                      } catch (err) {
                        /* 相对地址或含占位符，跳过 */
                      }
                    }
                  }
                  request.body_type = parsed.bodyType || 'none';
                  request.body =
                    parsed.bodyType === 'json' && typeof parsed.body === 'object'
                      ? JSON.stringify(parsed.body, null, 2)
                      : parsed.body || '';
                  draft.config.request = request;
                  close();
                  render();
                  const bodyText =
                    request.body_type === 'none'
                      ? '无请求体'
                      : `${request.body_type} 请求体`;
                  toast(
                    `已识别：${request.method}${counter.count ? `，${counter.count} 个日期已换成占位符` : ''}（${bodyText}）`,
                    'success',
                    6500
                  );
                });
              },
            });
          };
          const openAccountPicker = () => {
            const chosen = new Set(currentChosen());
            const opts = accountOptions();
            const known = new Set(opts.map((o) => o.value));
            // 已选但不在列表里的账号（子账号列表接口还没更新 / 账号被删）：补进对应分组并勾上，
            // 不再单独分类，保证打开就能看到它是已选状态。
            chosen.forEach((value) => {
              if (known.has(value)) return;
              const isRef = String(value).startsWith('cookie_store|');
              opts.push({
                value,
                group: isRef ? 'Cookie 存储表（平台 / 店铺 / 子店铺）' : '平台账号',
                label: `${value}（当前已选）`,
              });
              known.add(value);
            });
            // 已勾选的排在每组最前，未勾选的在后
            opts.sort((a, b) => Number(chosen.has(b.value)) - Number(chosen.has(a.value)));
            const groups = Array.from(new Set(opts.map((o) => o.group)));
            const chosenText = Array.from(chosen).map((v) => esc(accountLabelOf(v))).join('、');
            openModal({
              title: '选择运行账号（可多选）',
              width: 'wide',
              body: `
                <div class="hint-bar">${icon('info')}<span>运行时会为每个选中的账号各跑一遍取数（一个账号一个任务）。
                  本机执行节点同时可跑 ${esc(String(meta.local_concurrency || 3))} 个任务，超出部分排队等待。</span></div>
                <div class="cell-sub" id="acct-concurrency" style="margin-top:6px"></div>
                <div class="row" style="margin:8px 0"><label class="checkline"><input type="checkbox" id="acct-all" ${
                  chosen.size && chosen.size >= opts.length ? 'checked' : ''
                }> 全选（已选 <b id="acct-picked">${chosen.size}</b> / ${opts.length}）</label></div>
                <div class="cell-sub" style="margin:-2px 0 8px" id="acct-picked-text">${
                  chosen.size ? '已选：' + chosenText : '还没有选账号'
                }</div>
                ${
                  opts.length
                    ? groups
                        .map(
                          (g) => `<div class="card" style="margin:8px 0">
                      <div class="card-head"><h3>${esc(g)}</h3></div>
                      <div class="card-body">
                        ${opts
                          .filter((o) => o.group === g)
                          .map(
                            (o) => `<label class="checkline" data-opt-row style="display:flex;gap:8px;align-items:center;margin:5px 0${
                              chosen.has(o.value) ? ';font-weight:600' : ''
                            }">
                          <input type="checkbox" data-opt="${esc(o.value)}" ${
                              chosen.has(o.value) ? 'checked' : ''
                            } data-label="${esc(o.label)}">
                          <span>${esc(o.label)}</span><span class="tag" data-opt-mark style="${
                              chosen.has(o.value) ? '' : 'display:none'
                            }">已选</span></label>`
                          )
                          .join('')}
                      </div></div>`
                        )
                        .join('')
                    : '<div class="empty">暂无可选账号（请先在「平台账号」登录，或配置 Cookie 落库）</div>'
                }`,
              footer: `<button class="btn" data-close>取消</button><button class="btn primary" id="acct-ok">确定</button>`,
              onMount({ root, close }) {
                const boxes = () => $$('[data-opt]', root);
                // 勾选状态实时反馈：计数、「已选」标记、加粗都跟着变
                const refresh = () => {
                  const picked = boxes().filter((b) => b.checked);
                  const count = $('#acct-picked', root);
                  if (count) count.textContent = picked.length;
                  const text = $('#acct-picked-text', root);
                  if (text)
                    text.textContent = picked.length
                      ? '已选：' + picked.map((b) => String(b.dataset.label || '').split(' · ')[0]).join('、')
                      : '还没有选账号';
                  // 并发预估：选几个账号就建几个任务，本机并发不够时分批跑
                  const hint = $('#acct-concurrency', root);
                  if (hint) {
                    const limit = Math.max(1, Number(meta.local_concurrency) || 3);
                    if (!picked.length) hint.textContent = '';
                    else if (picked.length <= limit)
                      hint.textContent = `${picked.length} 个账号 → ${picked.length} 个任务同时跑`;
                    else
                      hint.textContent =
                        `${picked.length} 个账号 → 每批 ${limit} 个并行，分 ${Math.ceil(picked.length / limit)} 批执行` +
                        '（想全部同时跑，可在「系统设置 → 本机节点并发数」调大）';
                  }
                  boxes().forEach((box) => {
                    const row = box.closest('[data-opt-row]');
                    if (!row) return;
                    const mark = $('[data-opt-mark]', row);
                    if (mark) mark.style.display = box.checked ? '' : 'none';
                    row.style.fontWeight = box.checked ? '600' : '';
                  });
                  const allBox = $('#acct-all', root);
                  if (allBox) allBox.checked = picked.length > 0 && picked.length === boxes().length;
                };
                boxes().forEach((box) => box.addEventListener('change', refresh));
                const all = $('#acct-all', root);
                if (all)
                  all.addEventListener('change', (ev) => {
                    boxes().forEach((b) => (b.checked = ev.target.checked));
                    refresh();
                  });
                refresh();
                $('#acct-ok', root).addEventListener('click', () => {
                  setChosen(boxes().filter((b) => b.checked).map((b) => b.dataset.opt));
                  close();
                  render();
                });
              },
            });
          };

          /* ---------- 读取表单 ---------- */
          const readForm = () => {
            // val：只在元素存在时读取；元素不存在（非当前步）时返回 undefined，
            // 由调用方决定是否覆盖，避免切步骤时把别的步骤的字段清空。
            const val = (id) => {
              const el = $('#' + id, body);
              return el ? el.value.trim() : undefined;
            };
            const num = (id, fallback = 0) => {
              const el = $('#' + id, body);
              return el && el.value !== '' ? Number(el.value) : (el ? fallback : undefined);
            };
            const flag = (id, fallback = false) => {
              const el = $('#' + id, body);
              return el ? el.checked : fallback;
            };
            const parseJsonField = (id, fallback) => {
              const el = $('#' + id, body);
              const text = el ? el.value.trim() : '';
              if (!text) return fallback;
              try {
                return JSON.parse(text);
              } catch (err) {
                throw new Error('「应用运行参数」不是合法的 JSON 数组');
              }
            };
            // 请求体：JSON 与表单体都要存成对象（运行器分别 json.dumps / urlencode，存字符串会报错或包一层引号），
            // 其他类型按原样存字符串。解析失败时保留原文，交给用户自己改。
            const bodyValue = (bodyType, text, prev) => {
              if (text === undefined) return prev;
              if (bodyType === 'json') {
                const raw = text.trim();
                if (!raw) return {};
                try {
                  return JSON.parse(raw);
                } catch (err) {
                  return raw;
                }
              }
              if (bodyType === 'form') {
                const raw = text.trim();
                if (!raw) return {};
                try {
                  const parsed = JSON.parse(raw);
                  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed;
                } catch (err) {
                  /* 不是 JSON，下面按 a=1&b=2 解析 */
                }
                const out = {};
                new URLSearchParams(raw).forEach((value, key) => {
                  out[key] = value;
                });
                return Object.keys(out).length ? out : raw;
              }
              return text;
            };
            const config = draft.config;
            if (step === 1) {
              const prevRequest = config.request || {};
              config.source = {
                ...(config.source || {}),
                type: val('f-source') || (config.source || {}).type || 'http',
                schedule_uuid: val('f-yd-schedule') ?? (config.source || {}).schedule_uuid ?? '',
                robot_uuid: val('f-yd-robot') ?? (config.source || {}).robot_uuid ?? '',
                output_param: val('f-yd-output') ?? (config.source || {}).output_param ?? '',
                poll_interval: num('f-yd-poll', 5) ?? (config.source || {}).poll_interval ?? 5,
                wait_timeout: num('f-yd-wait', 600) ?? (config.source || {}).wait_timeout ?? 600,
                params: parseJsonField('f-yd-params', (config.source || {}).params ?? []),
                browser: {
                  page_url: val('f-br-page') ?? ((config.source || {}).browser || {}).page_url ?? '',
                  wait_ms: num('f-br-wait', 6000) ?? ((config.source || {}).browser || {}).wait_ms ?? 6000,
                  channel: val('f-br-channel') ?? ((config.source || {}).browser || {}).channel ?? 'auto',
                  headless: flag('f-br-headless', true),
                },
              };
              config.request = {
                ...prevRequest,
                url: val('f-url') ?? prevRequest.url ?? '',
                method: val('f-method') ?? prevRequest.method ?? 'GET',
                headers: collectKv(body, 'headers'),
                params: collectKv(body, 'params'),
                body_type: val('f-body-type') ?? prevRequest.body_type ?? 'none',
                body: bodyValue(
                  val('f-body-type') ?? prevRequest.body_type ?? 'none',
                  val('f-body'),
                  prevRequest.body ?? ''
                ),
                account: prevRequest.account ?? '',
                accounts: prevRequest.accounts || [],
                timeout: num('f-timeout', 30) ?? prevRequest.timeout ?? 30,
                retry: num('f-retry', 0) ?? prevRequest.retry ?? 0,
                verify_ssl: flag('f-verify', true),
                token: {
                  url: val('f-token-url') ?? (prevRequest.token || {}).url ?? '',
                  regex: val('f-token-regex') ?? (prevRequest.token || {}).regex ?? '',
                },
              };
            }
            if (step === 2) {
              config.paging = {
                ...config.paging,
                mode: val('f-mode') ?? config.paging.mode ?? 'none',
                param: val('f-param') ?? config.paging.param ?? 'page',
                page_size_param: val('f-size-param') ?? config.paging.page_size_param ?? '',
                page_size: num('f-page-size', 0) ?? config.paging.page_size ?? 0,
                start: num('f-start', 1) ?? config.paging.start ?? 1,
                max_pages: num('f-max-pages', 1) ?? config.paging.max_pages ?? 1,
                max_rows: num('f-max-rows', 0) ?? config.paging.max_rows ?? 0,
                stop_when_total: val('f-total-path') ?? config.paging.stop_when_total ?? '',
                stop_when_empty: flag('f-stop-empty', true),
                delay: num('f-delay', 0) ?? config.paging.delay ?? 0,
                cursor_path: val('f-cursor-path') ?? config.paging.cursor_path ?? '',
                cursor_param: val('f-cursor-param') ?? config.paging.cursor_param ?? 'cursor',
                date_start: val('f-date-start') ?? config.paging.date_start ?? '',
                date_end: val('f-date-end') ?? config.paging.date_end ?? '',
              };
              config.extract = {
                ...config.extract,
                path: val('f-extract-path') ?? config.extract.path ?? '',
                expand: val('f-extract-expand') ?? config.extract.expand ?? '',
                flatten: flag('f-flatten', true),
                keys: collectKeyRows(),
              };
            }
            if (step === 3) {
              config.process = {
                enabled: flag('f-process-on', false),
                timing: val('f-process-timing') ?? 'all',
                code: $('#f-process-code', body) ? $('#f-process-code', body).value : config.process.code || '',
              };
            }
            if (step === 4) {
              const mapping = [];
              $$('[data-map]', body).forEach((row) => {
                const source = $('[data-map-source]', row)?.value.trim() || '';
                const column = $('[data-map-column]', row)?.value.trim() || '';
                if (source || column) mapping.push({ source, column });
              });
              const columns = [];
              $$('[data-col]', body).forEach((row) => {
                const name = $('[data-col-name]', row)?.value.trim() || '';
                const source = $('[data-col-source]', row)?.value || 'text';
                const value = $('[data-col-value]', row)?.value ?? '';
                const overwrite = !!$('[data-col-overwrite]', row)?.checked;
                // source：account:<账号字段> / var:<运行时参数> / text（固定文本）
                if (name) columns.push({ name, source, value, overwrite });
              });
              config.db = {
                ...config.db,
                enabled: flag('f-db-on', true),
                datasource_id: (val('f-datasource') !== undefined ? Number(val('f-datasource') || 0)
                                 : config.db.datasource_id || 0),
                table: val('f-table') ?? config.db.table ?? '',
                mode: val('f-db-mode') ?? config.db.mode ?? 'all',
                batch_size: num('f-batch', 500) ?? config.db.batch_size ?? 500,
                truncate_before: flag('f-truncate', false),
                delete_before: flag('f-delete-on', false),
                allow_empty: flag('f-allow-empty', false),
                delete_keys: (() => {
                  const text = val('f-delete-keys');
                  if (text === undefined) return config.db.delete_keys || [];
                  return text.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
                })(),
                dry_run: flag('f-dry-run', false),
                sql: $('#f-sql', body) ? $('#f-sql', body).value.trim() : config.db.sql || '',
                mapping,
                columns,
              };
              config.online_table = {
                ...config.online_table,
                enabled: flag('f-dt-on', false),
                account: val('f-dt-account') ?? config.online_table.account ?? '',
                workbook_id: val('f-dt-workbook') ?? config.online_table.workbook_id ?? '',
                sheet_id: val('f-dt-sheet') ?? config.online_table.sheet_id ?? '',
                write_mode: val('f-dt-mode') ?? config.online_table.write_mode ?? 'overwrite',
                header: flag('f-dt-header', true),
                start_row: num('f-dt-start', 1) ?? config.online_table.start_row ?? 1,
              };
            }
            draft.name = val('f-name') || draft.name;
            draft.category = val('f-category') || draft.category;
            draft.description = val('f-description') || draft.description;
            return config;
          };

          const collectKeyRows = () => {
            const keys = [];
            const seen = new Set();
            // 勾选的 JSON 键（二维表列）
            $$('[data-key-check]', body).forEach((box) => {
              if (!box.checked) return;
              const source = box.value.trim();
              const nameEl = box.closest('.key-check-row')?.querySelector('[data-key-name]');
              const target = (nameEl ? nameEl.value.trim() : '') || source.split('.').pop();
              if (source) {
                keys.push({ source, target });
                seen.add(source);
              }
            });
            // 自定义路径（不在识别字段里的键）
            $$('[data-key-row]', body).forEach((row) => {
              const source = $('[data-key-source]', row).value.trim();
              const target = $('[data-key-target]', row).value.trim();
              if ((source || target) && source && !seen.has(source)) {
                keys.push({ source, target: target || source.split('.').pop() });
              }
            });
            return keys;
          };

          /* ---------- 保存 ---------- */
          const save = async () => {
            const config = readForm();
            if (!draft.name) {
              toast('请填写管道名称', 'warn');
              step = 1;
              render();
              return null;
            }
            const validation = await api.post('/api/pipelines/validate', { config });
            if (!validation.ok) {
              toast('配置有误：' + validation.errors[0], 'error', 6000);
              return null;
            }
            const payload = {
              name: draft.name,
              category: draft.category,
              description: draft.description,
              enabled: draft.enabled,
              config,
            };
            try {
              const saved = pipeline
                ? await api.put('/api/pipelines/' + pipeline.id, payload)
                : await api.post('/api/pipelines', payload);
              toast('已保存', 'success');
              load();
              return saved;
            } catch (err) {
              toast(err.message, 'error');
              return null;
            }
          };

          /* ---------- 各步骤表单 ---------- */
          const stepOne = () => {
            const r = draft.config.request || {};
            const p = draft.config.paging || {};
            const s = draft.config.source || {};
            const br = s.browser || {};
            const sourceType = s.type || 'http';
            const sourceTypes = (meta.source_types || [
              { value: 'http', label: 'HTTP 接口（请求返回 JSON）' },
              { value: 'yingdao', label: '影刀流程（RPA 抓页面）' },
            ]).slice();
            // 后端还没重启时 meta 里可能没有「浏览器接口」，这里补上，避免编辑时把来源改回 HTTP
            if (!sourceTypes.some((t) => t.value === 'browser')) {
              sourceTypes.push({
                value: 'browser',
                label: '浏览器接口（页面自动签名）',
                desc: '用无头浏览器打开站点页面后请求接口，签名/风控参数由站点脚本自动附加',
              });
            }
            return `
              <div class="form-grid">
                <div class="field"><label>数据来源</label>
                  <select id="f-source">
                    ${sourceTypes
                      .map(
                        (t) =>
                          `<option value="${esc(t.value)}" ${sourceType === t.value ? 'selected' : ''}>${esc(
                            t.label || t.value
                          )}</option>`
                      )
                      .join('')}
                  </select>
                  <div class="help">${esc(
                    (sourceTypes.find((t) => t.value === sourceType) || {}).desc || ''
                  )}</div></div>
                <div class="field"><label>使用平台账号（可多选）</label>
                  <div class="row" style="gap:8px;align-items:center">
                    <button type="button" class="btn sm" id="acct-pick">${icon('plus', 14)} 选择账号</button>
                    <span class="cell-sub" id="acct-count"></span>
                  </div>
                  <div id="acct-chosen" style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px"></div>
                  <div class="help">可选 Cookie 存储表账号（平台名称 + 店铺名称 + 子店铺名称，三者唯一）或平台账号；
                    运行时会为每个所选账号各跑一遍、并行执行，并自动写入
                    <code class="inline">sub_account_name</code> 列</div></div>
              </div>

              <div data-source-pane="browser" ${sourceType === 'browser' ? '' : 'hidden'}>
                <div class="hint-bar">${icon('info')}<span>
                  浏览器来源会在运行时用无头浏览器打开下面这个页面（带所选账号 Cookie），
                  再在页面里请求「接口地址」，签名 / 风控参数（如内容平台C罗盘的 a_bogus）由站点脚本自动附加。
                  接口地址、参数、分页、字段都按 HTTP 接口的规则填。
                </span></div>
                <div class="form-grid">
                  <div class="field full"><label>先打开的页面地址</label>
                    <input type="text" id="f-br-page" value="${esc(br.page_url || '')}"
                      placeholder="https://compass.jinritemai.com/shop/live-overview">
                    <div class="help">留空 = 自动用接口地址的域名首页；建议填真实的业务页面，签名更稳</div></div>
                  <div class="field"><label>页面加载后等待(毫秒)</label>
                    <input type="number" id="f-br-wait" value="${esc(br.wait_ms || 6000)}">
                    <div class="help">等页面脚本初始化完成，慢的话调到 8000~10000</div></div>
                  <div class="field"><label>浏览器通道</label>
                    <select id="f-br-channel">
                      ${['auto', 'msedge', 'chrome', 'chromium']
                        .map(
                          (c) =>
                            `<option value="${c}" ${(br.channel || 'auto') === c ? 'selected' : ''}>${
                              c === 'auto' ? '自动（内置 Chromium）' : c
                            }</option>`
                        )
                        .join('')}
                    </select></div>
                  <label class="checkline" style="margin-top:22px">
                    <input type="checkbox" id="f-br-headless" ${br.headless === false ? '' : 'checked'}> 无头运行（不弹窗口）</label>
                </div>
              </div>

              <div data-source-pane="yingdao" ${sourceType === 'yingdao' ? '' : 'hidden'}>
                <div class="form-grid">
                  <div class="field"><label>影刀任务 scheduleUuid <span class="required">*</span></label>
                    <input type="text" id="f-yd-schedule" value="${esc(s.schedule_uuid || '')}"
                      placeholder="影刀控制台 → 任务管理 → 右键获取">
                    <div class="help">流程跑完后把数据行（JSON 数组）放到输出参数里，例如
                      <code class="inline">[{"skuid":"...","aobao_id":"...","cost_ratio":"12%"}]</code></div></div>
                  <div class="field"><label>应用 robotUuid（可留空）</label>
                    <input type="text" id="f-yd-robot" value="${esc(s.robot_uuid || '')}"
                      placeholder="留空=按任务里编排的默认应用与参数执行"></div>
                  <div class="field"><label>取数据的输出参数名</label>
                    <input type="text" id="f-yd-output" value="${esc(s.output_param || '')}"
                      placeholder="留空=自动找第一个 JSON 输出">
                    <div class="help">影刀应用把数据放在哪个输出参数，就填它的名字（如 rows / data）</div></div>
                  <div class="field"><label>轮询间隔(秒)</label>
                    <input type="number" id="f-yd-poll" value="${esc(s.poll_interval || 5)}"></div>
                  <div class="field"><label>等待超时(秒)</label>
                    <input type="number" id="f-yd-wait" value="${esc(s.wait_timeout || 600)}"></div>
                </div>
                <div class="field full"><label>应用运行参数（JSON 数组，可留空）</label>
                  <textarea id="f-yd-params" rows="6" placeholder='[{"name":"date","value":"{{today}}","type":"str"}]'>${esc(
                    s.params && s.params.length ? JSON.stringify(s.params, null, 2) : ''
                  )}</textarea>
                  <div class="help">支持 <code class="inline">{{today}} {{yesterday}} {{shop_name}} {{platform_code}}
                    {{account_name}} {{username}} {{timestamp}}</code>；账号密码类参数建议直接写在影刀流程里</div></div>
              </div>

              <div data-source-pane="http" ${sourceType === 'yingdao' ? 'hidden' : ''}>
              <div class="form-grid">
                <div class="field full"><label>接口地址 <span class="required">*</span></label>
                  <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center">
                    <input type="text" id="f-url" value="${esc(r.url || '')}" placeholder="https://api.example.com/orders"
                           style="flex:1;min-width:280px">
                    <button class="btn sm" id="paste-import" type="button">${icon('import', 14)} 智能识别填入</button>
                  </div>
                  <div class="help">把浏览器 / Postman / Fiddler 里复制出来的 cURL 命令粘贴进来，自动识别
                    <b>方法 + 地址 + 请求体</b>（Cookie 仍由所选账号自动注入，请求头默认不带）。
                    支持占位符：${(meta.placeholder_help || [])
                      .map((h) => `<code class="inline" title="${esc(h.desc)}">${esc(h.key)}</code>`)
                      .join(' ')}</div></div>
                <div class="field"><label>请求方法</label>
                  <select id="f-method">${HTTP_METHODS.map(
                    (m) => `<option value="${m}" ${r.method === m ? 'selected' : ''}>${m}</option>`
                  ).join('')}</select></div>
                <div class="field"><label>请求超时(秒)</label>
                  <input type="number" id="f-timeout" value="${esc(r.timeout || 30)}"></div>
                <div class="field"><label>失败重试次数</label>
                  <input type="number" id="f-retry" value="${esc(r.retry ?? 0)}"></div>
                <label class="checkline"><input type="checkbox" id="f-verify" ${r.verify_ssl !== false ? 'checked' : ''}>
                  校验 HTTPS 证书</label>
              </div>
              <div class="form-grid">
                <div class="field full"><label>请求头 Headers</label>
                  ${kvEditor('headers', r.headers, 'Header 名', '值', '例如 Authorization、X-Token')}</div>
                <div class="field full"><label>请求参数 Params（查询串 / Query）</label>
                  ${kvEditor(
                    'params',
                    r.params,
                    '参数名',
                    '值',
                    '分页接口就写 <code class="inline">page={{page}}</code>、<code class="inline">size={{page_size}}</code>'
                  )}</div>
              </div>
              <div class="form-grid">
                <div class="field"><label>Body 类型</label>
                  <select id="f-body-type">${[
                    ['none', '无'],
                    ['json', 'JSON'],
                    ['form', '表单 form'],
                    ['raw', '原始文本'],
                  ]
                    .map(
                      ([v, l]) =>
                        `<option value="${v}" ${(r.body_type || 'none') === v ? 'selected' : ''}>${l}</option>`
                    )
                    .join('')}</select></div>
                <label class="checkline" style="margin-top:22px">当前分页方式：<span class="badge plain">${
                  (p.mode || 'none') === 'none' ? '单次请求' : p.mode
                }</span></label>
                <div class="field full"><label>Body 内容</label>
                  <textarea id="f-body" rows="4" placeholder='{"cursor": "{{cursor}}", "limit": "{{page_size}}"}'>${esc(
                    typeof r.body === 'string' ? r.body : r.body ? JSON.stringify(r.body, null, 2) : ''
                  )}</textarea>
                  <div class="help">Body 类型为 JSON 时填 JSON 文本（按对象发送）；可直接使用 ${'{{page}}'} / ${'{{page_size}}'} / ${'{{cursor}}'} / ${'{{date}}'} / ${'{{date_compact}}'} / ${'{{token}}'} 占位符</div></div>
              </div>

              <div class="card" style="margin-bottom:16px">
                <div class="card-head"><h3>令牌提取（可选）</h3>
                  <div class="actions"><span class="cell-sub">有些接口要求请求体带一次性的 _scm_token_ 之类令牌，先从页面里取出来</span></div></div>
                <div class="card-body">
                  <div class="form-grid">
                    <div class="field"><label>令牌页地址</label>
                      <input type="text" id="f-token-url" value="${esc((r.token || {}).url || '')}" placeholder="https://web.txcs.tmall.com/pages/chaoshi/ai_tj_item_v2?supplier_c={{sub_account_code}}">
                      <div class="help">用当前账号的 Cookie 先请求这个页面（支持 ${'{{变量}}'}）；留空 = 不提取</div></div>
                    <div class="field"><label>令牌正则</label>
                      <input type="text" id="f-token-regex" value="${esc((r.token || {}).regex || '')}" placeholder="_scm_token_\\s*=\\s*'([^']+)'">
                      <div class="help">留空用默认：${"_scm_token_\\s*=\\s*'([^']+)'"}</div></div>
                  </div>
                </div>
              </div>
              </div>`;
          };

          const stepTwo = () => {
            const e = draft.config.extract || {};
            const p = draft.config.paging || {};
            const keys = e.keys || [];
            return `
              <div class="hint-bar">${icon('info')}<span>
                先从返回的 JSON 里找到"装着数据列表"的路径（例如 <code class="inline">data.orders</code>）；
                再决定只保留哪几个字段。字段留空表示保留全部字段。
              </span></div>
              <div class="form-grid">
                <div class="field"><label>数据列表路径</label>
                  <input type="text" id="f-extract-path" value="${esc(e.path || '')}" placeholder="data.orders 或 data.list[*]">
                  <div class="help">留空表示响应本身就是数组</div></div>
                <div class="field"><label>再展开一层数组（可选）</label>
                  <input type="text" id="f-extract-expand" value="${esc(e.expand || '')}" placeholder="skuInfoList">
                  <div class="help">列表里每条记录还含子数组时（如报名记录里的 SKU 明细），填子数组字段名即可一行一个 SKU</div></div>
                <label class="checkline" style="margin-top:22px">
                  <input type="checkbox" id="f-flatten" ${e.flatten !== false ? 'checked' : ''}> 把嵌套对象展开成 父.子 形式的键</label>
              </div>

              <div class="card" style="margin-bottom:16px">
                <div class="card-head"><h3>提取字段（可选：一般不用改）</h3>
                  <div class="actions">
                    <button class="btn sm" id="key-check-all" ${sourceColumns.length ? '' : 'disabled'}>${icon('check', 13)} 全选</button>
                    <button class="btn sm" id="key-check-none" ${sourceColumns.length ? '' : 'disabled'}>清空</button>
                    <button class="btn sm" id="key-add">${icon('plus', 13)} 自定义路径</button>
                  </div>
                </div>
                <div class="card-body">
                  ${
                    sourceColumns.length
                      ? `<div class="key-check-list" id="key-check-list">${sourceColumns
                          .map((col) => {
                            const hit = keys.find((k) => k.source === col);
                            const target = (hit && hit.target) || col.split('.').pop();
                            const checked = hit ? 'checked' : keys.length ? '' : 'checked';
                            return `<label class="key-check-row"><input type="checkbox" data-key-check value="${esc(col)}" ${checked}>
                              <code class="inline" title="${esc(col)}">${esc(col)}</code><span class="cell-sub">→</span>
                              <input type="text" data-key-name value="${esc(target)}" placeholder="输出名称"></label>`;
                          })
                          .join('')}</div>`
                      : '<div class="cell-sub">还没有识别到字段</div>'
                  }
                  <div id="key-rows">
                    ${
                      keys
                        .filter((k) => !sourceColumns.includes(k.source))
                        .map(
                          (k) => `<div class="kv-row" data-key-row>
                        <input type="text" data-key-source value="${esc(k.source || '')}" placeholder="JSON 里的键 / 路径，如 order_no、user.name 或 list[labName=费用比例].labValue">
                        <input type="text" data-key-target value="${esc(k.target || '')}" placeholder="输出名称，如 订单号">
                        <button class="btn xs danger" data-key-remove>${icon('trash', 13)}</button>
                      </div>`
                        )
                        .join('')
                    }
                  </div>
                  ${
                    sourceColumns.length
                      ? '<div class="help" style="margin-top:8px">一般不用动：④「字段映射」里用到的 JSON 键会自动带进数据。<br>这里只用于两种情况：① 想给字段改名（改「输出名称」）；② 想限制只保留部分字段。什么都不勾 = 保留全部字段</div>'
                      : '<div class="help" style="margin-top:8px">先在上一步点「抓一页看看 JSON」识别字段，就能在这里勾选；也可「自定义路径」手写 <code class="inline">a.b.c</code>，数组里的对象用 <code class="inline">list[labName=费用比例].labValue</code> 取（方括号里支持 <code class="inline">=</code> / <code class="inline">*=</code> / <code class="inline">^=</code> / <code class="inline">$=</code> / <code class="inline">!=</code> 与数字下标）</div>'
                  }
                </div>
              </div>

              <div class="card">
                <div class="card-head"><h3>分页设置</h3>
                  <div class="actions"><span class="cell-sub">一页一页抓，直到满足结束条件</span></div></div>
                <div class="card-body">
                  <div class="form-grid">
                    <div class="field"><label>分页方式</label>
                      <select id="f-mode">${(meta.paging_modes || [])
                        .map(
                          (m) =>
                            `<option value="${m.value}" ${(p.mode || 'none') === m.value ? 'selected' : ''}>${esc(
                              m.label
                            )}</option>`
                        )
                        .join('')}</select></div>
                    <div class="field"><label>页码/偏移参数名</label>
                      <input type="text" id="f-param" value="${esc(p.param || 'page')}" placeholder="page / offset"></div>
                    <div class="field"><label>每页条数参数名（可选）</label>
                      <input type="text" id="f-size-param" value="${esc(p.page_size_param || '')}" placeholder="size"></div>
                    <div class="field"><label>每页条数</label>
                      <input type="number" id="f-page-size" value="${esc(p.page_size || 0)}"></div>
                    <div class="field"><label>起始页码</label>
                      <input type="number" id="f-start" value="${esc(p.start || 1)}"></div>
                    <div class="field"><label>最多请求次数</label>
                      <input type="number" id="f-max-pages" value="${esc(p.max_pages || 1)}">
                      <div class="help">上限保护，达到即停止</div></div>
                    <div class="field"><label>最多抓取条数（0=不限）</label>
                      <input type="number" id="f-max-rows" value="${esc(p.max_rows || 0)}"></div>
                    <div class="field"><label>总数路径（可选）</label>
                      <input type="text" id="f-total-path" value="${esc(p.stop_when_total || '')}" placeholder="data.total">
                      <div class="help">抓满 total 条就停止，避免多请求一页</div></div>
                    <div class="field"><label>游标路径（游标分页用）</label>
                      <input type="text" id="f-cursor-path" value="${esc(p.cursor_path || '')}" placeholder="data.next_cursor"></div>
                    <div class="field"><label>游标参数名</label>
                      <input type="text" id="f-cursor-param" value="${esc(p.cursor_param || 'cursor')}"></div>
                    <div class="field"><label>每页间隔(秒)</label>
                      <input type="number" id="f-delay" value="${esc(p.delay || 0)}">
                      <div class="help">礼貌抓取，避免触发风控</div></div>
                    <div class="field"><label>开始日期（按日期区间时用）</label>
                      <input type="text" id="f-date-start" value="${esc(p.date_start || '')}" placeholder="2026-10-01">
                      <div class="help">留空 = 只跑前一天；填了就按区间逐天抓取</div></div>
                    <div class="field"><label>结束日期</label>
                      <input type="text" id="f-date-end" value="${esc(p.date_end || '')}" placeholder="2026-10-15">
                      <div class="help">留空 = 与开始日期相同；请求参数/请求体里用 {{date}}、{{date_compact}} 引用当天</div></div>
                    <label class="checkline" style="margin-top:22px">
                      <input type="checkbox" id="f-stop-empty" ${p.stop_when_empty !== false ? 'checked' : ''}> 某页没有数据时自动结束</label>
                  </div>
                </div>
              </div>`;
          };

          const stepThree = () => {
            const pr = draft.config.process || {};
            const hasRaw = previewRawRows().length > 0;
            return `
              <div class="hint-bar">${icon('info')}<span>
                可选节点。固定变量：<code class="inline">rows</code>（抓一页得到的原始数据 list[dict]）、
                <code class="inline">df</code>（pandas DataFrame）、<code class="inline">columns</code>（固定列顺序）、<code class="inline">ctx</code>。
                处理后把结果写回 <code class="inline">rows</code> 或 <code class="inline">result</code>：
                <code class="inline">rows = df.to_dict("records")</code> 或 <code class="inline">rows = df.values.tolist()</code>（二维列表，按 columns 顺序入库）。
                平台已内置 <code class="inline">pandas</code> / <code class="inline">openpyxl</code>。
              </span></div>
              <label class="checkline"><input type="checkbox" id="f-process-on" ${pr.enabled ? 'checked' : ''}> 启用 Python 处理节点</label>
              <div class="form-grid">
                <div class="field"><label>执行时机</label>
                  <select id="f-process-timing">
                    <option value="all" ${pr.timing !== 'page' ? 'selected' : ''}>全部抓取完成后统一处理（可输出二维表）</option>
                    <option value="page" ${pr.timing === 'page' ? 'selected' : ''}>每抓完一页就处理（适合边抓边入库）</option>
                  </select></div>
                <div class="field"><label>示例</label>
                  <button class="btn sm" id="proc-example">${icon('script', 13)} 插入示例代码</button></div>
              </div>
              <div class="field"><label>处理代码</label>
                <textarea id="f-process-code" rows="14" spellcheck="false" placeholder="${esc(
                  meta.process_example || ''
                )}">${esc(pr.code || '')}</textarea></div>
              <div class="card" style="margin-top:12px">
                <div class="card-head"><h3>控制台</h3>
                  <div class="actions">
                    <span class="cell-sub" id="proc-console-state">${
                      hasRaw ? '原始数据已就绪（来自「抓一页看看 JSON」）' : '还没有原始数据，请先点「抓一页看看 JSON」'
                    }</span>
                    <button class="btn sm primary" id="proc-run">${icon('play', 13)} 运行</button>
                  </div>
                </div>
                <div class="card-body">
                  <pre class="code" id="proc-console" style="min-height:120px;max-height:240px;overflow:auto;margin:0 0 12px">点「运行」执行上面的代码，这里显示打印输出 / 处理结果 / 报错信息。</pre>
                  <div id="proc-run-result"></div>
                </div>
              </div>`;
          };

          const stepFour = () => {
            const d = draft.config.db || {};
            const dt = draft.config.online_table || {};
            const datasources = meta.datasources || [];
            return `
              <div class="form-grid">
                <label class="checkline" style="margin-top:0">
                  <input type="checkbox" id="f-db-on" ${d.enabled ? 'checked' : ''}> 写入数据库（不勾选则只输出二维表与文件）</label>
                <label class="checkline" style="margin-top:0">
                  <input type="checkbox" id="f-dry-run" ${d.dry_run ? 'checked' : ''}> 试运行模式（打印 SQL 但不真正写库）</label>
                <div class="field"><label>目标数据源</label>
                  <select id="f-datasource">
                    <option value="">请选择</option>
                    ${datasources
                      .map(
                        (ds) =>
                          `<option value="${ds.id}" ${String(d.datasource_id) === String(ds.id) ? 'selected' : ''}>${esc(
                            ds.name
                          )}（${esc(ds.kind)}${ds.read_only ? ' · 只读' : ''}）</option>`
                      )
                      .join('')}
                  </select>
                  <div class="help">只读数据源无法写入，可在「数据库配置」中关闭只读保护</div></div>
                <div class="field"><label>目标表名</label>
                  <div class="row">
                    <input type="text" id="f-table" value="${esc(d.table || '')}" placeholder="orders">
                    <button class="btn sm" id="db-columns">${icon('search', 13)} 读取列</button>
                  </div></div>
                <div class="field"><label>入库模式</label>
                  <select id="f-db-mode">
                    <option value="all" ${d.mode !== 'page' ? 'selected' : ''}>全部抓完合并后一次入库</option>
                    <option value="page" ${d.mode === 'page' ? 'selected' : ''}>抓一页入库一页（数据量大时推荐）</option>
                  </select></div>
                <div class="field"><label>每批写入行数</label>
                  <input type="number" id="f-batch" value="${esc(d.batch_size || 500)}"></div>
                <label class="checkline"><input type="checkbox" id="f-truncate" ${d.truncate_before ? 'checked' : ''}>
                  入库前先清空目标表（DELETE）</label>
                <label class="checkline"><input type="checkbox" id="f-delete-on" ${d.delete_before ? 'checked' : ''}>
                  入库前按判断列删除已有数据（避免重复，推荐）</label>
                <label class="checkline"><input type="checkbox" id="f-allow-empty" ${d.allow_empty ? 'checked' : ''}>
                  允许入库 0 行（当天本来就没数据，看板不算异常）</label>
                <div class="help" style="margin:-4px 0 6px 24px">
                  不勾选时：运行成功但 0 行入库会标成「入库为空」异常，补录时会重跑；
                  休息日 / 无数据的日子多的话可以勾上。</div>
                <div class="field full"><label>删除判断列（逗号分隔）</label>
                  <input type="text" id="f-delete-keys"
                         value="${esc(((d.delete_keys && d.delete_keys.length ? d.delete_keys : ['sub_shop_name', 'statistical_date']).join(',')))}"
                         placeholder="sub_shop_name,statistical_date">
                  <div class="help">默认「子店铺名称 + 业务日期」：写入前先删掉库里同一店铺、同一业务日期的旧数据，
                    再写入本次结果 —— 重复跑同一天不会产生重复行（只删旧数据，不删本次抓到的行）</div></div>
              </div>

              <div class="card" style="margin:6px 0 16px">
                <div class="card-head"><h3>字段映射：JSON 字段 → 数据库列</h3>
                  <div class="actions">
                    <button class="btn sm" id="map-auto" ${sourceChoices().length ? '' : 'disabled'}>${icon('refresh', 13)} 自动匹配</button>
                    <button class="btn sm" id="map-add">${icon('plus', 13)} 添加</button>
                  </div>
                </div>
                <div class="card-body">
                  <div id="map-rows">${mapRowsHtml(d.mapping || [])}</div>
                  ${
                    tableColumns.length
                      ? `<div class="help" style="margin-top:10px">目标表列：${tableColumns
                          .map((c) => `<span class="tag">${esc(c)}</span>`)
                          .join('')}</div>`
                      : ''
                  }
                  ${
                    sourceChoices().length
                      ? `<div class="help" style="margin-top:6px">可用 JSON 键：${sourceChoices()
                          .map((c) => `<span class="tag">${esc(c)}</span>`)
                          .join('')}</div>`
                      : `<div class="help" style="margin-top:6px">提示：先在「抓一页看看 JSON」里确认字段，或直接手写字段名</div>`
                  }
                  <div class="help" style="margin-top:6px">
                    左边填<b>接口里的 JSON 键</b>（或 <code class="inline">a.b</code> 路径），
                    右边从<b>上面「读取列」读到的表列</b>里选，<b>两边名字可以不同</b>
                    —— 例如把页面的 <code class="inline">itemId</code> 入到库里的 <code class="inline">itemcode</code> 列。
                    处理代码里也能直接用库列名取这一列的值。
                  </div>
                </div>
              </div>

              <div class="card" style="margin:6px 0 16px">
                <div class="card-head"><h3>自定义数据列（抓取数据里没有的运行期字段）</h3>
                  <div class="actions">
                    <button class="btn sm" id="col-add">${icon('plus', 13)} 添加列</button>
                  </div>
                </div>
                <div class="card-body">
                  <div id="col-rows">${colRowsHtml(d.columns || [])}</div>
                  <div class="help" style="margin-top:8px">
                    <b>列名</b>只能从目标表已有的列里选（${
                      tableColumns.length ? `已读取到 ${tableColumns.length} 个列` : '先选数据源/表或点「读取列」'
                    }）；<b>数据来源</b>三选一：
                    ① 固定文本（手动填写）　② 运行账号信息（来自 Cookie 存储表那一行：平台名称、店铺名称、子店铺名称、仓库、
                    以及表里其它列如店铺编码 / 供应商号…，换账号选项跟着变）　③ 运行时接口参数（取数日期、区间开始/结束日期、
                    时间戳等）。选了 ②③ 后值框自动填成占位符并锁定，不能自由输入。
                  </div>
                  ${
                    acctFields.fallback
                      ? `<div class="help" style="margin-top:4px;color:#b45309">账号字段接口暂不可用（后端未重启？），
                         现在只列出常用账号字段；重启后端后可选 Cookie 存储表里的全部列（含店铺编码 / 供应商号等自定义列）。</div>`
                      : ''
                  }
                  <div class="help" style="margin-top:4px">
                    默认<b>只补空</b>：处理/提取已经产出同名列（例如按行内供应商拆出来的 shop_name）时不会被覆盖；
                    勾选「覆盖」才强制用这里的值替换。
                    分页方式选「按日期区间」时，业务日期请用 <code class="inline">取数日期（按天抓取＝当天）</code>
                    —— 这样 10-01~10-10 会逐日抓取，1 号的数据只入 1 号。
                  </div>
                </div>
              </div>

              <div class="card" style="margin:6px 0 16px">
                <div class="card-head"><h3>写入钉钉在线表（可选，与入库各自独立）</h3></div>
                <div class="card-body">
                  <label class="checkline" style="margin-top:0">
                    <input type="checkbox" id="f-dt-on" ${dt.enabled ? 'checked' : ''}> 启用：把数据同时写入钉钉在线表</label>
                  <div class="form-grid" style="margin-top:10px">
                    <div class="field"><label>钉钉应用凭证</label>
                      <select id="f-dt-account">
                        <option value="">请选择（在「平台账号」创建「钉钉」平台账号）</option>
                        ${(meta.dingtalk_accounts || []).map((a) => `<option value="${esc(a.name)}" ${a.name === dt.account ? 'selected' : ''}>${esc(a.name)}</option>`).join('')}
                      </select>
                      <div class="help">在「平台账号」里新建「钉钉（开放平台应用）」账号，扩展字段填写 appKey / appSecret（operatorId 可选）</div></div>
                    <div class="field"><label>workbookId（表格 ID）</label>
                      <input type="text" id="f-dt-workbook" value="${esc(dt.workbook_id || '')}" placeholder="表格 URL 中的 workbookId"></div>
                    <div class="field"><label>sheetId（工作表）</label>
                      <input type="text" id="f-dt-sheet" value="${esc(dt.sheet_id || '')}" placeholder="如 1 或 工作表标题"></div>
                    <div class="field"><label>写入模式</label>
                      <select id="f-dt-mode">
                        <option value="overwrite" ${dt.write_mode !== 'append' ? 'selected' : ''}>覆盖原数据（先清空目标范围再写入）</option>
                        <option value="append" ${dt.write_mode === 'append' ? 'selected' : ''}>追加到末尾（保留原数据，从下一行写）</option>
                      </select></div>
                    <div class="field"><label>数据起始行</label>
                      <input type="number" id="f-dt-start" value="${esc(dt.start_row || 1)}"></div>
                    <label class="checkline"><input type="checkbox" id="f-dt-header" ${dt.header !== false ? 'checked' : ''}> 首行写表头（列名）</label>
                  </div>
                </div>
              </div>

              <div class="form-grid">
                <div class="field full"><label>自定义入库 SQL（可选）</label>
                  <textarea id="f-sql" rows="4" spellcheck="false" placeholder="INSERT INTO orders (order_no, amount) VALUES (:order_no, :amount)">${esc(
                    d.sql || ''
                  )}</textarea>
                  <div class="help">留空则按上面的字段映射自动生成 INSERT。自定义时用 <code class="inline">:列名</code> 占位，
                    列名与映射里的「数据库列」一致。</div></div>
                <div class="field full"><label>将要执行的 SQL</label>
                  <pre class="code" id="sql-preview">（保存后预览）</pre>
                  <div class="row" style="margin-top:8px">
                    <button class="btn sm" id="sql-preview-btn">${icon('terminal', 13)} 生成 SQL 预览</button>
                  </div></div>
              </div>`;
          };

          // 自定义列：列名 + 取值来源（账号数据 / 运行时参数 / 固定文本）
          // 选账号数据或运行时参数时值自动填成 {{字段名}} 且只读 —— 只能从下拉里选，不能自由输入
          const colRowHtml = (c) => {
            const col = c || {};
            const source = colSourceOf(col);
            const groups = columnSources();
            const options = groups
              .map(
                (g) =>
                  `<optgroup label="${esc(g.label)}">` +
                  g.items
                    .map(
                      (i) =>
                        `<option value="${esc(i.value)}" ${i.value === source ? 'selected' : ''}>${esc(
                          i.label
                        )}</option>`
                    )
                    .join('') +
                  '</optgroup>'
              )
              .join('');
            // 账号字段还没加载完 / 旧配置用的字段当前不在选项里：保留原样显示，避免被下拉“吃掉”
            const known = groups.some((g) => g.items.some((i) => i.value === source));
            const extraOption = known
              ? ''
              : `<optgroup label="当前配置"><option value="${esc(source)}" selected>${esc(
                  source === 'text' ? '固定文本' : source
                )}</option></optgroup>`;
            const isText = source === 'text';
            const value =
              col.value === undefined || col.value === null ? '' : String(col.value);
            const shown = isText ? value : templateOfSource(source) || value;
            return `<div class="kv-row" data-col>
                  <select data-col-name style="min-width:190px">${colNameOptions(col.name || '')}</select>
                  <select data-col-source style="min-width:230px">${options}${extraOption}</select>
                  <input type="text" data-col-value value="${esc(shown)}"
                         placeholder="${isText ? '固定文本，如 示例品牌' : ''}" ${isText ? '' : 'readonly'}>
                  <label class="cell-sub nowrap" title="默认只在该列为空时填；勾选后即使已有值也强制覆盖">
                    <input type="checkbox" data-col-overwrite ${col.overwrite ? 'checked' : ''}> 覆盖
                  </label>
                  <button class="btn xs danger" data-col-remove>${icon('trash', 13)}</button>
                </div>`;
          };

          const colRowsHtml = (columns) => {
            if (!(columns || []).length)
              return '<div class="cell-sub" data-col-empty>还没有自定义列；点「添加列」补业务日期 / 店铺名称等</div>';
            return (columns || []).map((c) => colRowHtml(c)).join('');
          };

          // 列名只能是目标表里已有的列：从「读取到的表列」里选，不允许自由输入
          const colNameOptions = (current) => {
            const names = tableColumns.slice();
            if (current && !names.includes(current)) names.unshift(current);
            const head = '<option value="">选择入库列…</option>';
            return (
              head +
              names
                .map(
                  (n) =>
                    `<option value="${esc(n)}" ${n === current ? 'selected' : ''}>${esc(n)}${
                      tableColumns.includes(n) ? '' : '（表里没有该列）'
                    }</option>`
                )
                .join('')
            );
          };

          // 数据库列：只从「读取列」读到的真实列里选，不会出现表里没有的列。
          // 老配置里表里已不存在的列仍保留可见（标注出来），避免静默丢数据。
          const mapColumnHtml = (current) => {
            const cur = (current || '').trim();
            if (!tableColumns.length) {
              return `<input type="text" data-map-column value="${esc(cur)}"
                        placeholder="数据库列名（点上方「读取列」后可下拉选）">`;
            }
            const options = ['<option value="">选择入库列…</option>'].concat(
              tableColumns.map(
                (n) => `<option value="${esc(n)}" ${n === cur ? 'selected' : ''}>${esc(n)}</option>`
              )
            );
            if (cur && !tableColumns.includes(cur)) {
              options.push(`<option value="${esc(cur)}" selected>${esc(cur)}（表里没有该列）</option>`);
            }
            return `<select data-map-column>${options.join('')}</select>`;
          };

          const mapRowsHtml = (mapping) => {
            if (!mapping.length)
              return '<div class="cell-sub">还没有映射；点「添加」或先抓一页再「自动匹配」</div>';
            return mapping
              .map(
                (m) => `<div class="kv-row" data-map>
                  <input type="text" data-map-source list="source-list" value="${esc(
                    m.source || ''
                  )}" placeholder="JSON 键，如 itemId">
                  ${mapColumnHtml(m.column)}
                  <button class="btn xs danger" data-map-remove>${icon('trash', 13)}</button>
                </div>`
              )
              .join('');
          };

          // 按列名猜一个来源：日期类 → 业务日期，店铺 → 账号的店铺字段，等等
          // 按天抓取（分页方式=日期区间）时日期列默认用「取数日期」，保证逐日入库
          const guessColumnSource = (name) => {
            const n = (name || '').trim();
            if (!n) return '';
            // 日期列统一用「取数日期」：按天抓取时＝当天，其它模式＝运行当天，切换分页方式也不会写错
            if (/(statistic|statis|date|日期|业务日|统计日|时间|day)/i.test(n)) return 'var:date';
            if (/(shop|店铺|门店|商家|store)/i.test(n)) return 'account:shop_name';
            if (/(platform|平台)/i.test(n)) return 'var:platform_name';
            if (/(account|账号|账户)/i.test(n)) return 'var:account_name';
            if (/(pipeline|管道)/i.test(n)) return 'var:pipeline_name';
            return '';
          };

          // 字段映射的源字段候选：接口 JSON 键（首选）+ 已配置的提取字段（兼容只从提取里选的用法）
          const sourceChoices = () => Array.from(new Set(jsonKeys.concat(sourceColumns)));
          const datalists = () => `
            <datalist id="source-list">${sourceChoices().map((c) => `<option value="${esc(c)}"></option>`).join('')}</datalist>
            <datalist id="column-list">${tableColumns.map((c) => `<option value="${esc(c)}"></option>`).join('')}</datalist>`;

          /* ---------- 第 5 步：截图与备注 ---------- */
          let notes = [];
          const loadNotes = () => {
            if (!pipeline || !pipeline.id) {
              $('#nt-list', body).innerHTML = '<div class="cell-sub">新建任务请先保存，再添加截图与备注。</div>';
              return;
            }
            $('#nt-list', body).innerHTML = '<div class="cell-sub">加载中…</div>';
            api.get(`/api/pipelines/${pipeline.id}/notes`)
              .then((data) => { notes = (data && data.items) || []; renderNotes(); })
              .catch((err) => { $('#nt-list', body).innerHTML = `<div class="cell-sub">加载失败：${esc(err.message)}</div>`; });
          };
          const renderNotes = () => {
            const el = $('#nt-list', body);
            if (!el) return;
            if (!notes.length) {
              el.innerHTML = '<div class="cell-sub">暂无截图与备注。建议上传接口页面截图并备注页面路径/筛选条件，便于日后核对数据。</div>';
              return;
            }
            el.innerHTML = notes.map((n) => `
              <div class="card" style="margin-bottom:8px">
                <div class="card-body" style="display:flex;gap:12px;align-items:flex-start">
                  ${n.kind === 'image'
                    ? `<img data-note-img="${n.id}" src="" alt="加载中…" title="点击放大"
                            style="max-width:180px;max-height:120px;border:1px solid #ddd;border-radius:4px;cursor:zoom-in;flex-shrink:0">`
                    : `<span class="badge plain" style="flex-shrink:0">备注</span>`}
                  <div style="flex:1;min-width:0">
                    <div>${esc(n.content)}</div>
                    <div class="cell-sub" style="margin-top:4px">${esc(n.created_at || '')}</div>
                  </div>
                  <button class="btn xs danger" data-note-del="${n.id}">删除</button>
                </div>
              </div>`).join('');
            el.querySelectorAll('[data-note-img]').forEach((img) => {
              const nid = img.dataset.noteImg;
              loadNoteImg(pipeline.id, nid)
                .then((url) => {
                  img.src = url;
                  img.addEventListener('click', () => previewNoteImg(url, notes.find((x) => String(x.id) === nid)?.content));
                })
                .catch(() => { img.alt = '截图加载失败'; });
            });
            el.querySelectorAll('[data-note-del]').forEach((btn) =>
              btn.addEventListener('click', async () => {
                if (!confirm('删除这条截图/备注？')) return;
                try {
                  await api.del(`/api/pipelines/${pipeline.id}/notes/${btn.dataset.noteDel}`);
                  toast('已删除', 'success');
                  loadNotes();
                } catch (err) { toast(err.message, 'error'); }
              })
            );
          };
          const stepFive = () => `
            <div class="card"><div class="card-head"><h3>接口页面截图与备注</h3>
              <div class="actions"><span class="cell-sub">可上传多张截图，记录页面路径与核对要点</span></div></div>
              <div class="card-body">
                <div class="hint-bar">${icon('info')}<span>
                  截图建议包含：接口所在页面 URL、筛选条件（日期/店铺/状态）、页面上的汇总数字。
                  核对数据时可直接对照截图，避免时间长了忘记对应的页面和口径。
                </span></div>
                ${pipeline && pipeline.id ? `
                  <div class="row" style="gap:10px;align-items:center;flex-wrap:wrap;margin:10px 0">
                    <input type="file" id="nt-file" accept="image/*" multiple>
                    <input type="text" id="nt-text" placeholder="备注（如：取数页面 → 电商罗盘/直播明细，筛选昨日）" style="flex:1;min-width:260px">
                    <button class="btn sm primary" id="nt-add">添加</button>
                  </div>
                  <div id="nt-list"></div>` : '<div class="cell-sub">新建任务请先保存，再添加截图与备注。</div>'}
              </div></div>`;
          const bindNotesEvents = () => {
            const addBtn = $('#nt-add', body);
            if (!addBtn) return;
            addBtn.addEventListener('click', async () => {
              const text = ($('#nt-text', body).value || '').trim();
              const files = Array.from($('#nt-file', body).files || []);
              if (!text && !files.length) { toast('请填写备注或选择截图', 'warn'); return; }
              try {
                // 逐张上传；备注与每张截图一起提交
                for (const file of (files.length ? files : [null])) {
                  const fd = new FormData();
                  fd.append('content', text);
                  if (file) fd.append('file', file);
                  await api.upload(`/api/pipelines/${pipeline.id}/notes`, fd);
                }
                $('#nt-text', body).value = '';
                $('#nt-file', body).value = '';
                toast('已添加', 'success');
                loadNotes();
              } catch (err) { toast(err.message, 'error'); }
            });
          };

          /* ---------- 渲染 ---------- */
          const render = () => {
            // 自定义列的下拉要按当前账号动态生成：账号变了（或首次进入第 4 步）就重新拉一次
            if (step === 4 && acctFields.key !== (currentChosen()[0] || '') && !acctFields.loading)
              setTimeout(() => loadAccountFields(), 0);
            // 第 4 步自动读一次目标表列：自定义列的「列名」只能从表里已有的列中选
            if (step === 4) {
              const dbs = draft.config.db || {};
              const key = `${dbs.datasource_id || 0}|${dbs.table || ''}`;
              if (!tableColumns.length && dbs.datasource_id && dbs.table && tableColsTried !== key) {
                tableColsTried = key;
                api.get(
                  `/api/datasources/${dbs.datasource_id}/describe?table=${encodeURIComponent(dbs.table)}`
                )
                  .then((cols) => {
                    tableColumns = (cols || []).map((c) => c.name);
                  })
                  .catch(() => {})
                  .finally(() => render());
              }
            }
            $$('.tab', root).forEach((t) => t.classList.toggle('active', Number(t.dataset.step) === step));
            const head =
              step === 1
                ? `<div class="form-grid" style="margin-bottom:6px">
                     <div class="field"><label>管道名称 <span class="required">*</span></label>
                       <input type="text" id="f-name" value="${esc(draft.name || '')}" placeholder="例如：每日订单取数入仓"></div>
                     <div class="field"><label>分组</label>
                       <input type="text" id="f-category" value="${esc(draft.category || '')}"></div>
                     <div class="field full"><label>说明</label>
                       <input type="text" id="f-description" value="${esc(draft.description || '')}"></div>
                   </div>`
                : '';
            body.innerHTML =
              head +
              (step === 1 ? stepOne() : step === 2 ? stepTwo() : step === 3 ? stepThree()
                : step === 4 ? stepFour() : stepFive()) +
              datalists();
            bindStepEvents();
            if (step === 5) bindNotesEvents();
            $('#wz-state', root).textContent =
              step === 1
                ? '第 1 步：从哪里取数'
                : step === 2
                ? '第 2 步：取哪些字段、怎么翻页'
                : step === 3
                ? '第 3 步：是否需要 Python 加工'
                : step === 4
                ? '第 4 步：怎么写进数据库'
                : '第 5 步：记录接口来源页面与核对信息';
            if (step === 5) loadNotes();
          };

          const bindStepEvents = () => {
            // 粘贴 cURL / 原始请求 → 自动填方法、地址、请求体
            const pasteBtn = $('#paste-import', body);
            if (pasteBtn) pasteBtn.addEventListener('click', openPasteImport);

            // 数据来源切换：只显示当前来源的配置（浏览器来源仍要填接口地址 / 参数 / 分页）
            const sourceEl = $('#f-source', body);
            if (sourceEl)
              sourceEl.addEventListener('change', () => {
                $$('[data-source-pane]', body).forEach((pane) => {
                  const kind = pane.dataset.sourcePane;
                  pane.hidden = kind !== sourceEl.value && !(sourceEl.value === 'browser' && kind === 'http');
                });
              });

            // 账号多选：按钮打开选择弹窗；已选账号渲染成 chips
            const acctPick = $('#acct-pick', body);
            if (acctPick) acctPick.addEventListener('click', openAccountPicker);
            renderChosenAccounts();

            // 字段筛选行
            const keyAdd = $('#key-add', body);
            if (keyAdd)
              keyAdd.addEventListener('click', () => {
                const wrap = $('#key-rows', body);
                if (wrap.querySelector('.cell-sub')) wrap.innerHTML = '';
                wrap.appendChild(
                  node(`<div class="kv-row" data-key-row>
                    <input type="text" data-key-source placeholder="JSON 里的键 / 路径，如 list[labName=费用比例].labValue">
                    <input type="text" data-key-target placeholder="输出名称">
                    <button class="btn xs danger" data-key-remove>${icon('trash', 13)}</button>
                  </div>`)
                );
              });
            body.addEventListener('click', (ev) => {
              const rmAcct = ev.target.closest('[data-acct-remove]');
              if (rmAcct) {
                setChosen(currentChosen().filter((x) => x !== rmAcct.dataset.acctRemove));
                render();
                return;
              }
              const removeKey = ev.target.closest('[data-key-remove]');
              if (removeKey) removeRemove(removeKey, '[data-key-row]', '#key-rows');
              const removeMap = ev.target.closest('[data-map-remove]');
              if (removeMap) removeRemove(removeMap, '[data-map]', '#map-rows');
              const removeCol = ev.target.closest('[data-col-remove]');
              if (removeCol) removeRemove(removeCol, '[data-col]', '#col-rows');
            });
            // 自定义列：填列名时自动选中合适的来源（日期→业务日期、店铺→账号店铺字段…）。
            // 仅在值为空、或值是被自动带出来的时候更新，不会覆盖用户手选/手填的内容。
            if (!body.dataset.colInputBound) {
              body.dataset.colInputBound = '1';
              body.addEventListener('input', (ev) => {
                const valueEl = ev.target.closest('[data-col-value]');
                if (valueEl) return; // 固定文本由用户手填，不跟随列名
                const nameInput = ev.target.closest('[data-col-name]');
                if (!nameInput) return;
                const row = nameInput.closest('[data-col]');
                const valueInput = row ? $('[data-col-value]', row) : null;
                const select = row ? $('[data-col-source]', row) : null;
                if (!valueInput || !select) return;
                const autofilled = valueInput.dataset.autofilled === '1';
                const isText = select.value === 'text';
                if ((isText && valueInput.value.trim()) || (!isText && !autofilled)) return;
                const guess = guessColumnSource(nameInput.value);
                if (guess && guess !== select.value) {
                  select.value = guess;
                  valueInput.readOnly = true;
                  valueInput.value = templateOfSource(guess);
                  valueInput.dataset.autofilled = '1';
                  valueInput.placeholder = '';
                } else if (!guess && autofilled) {
                  select.value = 'text';
                  valueInput.readOnly = false;
                  valueInput.value = '';
                  delete valueInput.dataset.autofilled;
                  valueInput.placeholder = '固定文本，如 示例品牌';
                }
              });
              // 来源下拉：选账号数据 / 运行时参数 → 值自动填成 {{字段名}} 并锁定输入；
              // 选固定文本 → 解锁输入框让用户手填。
              body.addEventListener('change', (ev) => {
                const select = ev.target.closest('[data-col-source]');
                if (!select) return;
                const row = select.closest('[data-col]');
                const input = row ? $('[data-col-value]', row) : null;
                if (!input) return;
                if (select.value === 'text') {
                  input.readOnly = false;
                  input.value = '';
                  input.placeholder = '固定文本，如 示例品牌';
                  delete input.dataset.autofilled;
                  input.focus();
                } else {
                  input.readOnly = true;
                  input.value = templateOfSource(select.value);
                  input.dataset.autofilled = '1';
                  input.placeholder = '';
                }
              });
            }
            const keyCheckAll = $('#key-check-all', body);
            if (keyCheckAll)
              keyCheckAll.addEventListener('click', () => {
                $$('[data-key-check]', body).forEach((box) => {
                  box.checked = true;
                });
              });
            const keyCheckNone = $('#key-check-none', body);
            if (keyCheckNone)
              keyCheckNone.addEventListener('click', () => {
                $$('[data-key-check]', body).forEach((box) => {
                  box.checked = false;
                });
              });

            const example = $('#proc-example', body);
            if (example)
              example.addEventListener('click', () => {
                $('#f-process-code', body).value = meta.process_example || '';
              });

            // 控制台：运行当前处理代码（原始数据 = 「抓一页看看 JSON」抓到的数据）
            const procRun = $('#proc-run', body);
            if (procRun)
              procRun.addEventListener('click', async () => {
                const codeEl = $('#f-process-code', body);
                const code = codeEl ? codeEl.value : '';
                const consoleEl = $('#proc-console', body);
                const out = $('#proc-run-result', body);
                const stateEl = $('#proc-console-state', body);
                const rows = previewRawRows();
                if (!code.trim()) {
                  toast('处理代码为空', 'warn');
                  return;
                }
                if (!rows.length) {
                  toast('还没有原始数据：请先点「抓一页看看 JSON」抓取一批数据', 'warn', 6000);
                  return;
                }
                if (consoleEl) consoleEl.textContent = '> 运行中…';
                if (out) out.innerHTML = '';
                procRun.disabled = true;
                try {
                  const config = readForm();
                  const data = await api.post('/api/pipelines/process-preview', {
                    code,
                    rows,
                    columns: procColumns(),
                    context: {
                      url: ((config.request || {}).url) || '',
                      account: ((config.request || {}).account) || '',
                      page: 1,
                    },
                  });
                  const lines = [];
                  (data.logs || []).forEach((l) => lines.push(String(l)));
                  if (data.error) lines.push('✗ ' + data.error);
                  else
                    lines.push(
                      '✓ 运行完成：输入 ' + (data.count_in || 0) + ' 条 → 输出 ' + (data.count_out || 0) + ' 条'
                    );
                  if (consoleEl) consoleEl.textContent = lines.length ? lines.join('\n') : '（无输出）';
                  if (stateEl) stateEl.textContent = '输出 ' + (data.count_out || 0) + ' 条';
                  if (out) out.innerHTML = renderProcResult(data);
                } catch (err) {
                  if (consoleEl) consoleEl.textContent = '✗ ' + err.message;
                } finally {
                  procRun.disabled = false;
                }
              });

            const colAdd = $('#col-add', body);
            if (colAdd)
              colAdd.addEventListener('click', () => {
                const wrap = $('#col-rows', body);
                // 只移除「还没有自定义列」的占位提示；以前用 .cell-sub 判断会误伤已有行（行内也有 .cell-sub）
                const empty = wrap.querySelector('[data-col-empty]');
                if (empty) empty.remove();
                const row = node(colRowHtml({ name: '', source: 'text', value: '' }));
                wrap.appendChild(row);
                const nameInput = $('[data-col-name]', row);
                if (nameInput) nameInput.focus();
                row.scrollIntoView({ block: 'nearest' });
              });

            const mapAdd = $('#map-add', body);
            if (mapAdd)
              mapAdd.addEventListener('click', () => {
                const wrap = $('#map-rows', body);
                if (wrap.querySelector('.cell-sub')) wrap.innerHTML = '';
                wrap.appendChild(
                  node(`<div class="kv-row" data-map>
                    <input type="text" data-map-source list="source-list" placeholder="JSON 键，如 itemId">
                    ${mapColumnHtml('')}
                    <button class="btn xs danger" data-map-remove>${icon('trash', 13)}</button>
                  </div>`)
                );
              });
            const mapAuto = $('#map-auto', body);
            if (mapAuto)
              mapAuto.addEventListener('click', async () => {
                const wrap = $('#map-rows', body);
                // 人工确认过的行原样保留，只给还没映射的列补建议
                //（否则点一次「自动匹配」就会把 itemId→itemcode 这种人工映射冲掉）
                const current = $$('[data-map]', wrap).map((row) => ({
                  source: $('[data-map-source]', row)?.value.trim() || '',
                  column: $('[data-map-column]', row)?.value.trim() || '',
                }));
                const usedColumns = new Set(current.map((r) => r.column).filter(Boolean));
                const rest = tableColumns.filter((c) => !usedColumns.has(c));
                if (!rest.length) {
                  toast(tableColumns.length ? '所有列都已映射' : '请先点「读取列」', 'warn');
                  return;
                }
                const result = await api.post('/api/pipelines/suggest-mapping', {
                  sources: sourceChoices(),
                  columns: rest,
                });
                const extra = (result.mapping || []).filter((m) => m.column && !usedColumns.has(m.column));
                if (wrap.querySelector('.cell-sub')) wrap.innerHTML = '';
                wrap.innerHTML = mapRowsHtml(current.concat(extra));
                toast(`补充了 ${extra.length} 条映射建议（已有映射未改动）`, 'success');
              });
            const dbCols = $('#db-columns', body);
            if (dbCols)
              dbCols.addEventListener('click', async () => {
                const datasourceId = Number($('#f-datasource', body).value || 0);
                const table = $('#f-table', body).value.trim();
                if (!datasourceId || !table) {
                  toast('请先选择数据源并填写表名', 'warn');
                  return;
                }
                try {
                  const result = await api.get(
                    `/api/datasources/${datasourceId}/describe?table=${encodeURIComponent(table)}`
                  );
                  tableColumns = result.map((c) => c.name);
                  toast(`读取到 ${tableColumns.length} 个列`, 'success');
                  render();
                } catch (err) {
                  toast(err.message, 'error');
                }
              });
            const sqlBtn = $('#sql-preview-btn', body);
            if (sqlBtn)
              sqlBtn.addEventListener('click', async () => {
                const config = readForm();
                const result = await api.post('/api/pipelines/preview-sql', { config });
                $('#sql-preview', body).textContent = result.sql || result.message || '（无）';
              });
          };

          const removeRemove = (btn, rowSel, wrapSel) => {
            btn.closest(rowSel).remove();
            const wrap = $(wrapSel, body);
            if (!wrap || wrap.children.length) return;
            wrap.innerHTML =
              wrapSel === '#col-rows'
                ? '<div class="cell-sub" data-col-empty>还没有自定义列；点「添加列」补业务日期 / 店铺名称等</div>'
                : '<div class="cell-sub">还没有内容</div>';
          };

          /* ---------- 预览 ---------- */
          const doPreview = async () => {
            const config = readForm();
            if (!config.request.url) {
              toast('请先填写接口地址', 'warn');
              return;
            }
            const btn = $('#wz-preview', root);
            btn.disabled = true;
            btn.textContent = '抓取中…';
            try {
              const data = await api.post('/api/pipelines/preview', {
                config,
                pipeline_id: pipeline ? pipeline.id : null,
                wait_seconds: 180,
              });
              previewData = data;
              // 合并而非替换：保留之前已识别/已配置的字段，只补上新识别出来的，
              // 这样「增加新字段」不会把原先勾选的配置清空
              const incoming = data.source_columns || [];
              const sampleColumns = (data.sample_rows || {}).columns || [];
              const fromSample = sampleColumns.length && !incoming.length ? sampleColumns : incoming;
              const keep = new Set(
                sourceColumns.concat((draft.config.extract.keys || []).map((k) => k.source))
              );
              fromSample.forEach((c) => keep.add(c));
              sourceColumns = Array.from(keep);
              // 接口 JSON 键：字段映射的源字段下拉直接用它（不用先加到「提取字段」）
              const incomingJson = data.json_keys || (data.pipeline_result || {})['JSON键'] || [];
              if (incomingJson.length) jsonKeys = Array.from(new Set(jsonKeys.concat(incomingJson)));
              // 把已识别字段持久化进 config，下次打开（编辑）无需重新抓一页也能还原勾选列表
              draft.config.extract = draft.config.extract || {};
              draft.config.extract._source_columns = sourceColumns.slice();
              if (jsonKeys.length) draft.config.extract._json_keys = jsonKeys.slice();
              const table = draft.config.db || {};
              if (table.datasource_id && table.table && !tableColumns.length) {
                try {
                  const cols = await api.get(
                    `/api/datasources/${table.datasource_id}/describe?table=${encodeURIComponent(table.table)}`
                  );
                  tableColumns = cols.map((c) => c.name);
                } catch (e) {
                  /* 忽略 */
                }
              }
              showPreviewResult(data, `接口预览：${draft.name || config.request.url}`);
              render();
            } catch (err) {
              toast(err.message, 'error', 6000);
            } finally {
              btn.disabled = false;
              btn.innerHTML = `${icon('search', 14)} 抓一页看看 JSON`;
            }
          };

          /* ---------- 事件绑定 ---------- */
          $$('.tab', root).forEach((tab) =>
            tab.addEventListener('click', () => {
              readForm();
              step = Number(tab.dataset.step);
              render();
            })
          );
          $('#wz-preview', root).addEventListener('click', doPreview);
          $('#wz-save', root).addEventListener('click', async () => {
            const saved = await save();
            if (saved) close();
          });

          render();
          loadAccountFields();   // 提前拉一次，进第 4 步时下拉已经是满的
        },
      });
      return modal;
    }

    await load();
    if (args && args[0] === 'new') openEditor(null, null);
    return null;
  },
};
