/* 任务记录：日志、结果、取消、重跑、重发通知 */
import { api, canEdit, download, qs } from '../api.js';
import {
  $,
  CHANNEL_TEXT,
  channelBadge,
  confirmBox,
  copyText,
  esc,
  fmtDuration,
  fmtTime,
  formatLog,
  icon,
  isFallbackRun,
  isManualRun,
  kindBadge,
  KIND_TEXT,
  loginChainText,
  loginChannel,
  tableHtml,
  jsonPretty,
  openModal,
  progressBar,
  statusBadge,
  toast,
  TRIGGER_TEXT,
} from '../ui.js';

const KIND_OPTIONS = [
  { value: '', label: '全部类型' },
  { value: 'run', label: '业务运行' },
  { value: 'pipeline', label: '接口取数' },
  { value: 'login', label: '登录任务' },
  { value: 'check', label: '登录态检测' },
];

const STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'running', label: '执行中' },
  { value: 'queued', label: '排队中' },
  { value: 'success', label: '成功' },
  { value: 'warning', label: '抓取不完整' },
  { value: 'failed', label: '失败' },
  { value: 'timeout', label: '超时' },
  { value: 'canceled', label: '已取消' },
];

function resultSummary(run) {
  if (run.error) return `<span style="color:var(--danger)">${esc(String(run.error).split('\n').pop().slice(0, 60))}</span>`;
  if (run.result === null || run.result === undefined) return '<span class="cell-sub">-</span>';
  const text = typeof run.result === 'object' ? jsonPretty(run.result) : String(run.result);
  return `<span class="cell-sub mono">${esc(text.replace(/\s+/g, ' ').slice(0, 70))}</span>`;
}

export default {
  title: '任务记录',
  async render(container, args, ctx) {
    let scripts = [];
    let state = {
      status: '',
      kind: '',
      script_id: '',
      pipeline_id: '',
      trigger_type: '',
      keyword: '',
      page: 1,
      page_size: 10,
    };
    let currentList = [];

    async function openDetail(runId, autoplay = true) {
      let run = await api.get('/api/runs/' + runId);
      let offset = run.logs ? run.logs.offset : 0;
      let timer = null;

      const modal = openModal({
        title: `任务 #${run.id} · ${run.kind === 'pipeline' && run.pipeline_name ? run.pipeline_name : run.script_name}`,
        width: 'xwide',
        body: `
          ${
            run.kind === 'login'
              ? `<div class="hint-bar ${run.result && run.result.need_manual ? 'danger' : 'warn'}" style="margin-bottom:10px">${icon('key')}<span>
                  本任务通过「${esc(CHANNEL_TEXT[loginChannel(run)] || loginChannel(run))}」通道获取 Cookie${
                    isFallbackRun(run)
                      ? `（上一通道失败后自动降级发起：${esc(
                          ((run.params || {})._login_chain || {}).origin || ''
                        )}）`
                      : ''
                  }；完整链路：${esc(loginChainText(run))}${
                    ((run.params || {})._login_chain || {}).note
                      ? `。${esc(((run.params || {})._login_chain || {}).note)}`
                      : ''
                  }。
                  ${
                    isManualRun(run) || (run.result && run.result.need_manual)
                      ? run.result && run.result.need_manual
                        ? '人工登录未完成：请到运行该任务的机器上完成浏览器窗口中的登录（滑块 / 验证码 / 扫码），完成后可点「重跑」重新发起。'
                        : '浏览器窗口已弹出：请人工完成登录，平台会自动检测并抓取 Cookie。'
                      : '登录器会按「登录步骤」逐个动作执行，可在下方日志里逐步查看。'
                  }
                </span></div>`
              : ''
          }
          <div class="row" style="margin-bottom:12px">
            <span id="d-status">${statusBadge(run.status)}</span>
            <span id="d-progress" style="flex:1;max-width:220px">${progressBar(run.progress)}</span>
            <span class="badge plain" id="d-duration">${esc(fmtDuration(run.duration_ms))}</span>
            <div class="spacer"></div>
            <button class="btn sm" id="d-download">${icon('download', 14)} 下载日志</button>
            ${run.pipeline_id ? `<button class="btn sm" id="d-export-result">${icon('download', 14)} 导出结果Excel</button>` : ''}
            <button class="btn sm" id="d-notify">${icon('bell', 14)} 重发通知</button>
            <button class="btn sm" id="d-retry">${icon('refresh', 14)} 重跑</button>
            <button class="btn sm danger" id="d-cancel">${icon('stop', 14)} 取消</button>
          </div>
          <div class="tabs">
            <div class="tab active" data-tab="log">执行日志</div>
            <div class="tab" data-tab="result">返回结果</div>
            <div class="tab" data-tab="info">任务信息</div>
          </div>
          <div id="d-body"></div>`,
        footer: `<button class="btn" data-close>关闭</button>`,
        onMount({ root, close }) {
          const body = $('#d-body', root);
          let tab = 'log';
          let text = (run.logs && run.logs.text) || '';

          const renderTab = () => {
            if (tab === 'log') {
              body.innerHTML = `<div class="log-view" id="log-view">${esc(formatLog(text)) || '<span class="cell-sub">暂无日志输出…</span>'}</div>
                <div class="row" style="margin-top:10px">
                  <label class="checkline" style="margin:0"><input type="checkbox" id="auto-scroll" checked> 自动滚动</label>
                  <label class="checkline" style="margin:0"><input type="checkbox" id="auto-poll" checked> 实时刷新</label>
                  <div class="spacer"></div>
                  <span class="cell-sub" id="log-size">${text.length} 字符</span>
                </div>`;
              const view = $('#log-view', body);
              view.scrollTop = view.scrollHeight;
              $('#auto-poll', body).addEventListener('change', (ev) => {
                if (ev.target.checked) startPoll();
                else stopPoll();
              });
            } else if (tab === 'result') {
            const payload = run.result;
            const files = (payload && !Array.isArray(payload) && payload.files) || [];
            const core = payload && !Array.isArray(payload) && 'result' in payload ? payload.result : payload;
            body.innerHTML =
              (core === null || core === undefined) && !files.length
                ? `<div class="empty">该任务没有返回结构化结果<br/><span class="cell-sub">脚本中调用 sp_sdk.result(...) 即可回传结果</span></div>`
                : `${
                    files.length
                      ? `<div class="hint-bar">${icon('info')}<span>任务产出的附件（登录失败截图、报表等）：${files
                          .map(
                            (f) =>
                              `<a href="#" data-file="${esc(f.path || f.name)}">${esc(f.name)}（${Math.round(
                                (f.size || 0) / 1024
                              )} KB）</a>`
                          )
                          .join(' · ')}</span></div>`
                      : ''
                  }
                   ${
                     core && core.预览 && core.预览.columns && core.预览.columns.length
                       ? `<div class="row" style="margin-bottom:8px">
                            <span class="badge plain">二维表：${core.预览.columns.length} 列 / ${core.预览.total ?? 0} 行</span>
                            <span class="badge plain">抓取 ${core.抓取条数 ?? core.提取条数 ?? 0} 条</span>
                            ${
                              core.入库成功 !== undefined
                                ? `<span class="badge success">入库 ${core.入库成功} 行</span>`
                                : ''
                            }
                            ${core.入库失败 ? `<span class="badge failed">失败 ${core.入库失败} 行</span>` : ''}
                            <div class="spacer"></div>
                          </div>
                          ${tableHtml(core.预览.columns, core.预览.rows, 320)}`
                       : ''
                   }
                   <pre class="code" style="max-height:420px;margin-top:10px">${esc(jsonPretty(core))}</pre>
                   <div class="row" style="margin-top:10px">
                     <button class="btn sm" id="r-copy">${icon('copy', 14)} 复制结果</button>
                   </div>`;
            const copyBtn = $('#r-copy', body);
            if (copyBtn) copyBtn.addEventListener('click', () => copyText(jsonPretty(core)));
            body.querySelectorAll('[data-file]').forEach((link) =>
              link.addEventListener('click', (ev) => {
                ev.preventDefault();
                download(`/api/runs/${run.id}/artifacts/${encodeURIComponent(link.dataset.file)}`, link.dataset.file);
              })
            );
            } else {
              body.innerHTML = `<dl class="desc">
                  <dt>任务编号</dt><dd class="mono">#${run.id}</dd>
                  <dt>脚本</dt><dd>${esc(run.script_name)}（${esc(run.script_code)} v${run.script_version}）</dd>
                  <dt>触发方式</dt><dd>${esc(TRIGGER_TEXT[run.trigger_type] || run.trigger_type)} · ${esc(run.triggered_by || '-')}</dd>
                  ${
                    run.kind === 'login'
                      ? `<dt>登录通道</dt><dd>${channelBadge(run)}
                          <span class="cell-sub">${esc(loginChainText(run))}</span></dd>`
                      : ''
                  }
                  <dt>执行节点</dt><dd>${esc(run.worker_name || '-')}</dd>
                  <dt>排队时间</dt><dd class="mono">${fmtTime(run.queued_at)}</dd>
                  <dt>开始时间</dt><dd class="mono">${fmtTime(run.started_at)}</dd>
                  <dt>结束时间</dt><dd class="mono">${fmtTime(run.finished_at)}</dd>
                  <dt>耗时</dt><dd>${esc(fmtDuration(run.duration_ms))}</dd>
                  <dt>退出码</dt><dd class="mono">${run.exit_code === null || run.exit_code === undefined ? '-' : run.exit_code}</dd>
                  <dt>批任务号</dt><dd class="mono">${esc(run.batch_id || '-')}</dd>
                  <dt>调用参数</dt><dd><pre class="code" style="max-height:220px">${esc(jsonPretty(run.params || {}))}</pre></dd>
                  ${run.error ? `<dt>错误信息</dt><dd><pre class="code" style="color:var(--danger)">${esc(run.error)}</pre></dd>` : ''}
                </dl>`;
            }
          };

          async function poll() {
            try {
              const data = await api.get(`/api/runs/${run.id}/logs?offset=${offset}`);
              if (data.text) {
                text += data.text;
                offset = data.offset;
                if (tab === 'log') {
                  const view = $('#log-view', body);
                  if (view) {
                    const auto = $('#auto-scroll', body);
                    const nearBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 60;
                    view.textContent = formatLog(text);
                    if (!auto || (auto.checked && nearBottom)) view.scrollTop = view.scrollHeight;
                    $('#log-size', body).textContent = text.length + ' 字符';
                  }
                }
              }
              if (data.status !== run.status || data.progress !== run.progress) {
                run.status = data.status;
                run.progress = data.progress;
                $('#d-status', root).innerHTML = statusBadge(run.status);
                $('#d-progress', root).innerHTML = progressBar(run.progress);
                if (!['queued', 'running'].includes(run.status)) {
                  stopPoll();
                  const fresh = await api.get('/api/runs/' + run.id);
                  run = fresh;
                  renderTab();
                }
              }
            } catch (e) {
              /* 忽略瞬时错误 */
            }
          }

          function startPoll() {
            stopPoll();
            if (['queued', 'running'].includes(run.status)) timer = setInterval(poll, 1500);
          }
          function stopPoll() {
            if (timer) clearInterval(timer);
            timer = null;
          }

          body.parentElement.addEventListener('click', (ev) => {
            const t = ev.target.closest('.tab');
            if (!t) return;
            tab = t.dataset.tab;
            renderTab();
          });

          $('#d-download', root).addEventListener('click', () => download(`/api/runs/${run.id}/log/download`, `run_${run.id}.log`));
          const exportBtn = $('#d-export-result', root);
          if (exportBtn)
            exportBtn.addEventListener('click', async () => {
              try {
                await download(`/api/export/result-by-run?run_id=${run.id}`, `run_${run.id}_结果.xlsx`);
                toast('结果已按字典表中文字段导出', 'success');
              } catch (e) {
                toast(String(e && e.message ? e.message : e), 'warn');
              }
            });
          $('#d-retry', root).addEventListener('click', async () => {
            const created = await api.post(`/api/runs/${run.id}/retry`);
            toast(`已创建重跑任务 #${created.id}`, 'success');
            close();
            load();
          });
          $('#d-notify', root).addEventListener('click', async () => {
            try {
              const data = await api.post(`/api/runs/${run.id}/notify`);
              if (!data.results.length) toast('没有匹配的通知规则', 'warn');
              else {
                const failed = data.results.filter((r) => !r.ok);
                toast(
                  failed.length ? `${data.results.length} 个通道，${failed.length} 个失败：${failed[0].message}` : '通知已发送',
                  failed.length ? 'error' : 'success'
                );
              }
            } catch (err) {
              toast(err.message, 'error');
            }
          });
          $('#d-cancel', root).addEventListener('click', async () => {
            const ok = await confirmBox('确定取消该任务？正在执行的进程会被强制结束。', { danger: true, okText: '取消任务' });
            if (!ok) return;
            await api.post(`/api/runs/${run.id}/cancel`);
            toast('已取消', 'success');
            poll();
          });
          root.addEventListener('click', (ev) => {
            if (ev.target.closest('[data-close]')) stopPoll();
          });

          renderTab();
          if (autoplay) startPoll();
        },
      });
      void modal;
    }

    async function load() {
      const [data, scriptList] = await Promise.all([
        api.get('/api/runs' + qs(state)),
        api.get('/api/scripts' + qs({ page_size: 200 })),
      ]);
      scripts = scriptList.items || [];
      const items = data.items || [];
      currentList = items;
      const editable = canEdit();
      const totalPages = Math.max(1, Math.ceil(data.total / state.page_size));

      container.innerHTML = `
        <div class="toolbar">
          <input type="text" class="search" id="f-keyword" placeholder="搜索脚本名 / 触发人" value="${esc(state.keyword)}">
          <select id="f-status">${STATUS_OPTIONS.map(
            (o) => `<option value="${o.value}" ${state.status === o.value ? 'selected' : ''}>${o.label}</option>`
          ).join('')}</select>
          <select id="f-kind">${KIND_OPTIONS.map(
            (o) => `<option value="${o.value}" ${state.kind === o.value ? 'selected' : ''}>${o.label}</option>`
          ).join('')}</select>
          <select id="f-script">
            <option value="">全部脚本</option>
            ${scripts
              .map((s) => `<option value="${s.id}" ${String(state.script_id) === String(s.id) ? 'selected' : ''}>${esc(s.name)}</option>`)
              .join('')}
          </select>
          <select id="f-trigger">
            <option value="">全部触发方式</option>
            ${Object.entries(TRIGGER_TEXT)
              .map(([k, v]) => `<option value="${k}" ${state.trigger_type === k ? 'selected' : ''}>${v}</option>`)
              .join('')}
          </select>
          <button class="btn" id="btn-search">${icon('search', 14)} 查询</button>
          <button class="btn" id="btn-clear">重置</button>
          ${
            state.pipeline_id
              ? `<span class="badge plain primary">仅看取数管道 #${esc(state.pipeline_id)}</span>`
              : ''
          }
          <div class="spacer"></div>
          <button class="btn" id="btn-refresh">${icon('refresh', 15)} 刷新</button>
          <button class="btn danger" id="btn-cleanup" ${editable ? '' : 'disabled'}>清理历史</button>
        </div>

        <div class="card">
          <div class="card-body tight">
            <div class="table-wrap">
              <table class="tbl">
                <thead><tr>
                  <th style="width:80px">编号</th><th style="width:92px">类型</th><th>任务</th><th>状态</th><th>结果摘要</th>
                  <th>触发</th><th>节点</th><th>耗时</th><th>开始时间</th><th style="width:210px">操作</th>
                </tr></thead>
                <tbody>
                  ${
                    items.length
                      ? items
                          .map(
                            (r) => `<tr>
                      <td class="mono">#${r.id}</td>
                      <td>${kindBadge(r.kind)}</td>
                      <td><div class="cell-main">${esc(r.kind === 'pipeline' && r.pipeline_name ? r.pipeline_name : r.script_name)}</div>
                          <div class="cell-sub">${
                            r.kind === 'run'
                              ? esc(r.script_code) + ' v' + r.script_version
                              : r.kind === 'pipeline'
                              ? '取数管道' + (r.trigger_type === 'preview' ? ' · 预览/试运行' : '')
                              : esc(r.platform_name || '') +
                                (r.credential_name ? ' · ' + esc(r.credential_name) : '')
                          }</div>
                          ${
                            r.kind === 'login'
                              ? `<div class="cell-sub">${channelBadge(r)}${
                                  isFallbackRun(r) ? ' <span class="badge plain queued">失败自动降级</span>' : ''
                                }</div>`
                              : ''
                          }</td>
                      <td>${statusBadge(r.status)}${
                              ['running', 'queued'].includes(r.status)
                                ? `<div class="cell-sub" style="margin-top:5px;min-width:80px">${progressBar(r.progress)}</div>`
                                : ''
                            }</td>
                      <td class="ellipsis">${resultSummary(r)}</td>
                      <td>${esc(TRIGGER_TEXT[r.trigger_type] || r.trigger_type)}
                          <div class="cell-sub">${esc(r.triggered_by || '-')}</div></td>
                      <td>${esc(r.worker_name || '-')}</td>
                      <td class="mono">${esc(fmtDuration(r.duration_ms))}</td>
                      <td class="mono">${fmtTime(r.started_at || r.queued_at)}</td>
                      <td>
                        <button class="btn xs" data-log="${r.id}">${icon('terminal', 13)} 日志</button>
                        <button class="btn xs" data-retry="${r.id}" ${editable ? '' : 'disabled'}>${icon('refresh', 13)} 重跑</button>
                        ${
                          ['queued', 'running'].includes(r.status)
                            ? `<button class="btn xs danger" data-cancel="${r.id}">取消</button>`
                            : `<button class="btn xs danger" data-del="${r.id}" ${editable ? '' : 'disabled'}>${icon('trash', 13)}</button>`
                        }
                      </td>
                    </tr>`
                          )
                          .join('')
                      : `<tr><td colspan="10"><div class="empty">没有符合条件的任务记录</div></td></tr>`
                  }
                </tbody>
              </table>
            </div>
            <div class="pager">
              <span>共 ${data.total} 条，第 ${state.page} / ${totalPages} 页</span>
              <div class="pages">
                <button class="btn sm" id="prev" ${state.page <= 1 ? 'disabled' : ''}>上一页</button>
                <button class="btn sm" id="next" ${state.page >= totalPages ? 'disabled' : ''}>下一页</button>
              </div>
            </div>
          </div>
        </div>`;

      ctx.setSubtitle(`共 ${data.total} 条记录 · 执行中 ${items.filter((r) => r.status === 'running').length} 个`);

      $('#btn-search', container).addEventListener('click', () => {
        state = {
          ...state,
          keyword: $('#f-keyword', container).value.trim(),
          status: $('#f-status', container).value,
          kind: $('#f-kind', container).value,
          script_id: $('#f-script', container).value,
          trigger_type: $('#f-trigger', container).value,
          page: 1,
        };
        load();
      });
      $('#f-keyword', container).addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') $('#btn-search', container).click();
      });
      $('#btn-clear', container).addEventListener('click', () => {
        state = {
          status: '',
          kind: '',
          script_id: '',
          pipeline_id: '',
          trigger_type: '',
          keyword: '',
          page: 1,
          page_size: 10,
        };
        load();
      });
      $('#btn-refresh', container).addEventListener('click', load);
      $('#prev', container).addEventListener('click', () => {
        state.page = Math.max(1, state.page - 1);
        load();
      });
      $('#next', container).addEventListener('click', () => {
        state.page += 1;
        load();
      });
      $('#btn-cleanup', container).addEventListener('click', () => {
        openModal({
          title: '清理历史任务记录',
          width: 'slim',
          body: `<div class="field"><label>清理多少天前的记录</label><input type="number" id="c-days" value="30"></div>
                 <div class="help">只清理已结束的任务，执行中与排队中的任务不受影响。</div>`,
          footer: `<button class="btn" data-close>取消</button><button class="btn danger" id="c-ok">开始清理</button>`,
          onMount({ root, close }) {
            $('#c-ok', root).addEventListener('click', async () => {
              const result = await api.post('/api/runs/cleanup', { days: Number($('#c-days', root).value) || 30 });
              close();
              toast(`已清理 ${result.deleted} 条记录`, 'success');
              load();
            });
          },
        });
      });

      container.querySelectorAll('[data-log]').forEach((btn) =>
        btn.addEventListener('click', () => openDetail(Number(btn.dataset.log)))
      );
      container.querySelectorAll('[data-retry]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          try {
            const created = await api.post(`/api/runs/${btn.dataset.retry}/retry`);
            toast(`已创建重跑任务 #${created.id}`, 'success');
            state.page = 1;
            load();
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
      container.querySelectorAll('[data-cancel]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const ok = await confirmBox('确定取消该任务？', { danger: true, okText: '取消任务' });
          if (!ok) return;
          await api.post(`/api/runs/${btn.dataset.cancel}/cancel`);
          toast('已取消', 'success');
          load();
        })
      );
      container.querySelectorAll('[data-del]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const ok = await confirmBox('删除该任务记录及其日志？', { danger: true, okText: '删除' });
          if (!ok) return;
          await api.del('/api/runs/' + btn.dataset.del);
          toast('已删除', 'success');
          load();
        })
      );
    }

    if (args && args[0] === 'pipeline' && args[1]) {
      // 从「接口取数」页跳转过来：只看该管道的执行记录
      state.pipeline_id = args[1];
      state.kind = 'pipeline';
    }
    await load();
    if (args && args[0] && args[0] !== 'pipeline') openDetail(Number(args[0]));

    const timer = setInterval(() => {
      const hasActive = currentList.some((r) => ['queued', 'running'].includes(r.status));
      if (hasActive && !document.querySelector('.modal-mask')) load();
    }, 6000);
    return () => clearInterval(timer);
  },
};
