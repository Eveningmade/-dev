/* 运行看板：任务 × 店铺 × 日期 一眼看清哪天跑了、哪天失败了 */
import { api, canEdit } from '../api.js';
import { $, $$, confirmBox, esc, icon, openModal, toast } from '../ui.js';

const STATUS_TEXT = {
  '': '未运行',
  success: '成功',
  partial: '部分成功',
  failed: '失败',
  login: '需登录',
  no_data: '入库为空',
  running: '运行中',
  queued: '排队中',
  canceled: '已取消',
};

const STATUS_MARK = { success: '✔', partial: '!', failed: '✕', login: '⚿', no_data: '∅', running: '…', canceled: '–' };

const TRIGGER_TEXT = { manual: '手动', schedule: '定时', retry: '重跑', api: '接口', auto: '自动' };

// 任务结果（兼容 result / result.result 包装）
const runResult = (info) => {
  let res = info && info.result;
  if (res && typeof res === 'object' && res.result && typeof res.result === 'object') res = res.result;
  return res && typeof res === 'object' ? res : {};
};

export default {
  title: '运行看板',
  async render(container, args, ctx) {
    const state = {
      days: 14,
      months: 24,
      platform: '',
      expanded: new Set(), // 展开的店铺列表：默认全部收起
      // 按天 / 按月两张表各自分页：默认每页 10 条，避免任务多时页面卡死
      pageDay: 1,
      pageMonth: 1,
      pageSize: 10,
    };
    let data = null;
    let loading = false;
    let drawer = null; // { runId, offset, timer, status }
    let cleanup = null;

    const dot = (status) => `<i class="dot ${status ? 'dot-' + status : 'dot-empty'}"></i>`;

    const statusBadge = (status) =>
      `<span class="board-badge"><i class="dot ${status ? 'dot-' + status : 'dot-empty'}"></i>${
        STATUS_TEXT[status] || '未运行'
      }</span>`;

    const cellHtml = (status, title, attrs, recovered) => {
      const cls = status ? `dot-${status}` : 'dot-empty';
      // 失败后重跑成功：仍是绿色，但用 ↻ 标出来「这份数据是补回来的」
      const mark = recovered ? '↻' : STATUS_MARK[status] || '';
      const tip = recovered ? `${title || ''}\n失败 ${recovered} 次后重试成功，数据已补齐` : title || '';
      return `<td class="board-cell" ${attrs || ''} title="${esc(tip)}">
        <i class="dot ${cls}${recovered ? ' dot-recovered' : ''}">${mark ? `<em>${mark}</em>` : ''}</i>
      </td>`;
    };

    // 任务的统计口径：按月任务用月份列，其余用日期列
    const isMonthly = (group) => group.mode === 'month';
    const colsOf = (group) => (isMonthly(group) ? data.months || [] : data.days || []);
    const keyOf = (group, col) => (isMonthly(group) ? col.month : col.date);

    // 该任务在窗口内「一个店铺都没有记录」的格子（补录用）
    const missingKeys = (group) => {
      const found = new Set();
      (group.accounts || []).forEach((row) => {
        Object.entries(row.cells || {}).forEach(([key, cell]) => {
          if (!cell.status || cell.status === 'no_data') found.add(key);
        });
      });
      return colsOf(group)
        .map((col) => keyOf(group, col))
        .filter((key) => found.has(key))
        .sort();
    };

    const groupRow = (group) => {
      const monthly = isMonthly(group);
      const accounts = group.accounts || [];
      const cols = colsOf(group);
      const open = state.expanded.has(String(group.pipeline_id));
      const missing = missingKeys(group);
      const badge = group.scheduled
        ? `<span class="badge success">已定时</span>`
        : group.enabled
        ? `<span class="badge">不定时</span>`
        : `<span class="badge">已停用</span>`;
      return `
        <tr class="board-group" data-group="${group.pipeline_id}">
          <td class="board-task">
            <div class="row" style="gap:6px;align-items:flex-start">
              <span class="board-caret ${open ? 'open' : ''}" data-toggle="${group.pipeline_id}"
                    title="${open ? '收起店铺' : '展开店铺'}">▸</span>
              <div style="min-width:0">
                <a href="#/runs/pipeline/${group.pipeline_id}" data-group-link="${group.pipeline_id}"
                   class="cell-main" style="color:inherit">${esc(group.name)}</a>
                <div class="cell-sub">${esc(group.platform || '未配平台')} · ${badge}
                  ${accounts.length ? ` · ${accounts.length} 个店铺` : ''}
                  ${
                    canEdit() && missing.length
                      ? `<button class="btn xs board-backfill" data-backfill-task="${group.pipeline_id}"
                                 title="${
                                   monthly
                                     ? '按缺失月份补录，整月抓取一次'
                                     : '按缺失日期补录，业务日期用缺失那天'
                                 }">补录缺失 ${missing.length} ${monthly ? '个月' : '天'}</button>`
                      : ''
                  }</div>
              </div>
            </div>
          </td>
          ${cols
            .map((col) => {
              const key = keyOf(group, col);
              return cellHtml(
                group.day_status[key],
                `${group.name} ${key}`,
                `data-group-cell="${group.pipeline_id}"`
              );
            })
            .join('')}
          <td class="board-rate"><b>${group.rate}%</b>
            <div class="cell-sub">${group.ok_days}/${cols.length} ${monthly ? '个月' : '天'}</div></td>
        </tr>
        ${accounts
          .map(
            (row) => `<tr class="board-account" data-owner="${group.pipeline_id}"
                          style="${open ? '' : 'display:none'}">
              <td class="board-task" title="${esc(row.account)}">
                <span class="cell-sub board-account-name">${esc(row.account)}</span>
              </td>
              ${cols
                .map((col) => {
                  const key = keyOf(group, col);
                  const cell = row.cells[key] || {};
                  const countText = cell.count > 1 ? `（${monthly ? '当月' : '当天'} ${cell.count} 次）` : '';
                  const detail = cell.error ? '｜' + cell.error : '';
                  const text = `${row.account} ${key}：${STATUS_TEXT[cell.status] || ''}${countText}${detail}`;
                  return cellHtml(
                    cell.status,
                    text,
                    `data-pid="${group.pipeline_id}" data-account="${esc(row.account)}" data-key="${key}" data-mode="${
                      monthly ? 'month' : 'day'
                    }"`,
                    cell.recovered
                  );
                })
                .join('')}
              <td class="board-rate"><span class="cell-sub">${row.rate}%</span></td>
            </tr>`
          )
          .join('')}`;
    };

    const paint = () => {
      if (!data) {
        container.innerHTML = `<div class="card"><div class="card-body"><div class="empty">加载中…</div></div></div>`;
        return;
      }
      const dayCols = data.days || [];
      const monthCols = data.months || [];
      const groups = data.groups || [];
      const dayGroups = groups.filter((g) => g.mode !== 'month');
      const monthGroups = groups.filter((g) => g.mode === 'month');
      const sumDay = data.summary_day || {};
      const sumMonth = data.summary_month || {};
      const platformOptions = (data.platforms || [])
        .map(
          (name) =>
            `<option value="${esc(name)}" ${name === state.platform ? 'selected' : ''}>${esc(name)}</option>`
        )
        .join('');
      const allOpen = groups.length > 0 && groups.every((g) => state.expanded.has(String(g.pipeline_id)));
      // 登录失效账号：单独提示 + 一键重登（没有对应账号 id 时引导到平台账号页）
      const loginAccounts = data.login_accounts || [];
      const loginNames = loginAccounts.slice(0, 4).map((a) => esc(a.name));
      const loginMore = loginAccounts.length > 4 ? ` 等 ${loginAccounts.length} 个` : '';
      const loginBanner = loginAccounts.length
        ? `<div class="hint-bar" style="border-left:3px solid var(--warning);background:var(--warning-soft)">
             ${icon('info')}<span><b>${loginAccounts.length} 个账号登录失效</b>：${loginNames.join('、')}${loginMore}
             <button class="btn sm" id="btn-relogin" style="margin-left:8px">立即重新登录</button>
             <a href="#/accounts" style="margin-left:8px">去平台账号处理</a></span>
           </div>`
        : '';

      const sectionHead = (title, sub) =>
        `<div class="row" style="justify-content:space-between;align-items:center;padding:2px 2px 8px">
           <b>${title}</b><span class="cell-sub">${sub}</span>
         </div>`;

      // 分页条：total/pages 来自后端，total 是全部任务数而不是当页条数
      const pagerHtml = (meta, kind, fallbackTotal) => {
        const page = (meta && meta.page) || 1;
        const pages = (meta && meta.pages) || 1;
        const total = meta && meta.total != null ? meta.total : fallbackTotal;
        return `<div class="pager">
            <span>共 ${total} 条任务，第 ${page} / ${pages} 页</span>
            <div class="pages">
              <button class="btn sm" data-pager="${kind}" data-dir="prev" ${page <= 1 ? 'disabled' : ''}>上一页</button>
              <button class="btn sm" data-pager="${kind}" data-dir="next" ${page >= pages ? 'disabled' : ''}>下一页</button>
            </div>
          </div>`;
      };

      const dayTable = `
        <div class="card" style="margin-bottom:14px">
          <div class="card-body tight">
            ${sectionHead(
              '按天统计',
              `${sumDay.groups || 0} 条任务 · 最近 ${state.days} 天 · 每天一格 · 完整率 ${
                sumDay.rate || 0
              }%`
            )}
            <div class="board-wrap">
              <table class="tbl board">
                <thead>
                  <tr>
                    <th class="board-task">任务 / 店铺</th>
                    ${dayCols
                      .map(
                        (day) =>
                          `<th class="board-day ${day.today ? 'today' : ''}">
                            <div>${esc(day.date.slice(5))}</div>
                            <div class="cell-sub">${esc(day.weekday)}</div>
                          </th>`
                      )
                      .join('')}
                    <th class="board-rate">完整率</th>
                  </tr>
                </thead>
                <tbody>
                  ${
                    dayGroups.length
                      ? dayGroups.map(groupRow).join('')
                      : `<tr><td colspan="${dayCols.length + 2}">
                           <div class="empty">${
                             state.platform
                               ? `「${esc(state.platform)}」平台下没有按天运行的记录`
                               : '最近窗口内没有按天任务的运行记录'
                           }</div>
                         </td></tr>`
                  }
                </tbody>
              </table>
            </div>
            ${pagerHtml(data.day_page, 'day', dayGroups.length)}
          </div>
        </div>`;

      const monthTable = `
        <div class="card">
          <div class="card-body tight">
            ${sectionHead(
              '按月统计',
              `${sumMonth.groups || 0} 条任务 · 最近 ${state.months} 个月 · 每月一格（月度任务跑上月数据）· 完整率 ${
                sumMonth.rate || 0
              }%`
            )}
            <div class="board-wrap">
              <table class="tbl board">
                <thead>
                  <tr>
                    <th class="board-task">任务 / 店铺</th>
                    ${monthCols
                      .map(
                        (m) =>
                          `<th class="board-day ${m.current ? 'today' : ''}">
                            <div>${esc(String(m.month).slice(2))}</div>
                            <div class="cell-sub">${m.current ? '本月' : esc(m.label)}</div>
                          </th>`
                      )
                      .join('')}
                    <th class="board-rate">完整率</th>
                  </tr>
                </thead>
                <tbody>
                  ${
                    monthGroups.length
                      ? monthGroups.map(groupRow).join('')
                      : `<tr><td colspan="${monthCols.length + 2}">
                           <div class="empty">没有按月统计的任务（配置里用 {{last_month}} 取数的算按月）</div>
                         </td></tr>`
                  }
                </tbody>
              </table>
            </div>
            ${pagerHtml(data.month_page, 'month', monthGroups.length)}
          </div>
        </div>`;

      container.innerHTML = `
        <div class="hint-bar">${icon('info')}<span>
          <b>按天任务</b>一格 = 某天；<b>按月任务</b>（配置用 <code class="inline">{{last_month}}</code>，如慧经营）一格 = 某个月，
          按业务月份归位。同一格跑了多次时<b>以最后一次为准</b>（失败后重跑成功算正常，标 ↻）；
          <b>点方块看日志</b>，<b>空格子点开可补录</b>（按月任务整月补一次）。
        </span></div>

        <div class="toolbar">
          <div class="row" style="gap:6px">
            <span class="cell-sub">按天</span>
            ${[7, 14, 30]
              .map(
                (n) =>
                  `<button class="btn sm ${n === state.days ? 'primary' : ''}" data-days="${n}">${n} 天</button>`
              )
              .join('')}
          </div>
          <div class="row" style="gap:6px">
            <span class="cell-sub">按月</span>
            ${[12, 24, 36]
              .map(
                (n) =>
                  `<button class="btn sm ${n === state.months ? 'primary' : ''}" data-months="${n}">${n} 个月</button>`
              )
              .join('')}
          </div>
          <select class="search" id="f-platform" title="按平台筛选（取数管道所用账号的平台）">
            <option value="">全部平台</option>${platformOptions}
          </select>
          <select class="search" id="f-page-size" title="每页显示多少条任务（两张表同时生效）">
            ${[10, 20, 50]
              .map(
                (n) =>
                  `<option value="${n}" ${n === state.pageSize ? 'selected' : ''}>每页 ${n} 条</option>`
              )
              .join('')}
          </select>
          <div class="row board-legend" style="gap:10px;flex-wrap:wrap">
            <span class="cell-sub">${dot('success')}成功</span>
            <span class="cell-sub" title="先失败、后面重跑成功，数据已补齐，按正常计">
              <i class="dot dot-success dot-recovered"><em>↻</em></i>重试后成功</span>
            <span class="cell-sub">${dot('partial')}部分成功</span>
            <span class="cell-sub">${dot('failed')}失败</span>
            <span class="cell-sub">${dot('login')}需登录</span>
            <span class="cell-sub" title="运行成功但入库 0 行（映射不对 / 解析为空），按异常算">${dot('no_data')}入库为空</span>
            <span class="cell-sub">${dot('running')}运行中</span>
            <span class="cell-sub">${dot('')}未运行</span>
          </div>
          <div class="spacer"></div>
          ${
            canEdit()
              ? `<button class="btn sm" id="btn-batch-backfill" title="按日期范围或月份批量补录，已成功的自动跳过">
                   ${icon('download', 14)} 批量补录
                 </button>`
              : ''
          }
          <button class="btn sm" id="btn-expand-all">${icon('eye', 14)} ${
            allOpen ? '收起全部' : '展开全部'
          }</button>
          <button class="btn" id="btn-refresh">${icon('refresh', 15)} 刷新</button>
        </div>

        ${loginBanner}

        <div class="card" style="margin-bottom:14px">
          <div class="card-body" style="display:flex;gap:28px;flex-wrap:wrap">
            <div style="min-width:240px;flex:1">
              <div class="row" style="justify-content:space-between;margin-bottom:6px">
                <b style="font-size:18px">按天 · ${sumDay.rate || 0}%</b>
                <span class="cell-sub">成功 ${sumDay.success || 0} · 异常 ${
                  sumDay.abnormal || 0
                } · 未运行 ${sumDay.empty || 0}</span>
              </div>
              <div class="progress"><i style="width:${Math.min(100, sumDay.rate || 0)}%"></i></div>
            </div>
            <div style="min-width:240px;flex:1">
              <div class="row" style="justify-content:space-between;margin-bottom:6px">
                <b style="font-size:18px">按月 · ${sumMonth.rate || 0}%</b>
                <span class="cell-sub">成功 ${sumMonth.success || 0} · 异常 ${
                  sumMonth.abnormal || 0
                } · 未运行 ${sumMonth.empty || 0}</span>
              </div>
              <div class="progress"><i style="width:${Math.min(100, sumMonth.rate || 0)}%"></i></div>
            </div>
          </div>
        </div>

        ${dayTable}
        ${monthTable}`;

      ctx.setSubtitle(
        `按天 ${sumDay.groups || 0} 条（最近 ${state.days} 天）· 按月 ${sumMonth.groups || 0} 条（最近 ${
          state.months
        } 个月）${state.platform ? ` · 平台：${state.platform}` : ''} · 点方块看日志，点小箭头展开店铺`
      );

      $$('[data-days]', container).forEach((btn) =>
        btn.addEventListener('click', () => {
          state.days = Number(btn.dataset.days);
          load({ resetPage: true });
        })
      );
      $('#f-platform', container).addEventListener('change', (ev) => {
        state.platform = ev.target.value;
        load({ resetPage: true });
      });
      $('#f-page-size', container).addEventListener('change', (ev) => {
        state.pageSize = Number(ev.target.value) || 10;
        load({ resetPage: true });
      });
      $$('[data-pager]', container).forEach((btn) =>
        btn.addEventListener('click', () => {
          const step = btn.dataset.dir === 'prev' ? -1 : 1;
          if (btn.dataset.pager === 'day') state.pageDay = Math.max(1, state.pageDay + step);
          else state.pageMonth = Math.max(1, state.pageMonth + step);
          load();
        })
      );
      $('#btn-refresh', container).addEventListener('click', load);
      $('#btn-expand-all', container).addEventListener('click', () => {
        const open = groups.every((g) => state.expanded.has(String(g.pipeline_id)));
        state.expanded.clear();
        if (!open) groups.forEach((g) => state.expanded.add(String(g.pipeline_id)));
        paint();
      });
      $$('[data-toggle]', container).forEach((caret) =>
        caret.addEventListener('click', () => toggleGroup(caret.dataset.toggle))
      );
      $$('[data-group-cell]', container).forEach((cell) =>
        cell.addEventListener('click', () => toggleGroup(cell.dataset.groupCell))
      );
      const batchBtn = $('#btn-batch-backfill', container);
      if (batchBtn) batchBtn.addEventListener('click', () => openBatchBackfill());
      const reloginBtn = $('#btn-relogin', container);
      if (reloginBtn)
        reloginBtn.addEventListener('click', async () => {
          const ids = loginAccounts.map((a) => a.credential_id).filter((id) => id);
          if (!ids.length) {
            window.location.hash = '#/accounts';
            return;
          }
          reloginBtn.disabled = true;
          try {
            const res = await api.post('/api/board/relogin', { credential_ids: ids });
            toast(`已发起 ${(res.created || []).length} 个登录任务`, 'success');
            load();
          } catch (err) {
            toast(err.message || '重新登录失败', 'error');
          } finally {
            reloginBtn.disabled = false;
          }
        });
      $$('[data-backfill-task]', container).forEach((btn) =>
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const group = groups.find((g) => String(g.pipeline_id) === String(btn.dataset.backfillTask));
          if (group) backfillTask(group);
        })
      );
      $$('[data-months]', container).forEach((btn) =>
        btn.addEventListener('click', () => {
          state.months = Number(btn.dataset.months);
          load({ resetPage: true });
        })
      );
      $$('.board-cell[data-key]', container).forEach((cell) =>
        cell.addEventListener('click', () => openCell(cell))
      );
      $$('[data-group-link]', container).forEach((el) =>
        el.addEventListener('click', (ev) => {
          ev.preventDefault();
          window.location.hash = '#/runs/pipeline/' + el.dataset.groupLink;
        })
      );
    };

    const toggleGroup = (pid) => {
      const key = String(pid);
      if (state.expanded.has(key)) state.expanded.delete(key);
      else state.expanded.add(key);
      paint();
    };

    /* ------------------------- 右侧日志抽屉 ------------------------- */

    const closeDrawer = () => {
      if (drawer && drawer.timer) clearInterval(drawer.timer);
      drawer = null;
      const el = $('#board-drawer');
      if (el) el.remove();
      $$('.board-cell.active', container).forEach((cell) => cell.classList.remove('active'));
    };

    const scrollLogBottom = () => {
      const log = $('#drawer-log');
      if (log) log.scrollTop = log.scrollHeight;
    };

    const setDrawerState = () => {
      const stateEl = $('#drawer-state');
      if (!stateEl || !drawer) return;
      const running = ['queued', 'running'].includes(drawer.status);
      stateEl.innerHTML = running
        ? `<i class="dot dot-running"></i> 运行中，日志每 2 秒自动刷新`
        : `${statusBadge(drawer.empty ? 'no_data' : drawer.status)} 日志已结束（共 ${
            (drawer.size || 0) / 1024 < 1 ? '<1' : Math.round((drawer.size || 0) / 1024)
          } KB）`;
    };

    const markActiveRun = (runId) => {
      // 抽屉挂在 body 上，不能只在 container 里找
      $$('[data-run-pick]').forEach((btn) => {
        btn.classList.toggle('primary', String(btn.dataset.runPick) === String(runId));
      });
    };

    const loadRun = async (runId) => {
      if (!drawer) return;
      if (drawer.timer) clearInterval(drawer.timer);
      drawer.runId = Number(runId);
      drawer.offset = 0;
      drawer.status = '';
      drawer.timer = null;
      const logEl = $('#drawer-log');
      if (logEl) logEl.textContent = '加载日志…';
      markActiveRun(runId);
      try {
        const info = await api.get('/api/runs/' + runId);
        if (!drawer) return;
        const logs = info.logs || {};
        drawer.offset = logs.offset || 0;
        drawer.size = logs.size || 0;
        drawer.status = info.status;
        if (logEl) {
          logEl.textContent = logs.text || '（这次任务还没有输出日志）';
          scrollLogBottom();
        }
        const result = runResult(info);
        const meta = $('#drawer-meta');
        drawer.empty =
          info.status === 'success' &&
          Number(result['入库成功'] ?? -1) === 0 &&
          String(result['目标表'] || '').trim() !== '';
        if (meta) {
          const written = result['入库成功'];
          const fetched = result['抓取条数'];
          const bits = [
            `任务 #${info.id}`,
            TRIGGER_TEXT[info.trigger_type] || info.trigger_type || '',
            info.started_at ? String(info.started_at).replace('T', ' ').slice(0, 19) : '',
            info.duration_ms ? `${(info.duration_ms / 1000).toFixed(1)} 秒` : '',
            fetched === undefined ? '' : `抓取 ${fetched} 条`,
            written === undefined ? '' : `入库 ${written} 行`,
          ].filter(Boolean);
          const emptyWarning =
            info.status === 'success' && Number(written) === 0 && String(result['目标表'] || '').trim()
              ? `<div class="board-drawer-error">本次运行状态是「成功」，但一行数据都没入库：
                   检查字段映射 / 接口返回结构，或直接点「重试」重新抓取。</div>`
              : '';
          meta.innerHTML =
            bits.map((b) => `<span>${esc(b)}</span>`).join('<span class="sep">·</span>') +
            emptyWarning +
            (info.error
              ? `<div class="board-drawer-error">${esc(String(info.error).slice(0, 300))}</div>`
              : '');
        }
        setDrawerState();
        if (['queued', 'running'].includes(info.status)) {
          drawer.timer = setInterval(pollRun, 2000);
        }
      } catch (err) {
        if (logEl) logEl.textContent = '日志加载失败：' + (err.message || err);
      }
    };

    const pollRun = async () => {
      if (!drawer) return;
      try {
        const res = await api.get(`/api/runs/${drawer.runId}/logs?offset=${drawer.offset}`);
        const logEl = $('#drawer-log');
        if (logEl && res.text) {
          logEl.textContent += res.text;
          scrollLogBottom();
        }
        if (typeof res.offset === 'number') drawer.offset = res.offset;
        if (typeof res.size === 'number') drawer.size = res.size;
        if (res.status && res.status !== drawer.status) {
          drawer.status = res.status;
          setDrawerState();
        }
        if (!['queued', 'running'].includes(res.status)) {
          clearInterval(drawer.timer);
          drawer.timer = null;
        }
      } catch (err) {
        /* 网络抖动时下次再试 */
      }
    };

    const drawerHead = (group, account, day, extra) => `
      <div class="board-drawer-head">
        <div style="min-width:0;flex:1">
          <div class="cell-main">${esc(group.name)}</div>
          <div class="cell-sub">${esc(account)} · ${esc(day)}${extra ? ' · ' + esc(extra) : ''}</div>
        </div>
        <button class="btn sm" id="drawer-close" title="关闭（Esc）">${icon('close', 14)}</button>
      </div>`;

    // 提交补录：pipeline + 店铺 + 缺失日期（按月任务则按缺失月份，每个月提交一次）
    const submitBackfill = async (btn, pipelineId, accounts, keys, monthly) => {
      if (btn && btn.disabled) return;
      const label = btn ? btn.innerHTML : '';
      if (btn) {
        btn.disabled = true;
        btn.textContent = '提交中…';
      }
      try {
        let createdAll = [];
        let skippedAll = [];
        if (monthly) {
          for (const month of keys) {
            const res = await api.post('/api/board/runs/backfill', {
              pipeline_id: pipelineId,
              accounts,
              period: 'month',
              month,
            });
            createdAll = createdAll.concat(res.created || []);
            skippedAll = skippedAll.concat(res.skipped || []);
          }
        } else {
          const res = await api.post('/api/board/runs/backfill', {
            pipeline_id: pipelineId,
            accounts,
            dates: keys,
          });
          createdAll = res.created || [];
          skippedAll = res.skipped || [];
        }
        const skipped = skippedAll.length;
        toast(
          `已提交 ${createdAll.length} 个补录任务${
            skipped ? `，跳过 ${skipped} 个（已有记录）` : ''
          }`,
          createdAll.length ? 'success' : 'warn'
        );
        if (createdAll.length) {
          // 切到第一条补录任务看日志（补录抽屉里没有日志区，需要换成任务抽屉）
          const created = createdAll[0];
          const group = (data.groups || []).find((g) => g.pipeline_id === pipelineId);
          if (group && !$('#drawer-log')) {
            closeDrawer();
            showRunDrawer(group, created.account, created.month || created.date, created.id, '补录任务已入队');
          } else {
            loadRun(created.id);
          }
          setTimeout(() => load({ keepDrawer: true }), 1200);
        }
      } catch (err) {
        toast(err.message || '补录失败', 'error');
        if (btn) {
          btn.innerHTML = label;
          btn.disabled = false;
        }
      }
    };

    // 任务级补录：把该任务缺失的格子 × 缺失的店铺一次性提交（已有记录自动跳过）
    const backfillTask = async (group) => {
      const monthly = isMonthly(group);
      const keys = missingKeys(group);
      const accounts = (group.accounts || [])
        .filter((row) => keys.some((key) => !(row.cells[key] || {}).status))
        .map((row) => row.account);
      if (!keys.length || !accounts.length) {
        toast(`这条任务没有需要补录的${monthly ? '月份' : '日期'}`, 'warn');
        return;
      }
      const ok = await confirmBox(
        monthly
          ? `「${group.name}」是按月任务，将补录 ${keys.length} 个月（${keys[0]} ~ ${
              keys[keys.length - 1]
            }）× ${accounts.length} 个店铺。\n每个月整月跑一次，业务月份就是补录的那个月；已有记录的月份自动跳过。`
          : `「${group.name}」将补录 ${keys.length} 天（${keys[0]} ~ ${
              keys[keys.length - 1]
            }）× ${accounts.length} 个店铺。\n已有运行记录的格子会自动跳过；补录任务使用缺失那天的日期作为业务日期，不会清表。`,
        { title: '补录缺失数据', okText: '开始补录' }
      );
      if (!ok) return;
      submitBackfill(null, group.pipeline_id, accounts, keys, monthly);
    };

    const isoDay = (offsetDays) => {
      const day = new Date();
      day.setDate(day.getDate() - offsetDays);
      return day.toISOString().slice(0, 10);
    };

    // 相对当前月偏移 offset 个月的 YYYY-MM（按月补录用）
    const monthOf = (offset) => {
      const day = new Date();
      day.setDate(1);
      day.setMonth(day.getMonth() + offset);
      return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}`;
    };

    // 批量补录：多任务 + 日期范围 / 整月，已成功的自动跳过
    const openBatchBackfill = () => {
      if (!data) return;
      const groups = (data.groups || []).filter((g) => g.enabled);
      if (!groups.length) {
        toast('没有可补录的接口取数任务', 'warn');
        return;
      }
      const dayList = data.days || [];
      const startDay = dayList.length ? dayList[0].date : isoDay(13);
      const endDay = dayList.length ? dayList[dayList.length - 1].date : isoDay(0);
      const defaultMonth = monthOf(-1);
      const rows = groups
        .map(
          (group) => `<label class="checkline board-pick" data-task-row>
            <input type="checkbox" data-pid="${group.pipeline_id}" checked>
            <span>${esc(group.name)}
              <span class="badge ${group.mode === 'month' ? 'success' : ''}">${
                group.mode === 'month' ? '按月' : '按天'
              }</span>
              <div class="cell-sub">${esc(group.platform || '未配平台')} · ${(group.accounts || []).length} 个店铺</div>
            </span>
          </label>`
        )
        .join('');

      openModal({
        title: '批量补录缺失数据',
        width: 'wide',
        body: `
          <div class="field">
            <label>补录方式</label>
            <div class="row" style="gap:16px;align-items:center">
              <label class="checkline"><input type="radio" name="bf-period" value="date" checked>
                <span>按日期</span></label>
              <label class="checkline"><input type="radio" name="bf-period" value="month">
                <span>按月</span></label>
            </div>
            <div class="help">标「按月」的任务（如慧经营-商品利润分析）请选「按月」：
              按天补会按运行当天取上月数据，业务月份会错位。</div>
          </div>
          <div class="field" id="bf-date-box">
            <label>补录日期范围</label>
            <div class="row" style="gap:8px;flex-wrap:wrap">
              <input type="date" id="bf-start" value="${esc(startDay)}" style="max-width:160px">
              <span>~</span>
              <input type="date" id="bf-end" value="${esc(endDay)}" style="max-width:160px">
              <button class="btn xs" data-range="7">最近 7 天</button>
              <button class="btn xs" data-range="14">14 天</button>
              <button class="btn xs" data-range="30">30 天</button>
            </div>
            <div class="help">已成功的日期会自动跳过，不会重复抓取；支持按天抓取的接口会把连续缺失日期合并成
              「1 个账号 × 1 个区间 = 1 个任务」，不再一天一个任务</div>
          </div>
          <div class="field" id="bf-month-box" style="display:none">
            <label>补录月份</label>
            <div class="row" style="gap:8px;flex-wrap:wrap">
              <input type="month" id="bf-month" value="${esc(defaultMonth)}" style="max-width:160px">
              <button class="btn xs" data-month="0">本月</button>
              <button class="btn xs" data-month="-1">上月</button>
              <button class="btn xs" data-month="-2">上上月</button>
            </div>
            <div class="help">月度任务（如「慧经营-商品利润分析」，业务日期取 {{last_month}}）整月只跑一次；
              按天抓取的任务按「账号 × 整月区间」只跑 1 个任务。已成功的月份 / 日期会自动跳过</div>
          </div>
          <div class="field">
            <label>接口取数任务（可多选）</label>
            <div class="row" style="gap:8px;margin-bottom:6px">
              <button class="btn xs" id="bf-all">全选</button>
              <button class="btn xs" id="bf-none">清空</button>
              <span class="cell-sub" id="bf-count"></span>
            </div>
            <div class="board-picklist" id="bf-tasks">${rows}</div>
          </div>
          <label class="checkline" style="margin-top:6px">
            <input type="checkbox" id="bf-failed">
            <span>连「失败 / 需登录」的日期一起补（默认只补完全没跑过的日期）</span>
          </label>
          <div class="hint-bar" id="bf-preview" style="margin-top:10px">${icon('info')}<span>正在预估…</span></div>`,
        footer: `<button class="btn" data-close>取消</button>
                 <button class="btn primary" id="bf-submit">开始补录</button>`,
        onMount({ root, close }) {
          let timer = null;
          const boxes = () => $$('[data-pid]', root);
          const picked = () => boxes().filter((box) => box.checked).map((box) => Number(box.dataset.pid));
          const preview = $('#bf-preview', root);
          const setPreview = (html) => {
            preview.innerHTML = `${icon('info')}<span>${html}</span>`;
          };
          const period = () => {
            const radio = $$('[name="bf-period"]', root).find((el) => el.checked);
            return (radio && radio.value) || 'date';
          };
          const monthEl = $('#bf-month', root);
          const payload = (extra) => ({
            pipeline_ids: picked(),
            period: period(),
            month: monthEl ? monthEl.value : '',
            start_date: $('#bf-start', root).value,
            end_date: $('#bf-end', root).value,
            include_failed: $('#bf-failed', root).checked,
            ...extra,
          });

          const refresh = async () => {
            const count = $('#bf-count', root);
            if (count) count.textContent = `已选 ${picked().length} 条任务`;
            if (!picked().length) {
              setPreview('请至少勾选一条任务');
              return;
            }
            if (period() === 'month' && !monthEl.value) {
              setPreview('请选择要补录的月份');
              return;
            }
            setPreview('正在预估…');
            try {
              const res = await api.post('/api/board/runs/backfill', payload({ dry_run: true }));
              const reasons = {};
              (res.skipped || []).forEach((item) => {
                reasons[item.reason] = (reasons[item.reason] || 0) + 1;
              });
              const detail = Object.entries(reasons)
                .map(([reason, num]) => `${reason} ${num}`)
                .join('；');
              const scope =
                period() === 'month' ? `按月（${monthEl.value}）：` : '';
              setPreview(
                `${scope}将补录 <b>${res.summary.planned}</b> 个任务；跳过 <b>${res.summary.skipped}</b> 个` +
                  (detail ? `（${detail}）` : '')
              );
            } catch (err) {
              setPreview('预估失败：' + (err.message || err));
            }
          };
          const rerun = () => {
            clearTimeout(timer);
            timer = setTimeout(refresh, 300);
          };

          boxes().forEach((box) => box.addEventListener('change', rerun));
          $('#bf-all', root).addEventListener('click', () => {
            boxes().forEach((box) => {
              box.checked = true;
            });
            rerun();
          });
          $('#bf-none', root).addEventListener('click', () => {
            boxes().forEach((box) => {
              box.checked = false;
            });
            rerun();
          });
          $$('[data-range]', root).forEach((btn) =>
            btn.addEventListener('click', () => {
              const span = Number(btn.dataset.range) - 1;
              $('#bf-start', root).value = isoDay(span);
              $('#bf-end', root).value = isoDay(0);
              rerun();
            })
          );
          const syncPeriod = () => {
            const isMonth = period() === 'month';
            $('#bf-date-box', root).style.display = isMonth ? 'none' : '';
            $('#bf-month-box', root).style.display = isMonth ? '' : 'none';
          };
          $$('[name="bf-period"]', root).forEach((radio) =>
            radio.addEventListener('change', () => {
              syncPeriod();
              rerun();
            })
          );
          $$('[data-month]', root).forEach((btn) =>
            btn.addEventListener('click', () => {
              monthEl.value = monthOf(Number(btn.dataset.month));
              rerun();
            })
          );
          monthEl.addEventListener('change', rerun);
          syncPeriod();
          ['#bf-start', '#bf-end'].forEach((sel) =>
            $(sel, root).addEventListener('change', rerun)
          );
          $('#bf-failed', root).addEventListener('change', rerun);
          $('#bf-submit', root).addEventListener('click', async (ev) => {
            const btn = ev.currentTarget;
            if (btn.disabled) return;
            if (!picked().length) {
              toast('请至少勾选一条任务', 'warn');
              return;
            }
            if (period() === 'month' && !monthEl.value) {
              toast('请选择要补录的月份', 'warn');
              return;
            }
            btn.disabled = true;
            btn.textContent = '提交中…';
            try {
              const res = await api.post('/api/board/runs/backfill', payload({}));
              toast(
                `已提交 ${res.created.length} 个补录任务${
                  res.skipped.length ? `，跳过 ${res.skipped.length} 个` : ''
                }`,
                res.created.length ? 'success' : 'warn'
              );
              close();
              if (res.created.length) load({ keepDrawer: true });
            } catch (err) {
              toast(err.message || '批量补录失败', 'error');
              btn.disabled = false;
              btn.textContent = '开始补录';
            }
          });
          refresh();
        },
      });
    };

    const retryCurrent = async (btn) => {
      if (!drawer) return;
      if (btn && btn.disabled) return;
      const label = btn ? btn.innerHTML : '';
      if (btn) {
        btn.disabled = true;
        btn.textContent = '提交中…';
      }
      try {
        const created = await api.post(`/api/board/runs/${drawer.runId}/retry`);
        toast(`已提交重试：任务 #${created.id}`, 'success');
        loadRun(created.id);
        setTimeout(() => load({ keepDrawer: true }), 1200);
      } catch (err) {
        toast(err.message || '重试失败', 'error');
      } finally {
        if (btn) {
          btn.innerHTML = label;
          btn.disabled = false;
        }
      }
    };

    // 门户登录态：WDKSESSID 只能手工维护，这里只改这几个键，其它 Cookie 不动
    const openWdkEditor = async (group, account) => {
      let state = { keys: {} };
      try {
        state = await api.get(
          `/api/board/accounts/wdk?pipeline_id=${group.pipeline_id}&account=${encodeURIComponent(account)}`
        );
      } catch (err) {
        toast(err.message || '读取门户登录态失败', 'error');
        return;
      }
      const keys = state.keys || {};
      const lengthText = (key) => (keys[key] ? `现有 ${keys[key]} 位` : '未设置');

      openModal({
        title: `更新门户登录态：${account}`,
        width: 'wide',
        body: `
          <div class="hint-bar">${icon('info')}<span>
            WDKSESSID 每次登录都会变，只能手工维护。更新位置：<b>${
              state.source === 'credential' ? '平台账号' : 'Cookie 存储表（WDK 存 cookie2 列）'
            }</b>，只改下面几个键，其它 Cookie（${state.cookie_count || 0} 个）原样保留。
            <b>三个 WDK 必须是同一次登录的值</b>；两列都有 WDK 时以 cookie2 为准。
          </span></div>
          <div class="field"><label>WDK_SECRET <span class="cell-sub">${lengthText('WDK_SECRET')}</span></label>
            <input type="text" id="wdk-secret" autocomplete="off" placeholder="32 位">
          </div>
          <div class="field"><label>WDK_UA <span class="cell-sub">${lengthText('WDK_UA')}</span></label>
            <input type="text" id="wdk-ua" autocomplete="off" placeholder="32 位">
          </div>
          <div class="field"><label>WDKSESSID <span class="cell-sub">${lengthText('WDKSESSID')}</span></label>
            <input type="text" id="wdk-sessid" autocomplete="off" placeholder="27 位左右">
          </div>
          <div class="field"><label>X-XSRF-TOKEN（可选）<span class="cell-sub">${lengthText('X-XSRF-TOKEN')}</span></label>
            <input type="text" id="wdk-xsrf" autocomplete="off" placeholder="一般不用改">
          </div>
          <div class="field"><label>或者直接粘贴整条 Cookie</label>
            <textarea id="wdk-paste" rows="3"
              placeholder="把浏览器 DevTools 里复制的整条 Cookie 粘进来，会自动提取 WDK_* / X-XSRF-TOKEN"></textarea>
            <div class="help">留空的键不更新；只想换 SESSID 时只填 WDKSESSID 也可以</div>
          </div>`,
        footer: `<button class="btn" data-close>取消</button>
                 <button class="btn" id="wdk-save">只保存</button>
                 <button class="btn primary" id="wdk-save-retry">保存并重试</button>`,
        onMount({ root, close }) {
          const fields = {
            WDK_SECRET: $('#wdk-secret', root),
            WDK_UA: $('#wdk-ua', root),
            WDKSESSID: $('#wdk-sessid', root),
            'X-XSRF-TOKEN': $('#wdk-xsrf', root),
          };
          const paste = $('#wdk-paste', root);
          paste.addEventListener('input', () => {
            const text = paste.value || '';
            Object.entries(fields).forEach(([key, input]) => {
              const match = text.match(new RegExp(`${key.replace('-', '\\-')}=([^;\\s]+)`));
              if (match && !input.value) input.value = match[1];
            });
          });

          const collect = () => {
            const values = {};
            Object.entries(fields).forEach(([key, input]) => {
              const value = (input.value || '').trim();
              if (value) values[key] = value;
            });
            return values;
          };

          const save = async (btn, thenRetry) => {
            const values = collect();
            if (!Object.keys(values).length) {
              toast('请填写至少一个值（或粘贴整条 Cookie）', 'warn');
              return;
            }
            btn.disabled = true;
            const label = btn.innerHTML;
            btn.textContent = '保存中…';
            try {
              const res = await api.post('/api/board/accounts/wdk', {
                pipeline_id: group.pipeline_id,
                account,
                values,
              });
              toast(`已更新 ${res.updated.join('、')}`, 'success');
              if (res.warning) toast(res.warning, 'warn', 7000);
              close();
              if (thenRetry) retryCurrent($('#drawer-retry'));
            } catch (err) {
              toast(err.message || '保存失败', 'error');
              btn.innerHTML = label;
              btn.disabled = false;
            }
          };

          $('#wdk-save', root).addEventListener('click', (ev) => save(ev.currentTarget, false));
          $('#wdk-save-retry', root).addEventListener('click', (ev) => save(ev.currentTarget, true));
        },
      });
    };

    // 没有运行记录的格子：补录这一天 / 这一个月
    const openBackfill = (group, account, key, monthly) => {
      const desc = monthly
        ? `会按 <b>${esc(key)}</b> 整月补跑一次：接口按这个月抓取（<code class="inline">{{last_month}}</code>
           替换为该月），入库的业务月份也是这个月（不会清表）。`
        : `会按 <b>${esc(key)}</b> 作为业务日期补跑一次：接口参数里的
           <code class="inline">{{today}}</code> / <code class="inline">{{date}}</code> 都会替换为这一天，
           入库的业务日期也是这一天（不会清表，只补这一条）。`;
      document.body.insertAdjacentHTML(
        'beforeend',
        `<div class="board-drawer" id="board-drawer">
          ${drawerHead(group, account, key, monthly ? '当月没有运行记录' : '当天没有运行记录')}
          <div class="board-drawer-hint">
            <b>补录${monthly ? '这个月' : '这一天'}</b>
            <p>${desc}</p>
          </div>
          <div class="board-drawer-foot">
            <div class="cell-sub">补录任务会进入队列，由执行节点运行</div>
            <div class="spacer"></div>
            ${
              canEdit()
                ? `<button class="btn sm primary" id="drawer-backfill">${icon('download', 14)} 补录${
                    monthly ? '这个月' : '这一天'
                  }</button>`
                : ''
            }
          </div>
        </div>`
      );
      $('#drawer-close').addEventListener('click', closeDrawer);
      const backfillBtn = $('#drawer-backfill');
      if (backfillBtn) {
        backfillBtn.addEventListener('click', () =>
          submitBackfill(backfillBtn, group.pipeline_id, [account], [key], monthly)
        );
      }
    };

    // 任务日志抽屉（历史数据只显示最新一次运行）
    const showRunDrawer = (group, account, day, runId, extra) => {
      closeDrawer();
      drawer = { runId: null, offset: 0, timer: null, status: '', size: 0 };
      document.body.insertAdjacentHTML(
        'beforeend',
        `<div class="board-drawer" id="board-drawer">
          ${drawerHead(group, account, day, extra || '')}
          <div class="board-drawer-meta" id="drawer-meta"></div>
          <pre class="board-log" id="drawer-log">加载日志…</pre>
          <div class="board-drawer-foot">
            <div id="drawer-state" class="cell-sub"></div>
            <div class="spacer"></div>
            ${
              canEdit()
                ? `<button class="btn sm" id="drawer-wdk" title="只更新 WDK_SECRET / WDK_UA / WDKSESSID，其它 Cookie 不动">
                     ${icon('key', 14)} 门户登录态
                   </button>
                   <button class="btn sm primary" id="drawer-retry" title="用当天、同店铺的参数补跑一次（不会清表）">
                     ${icon('refresh', 14)} 重试
                   </button>`
                : ''
            }
            <button class="btn sm" id="drawer-open">在任务页打开</button>
            <button class="btn sm" id="drawer-refresh">刷新日志</button>
          </div>
        </div>`
      );
      $('#drawer-close').addEventListener('click', closeDrawer);
      $('#drawer-refresh').addEventListener('click', () => {
        if (drawer) loadRun(drawer.runId);
      });
      $('#drawer-open').addEventListener('click', () => {
        if (drawer) window.location.hash = '#/runs/' + drawer.runId;
      });
      const retryBtn = $('#drawer-retry');
      if (retryBtn) retryBtn.addEventListener('click', () => retryCurrent(retryBtn));
      const wdkBtn = $('#drawer-wdk');
      if (wdkBtn) wdkBtn.addEventListener('click', () => openWdkEditor(group, account));
      loadRun(runId);
    };

    const openCell = (cell) => {
      if (!data) return;
      const pid = cell.dataset.pid;
      const account = cell.dataset.account;
      const key = cell.dataset.key;
      const monthly = cell.dataset.mode === 'month';
      const group = (data.groups || []).find((g) => String(g.pipeline_id) === String(pid));
      const row = group && (group.accounts || []).find((r) => r.account === account);
      const info = row && row.cells[key];
      if (!group || !row || !info) return;
      $$('.board-cell.active', container).forEach((el) => el.classList.remove('active'));
      cell.classList.add('active');

      const runs = info.runs || [];
      if (!runs.length) {
        closeDrawer();
        drawer = { runId: null, offset: 0, timer: null, status: '', size: 0 };
        openBackfill(group, account, key, monthly);
        return;
      }
      const extra = info.count > 1 ? `${monthly ? '当月' : '当天'}共 ${info.count} 次运行，只显示最新一次` : '';
      showRunDrawer(group, account, key, info.run_id || runs[0].id, extra);
    };

    async function load(opts = {}) {
      if (loading) return;
      // 换筛选条件回到第 1 页；点刷新 / 重试后刷新保留当前页
      if (opts.resetPage) {
        state.pageDay = 1;
        state.pageMonth = 1;
      }
      loading = true;
      try {
        const query = new URLSearchParams({
          days: String(state.days),
          months: String(state.months),
          page_size: String(state.pageSize),
          day_page: String(state.pageDay),
          month_page: String(state.pageMonth),
        });
        if (state.platform) query.set('platform', state.platform);
        data = await api.get('/api/board/runs?' + query.toString());
        // 后端会把越界页码夹到最后一页，这里回写真实页码
        if (data.day_page) state.pageDay = data.day_page.page;
        if (data.month_page) state.pageMonth = data.month_page.page;
        paint();
        // 换了筛选条件就关掉抽屉；重试后刷新则保留，方便继续看新任务的日志
        if (drawer && !opts.keepDrawer) closeDrawer();
      } catch (err) {
        toast(err.message || '看板加载失败', 'error');
      } finally {
        loading = false;
      }
    }

    const onKey = (ev) => {
      if (ev.key === 'Escape') closeDrawer();
    };
    document.addEventListener('keydown', onKey);

    await load();
    cleanup = () => {
      document.removeEventListener('keydown', onKey);
      if (drawer && drawer.timer) clearInterval(drawer.timer);
      const el = $('#board-drawer');
      if (el) el.remove();
    };
    return cleanup;
  },
};
