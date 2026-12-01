/* 平台账号：按平台维护账号密码 / 店铺名称，无头登录抓 Cookie，Cookie 供业务脚本复用 */
import { api, canEdit, download, isAdmin, qs } from '../api.js';
import {
  $,
  $$,
  CHANNEL_ORDER,
  CHANNEL_TEXT,
  CHANNEL_TEXT_FULL,
  channelBadge,
  confirmBox,
  copyText,
  esc,
  fmtRelative,
  icon,
  node,
  openModal,
  statusBadge,
  toast,
} from '../ui.js';
import { navigate } from '../router.js';

/** 平台配置的通道链路文本（账号未禁用时的实际链路） */
function chainTextOf(platform, disabled) {
  const chain = (((platform || {}).login_channels || ['auto', 'yingdao', 'manual']) || []).filter(
    (item) => CHANNEL_TEXT[item] && !(disabled || []).includes(item)
  );
  return chain.length ? chain.map((item) => CHANNEL_TEXT[item]).join(' → ') : '无可用通道';
}

const LOGIN_BADGE = {
  valid: '<span class="badge success">登录有效</span>',
  invalid: '<span class="badge failed">登录失效</span>',
  partial: '<span class="badge warn">登录态不完整</span>',
  logging: '<span class="badge running">登录中</span>',
  manual: '<span class="badge queued">等待人工登录</span>',
  unknown: '<span class="badge">未登录</span>',
};

function loginBadge(account) {
  const badge = LOGIN_BADGE[account.login_status] || LOGIN_BADGE.unknown;
  const parts = [];
  if (account.cookie_count) parts.push(`${account.cookie_count} 个 Cookie`);
  if (account.cookie_updated_at) parts.push(`更新于 ${esc(fmtRelative(account.cookie_updated_at))}`);
  return `${badge}${parts.length ? `<div class="cell-sub">${parts.join(' · ')}</div>` : ''}`;
}

function extraEditor(extra) {
  const entries = Object.entries(extra || {});
  return `<div id="ex-list">
      ${entries
        .map(
          ([k, v]) => `<div class="kv-row" data-ex>
        <input type="text" data-k value="${esc(k)}" placeholder="字段名，如 二次验证">
        <input type="text" data-v value="${esc(v)}" placeholder="字段值">
        <button class="btn xs danger" data-remove>${icon('trash', 13)}</button>
      </div>`
        )
        .join('')}
    </div>
    <button class="btn sm" id="ex-add">${icon('plus', 14)} 添加扩展字段</button>`;
}

function collectExtra(root) {
  const extra = {};
  $$('[data-ex]', root).forEach((row) => {
    const key = $('[data-k]', row).value.trim();
    if (key) extra[key] = $('[data-v]', row).value;
  });
  return extra;
}

/** 仓库切换（子账号）配置行：仓库名 + 编码 + 切仓步骤 JSON */
function whRow(w) {
  const sw = w && w.switch && w.switch.length ? JSON.stringify(w.switch) : '';
  return `<div data-wh style="border:1px solid var(--border);border-radius:8px;padding:10px;margin-bottom:8px">
      <div class="row" style="gap:8px;align-items:center">
        <input type="text" data-wh-name value="${esc((w && w.name) || '')}" placeholder="仓库名，如 商家仓" style="flex:1">
        <input type="text" data-wh-code value="${esc((w && w.code) || '')}" placeholder="仓库编码（可选）" style="flex:1">
        <button class="btn xs danger" data-wh-remove title="删除该仓库">${icon('trash', 13)}</button>
      </div>
      <textarea data-wh-switch rows="2" style="margin-top:8px" placeholder='切仓步骤 JSON，如 [{"action":"click","selector":".wh-switch"}]'>${esc(sw)}</textarea>
    </div>`;
}

function collectWarehouses(root) {
  const list = [];
  $$('[data-wh]', root).forEach((row) => {
    const name = $('[data-wh-name]', row).value.trim();
    if (!name) return;
    const code = $('[data-wh-code]', row).value.trim();
    let step = [];
    const text = $('[data-wh-switch]', row).value.trim();
    if (text) {
      try {
        const parsed = JSON.parse(text);
        step = Array.isArray(parsed) ? parsed : [parsed];
      } catch (err) {
        toast(`仓库「${name}」的切换步骤不是合法 JSON，已忽略`, 'warn');
      }
    }
    list.push({ name, code, switch: step });
  });
  return list;
}

export default {
  title: '平台账号',
  async render(container, args, ctx) {
    let state = { keyword: '', platform_id: args && args[0] ? args[0] : '', login_status: '' };
    let current = [];
    let platforms = [];

    async function load() {
      const [list, platformList, overview] = await Promise.all([
        api.get('/api/credentials' + qs(state)),
        api.get('/api/platforms'),
        api.get('/api/accounts/overview').catch(() => null),
      ]);
      current = list;
      platforms = platformList;
      const editable = canEdit();
      const admin = isAdmin();
      const browserOk = overview && overview.browser && overview.browser.playwright && overview.browser_node_count > 0;

      container.innerHTML = `
        ${
          overview && !browserOk
            ? `<div class="hint-bar danger">${icon('warn')}<span>
                当前没有可执行登录的节点：请确认平台所在机器已安装 Playwright（<code class="inline">pip install playwright</code>），
                或为远程执行节点配置好浏览器环境。可用浏览器节点：${overview.browser_node_count} 个。</span></div>`
            : ''
        }
        <div class="grid cols-6" style="margin-bottom:16px">
          ${statCard('账号总数', overview ? overview.total : list.length, '参与调度的平台账号')}
          ${statCard('登录有效', overview ? overview.valid : 0, 'Cookie 可用', 'success')}
          ${statCard('登录失效', overview ? overview.invalid : 0, '需要重新登录', 'failed')}
          ${statCard('未登录', overview ? overview.unknown : 0, '还没有 Cookie', '')}
          ${statCard('即将过期', overview ? overview.expiring_soon : 0, '24 小时内到期', 'warning')}
          ${statCard('浏览器节点', overview ? overview.browser_node_count : 0, '可执行登录任务', '')}
        </div>

        <div class="toolbar">
          <input type="text" class="search" id="f-keyword" placeholder="搜索名称 / 店铺 / 账号" value="${esc(state.keyword)}">
          <select id="f-platform">
            <option value="">全部平台</option>
            ${platforms
              .map((p) => `<option value="${p.id}" ${String(state.platform_id) === String(p.id) ? 'selected' : ''}>${esc(p.name)}</option>`)
              .join('')}
          </select>
          <select id="f-status">
            <option value="">全部登录态</option>
            ${[
              ['valid', '登录有效'],
              ['invalid', '登录失效'],
              ['partial', '登录态不完整'],
              ['manual', '等待人工登录'],
              ['unknown', '未登录'],
            ]
              .map(([v, l]) => `<option value="${v}" ${state.login_status === v ? 'selected' : ''}>${l}</option>`)
              .join('')}
          </select>
          <button class="btn" id="btn-search">${icon('search', 14)} 查询</button>
          <div class="spacer"></div>
          <button class="btn primary" id="btn-new" ${editable ? '' : 'disabled'}>${icon('plus', 15)} 新增账号</button>
          <button class="btn" id="btn-import" ${editable ? '' : 'disabled'}>${icon('import', 15)} 批量导入</button>
          <button class="btn" id="btn-export">${icon('export', 15)} 导出</button>
        </div>

        <div class="card">
          <div class="card-head">
            <h3>账号列表</h3>
            <div class="actions">
              <button class="btn sm" id="btn-batch-login" ${editable ? '' : 'disabled'}>${icon('play', 13)} 批量登录选中</button>
              <button class="btn sm" id="btn-batch-manual" ${editable ? '' : 'disabled'}>${icon('eye', 13)} 人工登录选中</button>
              <button class="btn sm" id="btn-batch-check" ${editable ? '' : 'disabled'}>批量检测选中</button>
            </div>
          </div>
          <div class="card-body tight">
            <div class="table-wrap">
              <table class="tbl" style="min-width:1150px">
                <thead><tr>
                  <th style="width:34px"><input type="checkbox" id="check-all"></th>
                  <th style="min-width:150px">账号 / 店铺</th><th style="min-width:130px">平台</th>
                  <th style="min-width:110px">登录账号</th><th style="min-width:150px">登录状态</th>
                  <th style="min-width:120px">最近登录</th><th style="min-width:110px">最近检测</th>
                  <th style="width:330px">操作</th>
                </tr></thead>
                <tbody>
                  ${
                    list.length
                      ? list
                          .map(
                            (a) => `<tr>
                      <td><input type="checkbox" data-pick="${a.id}"></td>
                      <td><div class="cell-main">${esc(a.name)}</div>
                          <div class="cell-sub">${esc(a.shop_name || '未填写店铺')}</div></td>
                      <td style="white-space:normal">${esc(a.platform_name || a.platform || '-')}</td>
                      <td class="mono">${esc(a.username || '-')}
                          ${a.password_set ? '' : '<div class="cell-sub" style="color:var(--danger)">未设置密码</div>'}</td>
                      <td>${loginBadge(a)}
                          ${
                            a.cookie_expire_at
                              ? `<div class="cell-sub">过期 ${esc(a.cookie_expire_at)}</div>`
                              : ''
                          }
                          <div class="cell-sub" title="平台配置的通道 + 账号级禁用后的实际链路">通道：${esc(
                            chainTextOf(
                              platforms.find((p) => String(p.id) === String(a.platform_id)),
                              a.disabled_channels
                            )
                          )}</div></td>
                      <td>${a.last_login_at ? esc(fmtRelative(a.last_login_at)) : '<span class="cell-sub">从未登录</span>'}
                          <div class="cell-sub" title="${esc(a.last_login_msg || '')}">${esc((a.last_login_msg || '').slice(0, 28))}</div></td>
                      <td>${a.last_check_at ? esc(fmtRelative(a.last_check_at)) : '<span class="cell-sub">-</span>'}
                          <div class="cell-sub" title="${esc(a.last_check_msg || '')}">${esc((a.last_check_msg || '').slice(0, 28))}</div></td>
                      <td>
                        <button class="btn xs primary" data-login="${a.id}" ${editable ? '' : 'disabled'}>${icon('key', 13)} 登录</button>
                        <button class="btn xs" data-manual="${a.id}" ${editable ? '' : 'disabled'} title="弹出浏览器窗口，可人工处理滑块/验证码/扫码">人工</button>
                        <button class="btn xs" data-check="${a.id}" ${editable ? '' : 'disabled'}>检测</button>
                        <button class="btn xs" data-cookie="${a.id}">Cookie</button>
                        <button class="btn xs" data-subs="${a.id}">仓库${a.warehouses && a.warehouses.length ? '·' + a.warehouses.length : ''}</button>
                        <button class="btn xs" data-edit="${a.id}" ${editable ? '' : 'disabled'}>${icon('edit', 13)}</button>
                        <button class="btn xs danger" data-del="${a.id}" ${editable ? '' : 'disabled'}>${icon('trash', 13)}</button>
                      </td>
                    </tr>`
                          )
                          .join('')
                      : `<tr><td colspan="8"><div class="empty">
                           还没有平台账号。先在「平台管理」建好平台与登录步骤，再在这里按平台维护账号密码。
                         </div></td></tr>`
                  }
                </tbody>
              </table>
            </div>
          </div>
        </div>`;

      ctx.setSubtitle(`共 ${list.length} 个账号 · 登录有效 ${list.filter((a) => a.login_status === 'valid').length} 个`);

      /* ---------------- 账号编辑 ---------------- */
      const openEditor = (item) => {
        if (!platforms.length) {
          toast('请先在「平台管理」中创建平台', 'warn');
          navigate('/platforms');
          return;
        }
        openModal({
          title: item ? `编辑账号：${item.name}` : '新增平台账号',
          width: 'wide',
          body: `
            <div class="hint-bar">${icon('info')}<span>
              这里维护的是登录用的账号密码与店铺名称。保存后点击「登录」，平台会用无头浏览器自动登录并把 Cookie 保存下来，
              之后业务脚本运行时直接复用 Cookie，无需再次登录。
            </span></div>
            <div class="form-grid">
              <div class="field"><label>账号名称 <span class="required">*</span></label>
                <input type="text" data-field="name" value="${esc(item ? item.name : '')}" placeholder="例如：淘宝主账号">
                <div class="help">脚本中通过该名称引用，如 <code class="inline">{{cred:淘宝主账号}}</code> 或 <code class="inline">sp_sdk.cookies("淘宝主账号")</code></div></div>
              <div class="field"><label>所属平台 <span class="required">*</span></label>
                <select data-field="platform_id">${platforms
                  .map(
                    (p) =>
                      `<option value="${p.id}" ${
                        String(item && item.platform_id) === String(p.id) ? 'selected' : ''
                      }>${esc(p.name)}</option>`
                  )
                  .join('')}</select></div>
              <div class="field"><label>店铺名称</label>
                <input type="text" data-field="shop_name" value="${esc(item ? item.shop_name : '')}" placeholder="例如：XX旗舰店"></div>
              <div class="field"><label>登录账号</label>
                <input type="text" data-field="username" value="${esc(item ? item.username : '')}"></div>
              <div class="field"><label>登录密码${item && item.password_set ? '（留空表示不修改）' : ''}</label>
                <input type="password" data-field="password" autocomplete="new-password"></div>
              <div class="field"><label>备注</label>
                <input type="text" data-field="remark" value="${esc(item ? item.remark : '')}"></div>
              <div class="field full"><label>扩展字段</label>${extraEditor(item ? item.extra : {})}
                <div class="help">可存放子账号、二次验证、支付密码等；脚本里用 <code class="inline">sp_sdk.credential("名称", "字段名")</code> 读取</div></div>
              <div class="field full" id="dt-fields" hidden>
                <label>钉钉开放平台凭证（用于连接钉钉在线表）</label>
                <div class="form-grid">
                  <div class="field"><label>AppKey</label><input type="text" id="dt-appkey" placeholder="钉钉应用的 AppKey"></div>
                  <div class="field"><label>AppSecret</label><input type="text" id="dt-appsecret" placeholder="钉钉应用的 AppSecret"></div>
                  <div class="field"><label>OperatorId（可选）</label><input type="text" id="dt-operator" placeholder="操作人 userId，留空用应用身份"></div>
                </div>
                <div class="help">这些字段会作为「扩展字段」保存，供「接口取数 → 写入在线表」在连接在线表时自动读取。</div>
              </div>
            </div>
            <div class="row" style="margin-top:6px">
              <label class="checkline" style="margin:0"><input type="checkbox" data-field="login_headless" ${!item || item.login_headless ? 'checked' : ''}> 默认使用无头模式登录</label>
              <label class="checkline" style="margin:0"><input type="checkbox" data-field="fallback_manual_login" ${!item || item.fallback_manual_login ? 'checked' : ''}> 失败后允许降级到人工登录</label>
              <label class="checkline" style="margin:0"><input type="checkbox" data-field="auto_relogin" ${!item || item.auto_relogin ? 'checked' : ''}> 登录失效时自动重新登录</label>
              <label class="checkline" style="margin:0"><input type="checkbox" data-field="enabled" ${!item || item.enabled ? 'checked' : ''}> 启用</label>
            </div>
            <div class="card" style="margin:12px 0 0">
              <div class="card-head"><h3>该账号禁用的登录通道</h3>
                <div class="actions"><span class="cell-sub">例如：这个店铺只能用影刀流程登录，就把「自动登录」勾上禁用</span></div></div>
              <div class="card-body">
                <div class="row" style="gap:20px;flex-wrap:wrap">
                  ${CHANNEL_ORDER.map(
                    (key) => `<label class="checkline" style="margin:0">
                      <input type="checkbox" data-disable-channel="${key}"
                        ${item && (item.disabled_channels || []).includes(key) ? 'checked' : ''}>
                      禁用「${esc(CHANNEL_TEXT_FULL[key])}」</label>`
                  ).join('')}
                </div>
                <div class="help" style="margin-top:6px">
                  平台侧配置的通道顺序是：${esc(
                    (((platforms.find((p) => String(p.id) === String(item && item.platform_id)) || {}).login_channels) || [])
                      .map((c) => CHANNEL_TEXT[c] || c)
                      .join(' → ') || '自动登录 → 影刀流程 → 人工登录'
                  )}；这里勾选的通道会被跳过。
                </div>
              </div>
            </div>
            <div class="card" style="margin:12px 0 0">
              <div class="card-head"><h3>仓库切换（子账号）</h3>
                <div class="actions"><span class="cell-sub">可切仓的账号（如电商平台A）：登录时依次「选仓 → 抓 Cookie → 清 Cookie → 重登」，分别保存各仓 Cookie</span></div></div>
              <div class="card-body">
                <div id="wh-list">${((item && item.warehouses) || []).map(whRow).join('')}</div>
                <button class="btn sm" id="wh-add">${icon('plus', 14)} 添加仓库</button>
                <div class="help" style="margin-top:6px">
                  切换步骤与「登录步骤」同一套动作（goto / fill / click / click_if_exists / press / wait_for / wait_url / wait_time / check / scroll / eval / switch_tab），JSON 数组。
                  例：<code class="inline">[{"action":"click","selector":".warehouse-trigger"},{"action":"click","selector":"text=商家仓"}]</code>。
                  留空则直接抓取当前登录态的 Cookie 作为该仓库。
                </div>
              </div>
            </div>
            <div class="help" style="margin-top:8px">
              降级逻辑：上一通道失败后自动改走下一个通道（自动登录 → 影刀流程 → 人工登录），
              只有全部通道都失败才判定登录失败；关掉「失败后允许降级到人工登录」后，最后一个通道会被跳过。
            </div>`,
          footer: `<button class="btn" data-close>取消</button>
                   <button class="btn" id="ac-save-login" ${editable ? '' : 'disabled'}>保存并登录</button>
                   <button class="btn primary" id="ac-save">保存</button>`,
          onMount({ root, close }) {
            $('#ex-add', root).addEventListener('click', () => {
              $('#ex-list', root).appendChild(
                node(`<div class="kv-row" data-ex>
                  <input type="text" data-k placeholder="字段名">
                  <input type="text" data-v placeholder="字段值">
                  <button class="btn xs danger" data-remove>${icon('trash', 13)}</button>
                </div>`)
              );
            });
            $('#wh-add', root).addEventListener('click', () => {
              $('#wh-list', root).appendChild(node(whRow({ name: '' })));
            });
            root.addEventListener('click', (ev) => {
              const ex = ev.target.closest('[data-remove]');
              if (ex) ex.closest('[data-ex]').remove();
              const wh = ev.target.closest('[data-wh-remove]');
              if (wh) wh.closest('[data-wh]').remove();
            });
            // 钉钉平台：显示 AppKey/AppSecret 专属字段，并从已存扩展字段预填
            const dtFields = $('#dt-fields', root);
            const syncDtFields = () => {
              const pid = $(`[data-field="platform_id"]`, root).value;
              const isDt = !!(platforms || []).find((p) => String(p.id) === String(pid) && p.code === 'dingtalk');
              if (dtFields) dtFields.hidden = !isDt;
            };
            $(`[data-field="platform_id"]`, root).addEventListener('change', syncDtFields);
            syncDtFields();
            if (dtFields && !dtFields.hidden && item) {
              const ex = item.extra || {};
              $('#dt-appkey', root).value = ex.app_key || '';
              $('#dt-appsecret', root).value = ex.app_secret || '';
              $('#dt-operator', root).value = ex.operator_id || '';
            }
            const collect = () => {
              const value = (name) => $(`[data-field="${name}"]`, root).value.trim();
              return {
                name: value('name'),
                platform_id: value('platform_id'),
                shop_name: value('shop_name'),
                username: value('username'),
                remark: value('remark'),
                password: $(`[data-field="password"]`, root).value,
                extra: (() => {
                  const pid = $(`[data-field="platform_id"]`, root).value;
                  const pl = (platforms || []).find((p) => String(p.id) === String(pid));
                  const ex = collectExtra(root);
                  if (pl && pl.code === 'dingtalk') {
                    ex.app_key = $(`#dt-appkey`, root).value.trim();
                    ex.app_secret = $(`#dt-appsecret`, root).value.trim();
                    ex.operator_id = $(`#dt-operator`, root).value.trim();
                  }
                  return ex;
                })(),
                warehouses: collectWarehouses(root),
                login_headless: $(`[data-field="login_headless"]`, root).checked,
                fallback_manual_login: $(`[data-field="fallback_manual_login"]`, root).checked,
                disabled_channels: CHANNEL_ORDER.filter((key) => {
                  const box = $(`[data-disable-channel="${key}"]`, root);
                  return box && box.checked;
                }),
                auto_relogin: $(`[data-field="auto_relogin"]`, root).checked,
                enabled: $(`[data-field="enabled"]`, root).checked,
              };
            };
            const save = async () => {
              const payload = collect();
              if (!payload.name) {
                toast('请填写账号名称', 'warn');
                return null;
              }
              try {
                const saved = item
                  ? await api.put('/api/credentials/' + item.id, payload)
                  : await api.post('/api/credentials', payload);
                return saved;
              } catch (err) {
                toast(err.message, 'error');
                return null;
              }
            };
            $('#ac-save', root).addEventListener('click', async () => {
              const saved = await save();
              if (saved) {
                close();
                toast('已保存', 'success');
                load();
              }
            });
            $('#ac-save-login', root).addEventListener('click', async () => {
              const saved = await save();
              if (!saved) return;
              close();
              load();
              try {
                const run = await api.post(`/api/accounts/${saved.id}/login`, { headless: saved.login_headless });
                toast(`已发起登录任务 #${run.id}${run.target_hint ? '：' + run.target_hint : ''}`, 'success', 7000);
                navigate('/runs/' + run.id);
              } catch (err) {
                toast(err.message, 'error');
              }
            });
          },
        });
      };

      /* ---------------- Cookie 与登录记录 ---------------- */
      const openCookie = async (account) => {
        const [cookie, runs] = await Promise.all([
          api.get(`/api/accounts/${account.id}/cookie`),
          api.get(`/api/accounts/${account.id}/runs?limit=10`).catch(() => []),
        ]);
        openModal({
          title: `登录信息：${account.name}`,
          width: 'wide',
          body: `
            <dl class="desc">
              <dt>平台 / 店铺</dt><dd>${esc(account.platform_name || account.platform || '-')} ${esc(account.shop_name || '')}</dd>
              <dt>登录状态</dt><dd>${loginBadge(account)}</dd>
              <dt>获取通道</dt><dd>${esc(
                chainTextOf(
                  platforms.find((p) => String(p.id) === String(account.platform_id)),
                  account.disabled_channels
                )
              )}</dd>
              <dt>Cookie 数量</dt><dd>${cookie.count} 个</dd>
              <dt>Cookie 域名</dt><dd>${cookie.domains.map((d) => `<span class="tag">${esc(d)}</span>`).join('') || '-'}</dd>
              <dt>最近更新</dt><dd>${esc(cookie.updated_at || '-')}</dd>
              <dt>过期时间</dt><dd>${esc(cookie.expire_at || '会话级（关闭浏览器即失效）')}</dd>
              <dt>Cookie 名称</dt><dd>${cookie.names.map((n) => `<span class="tag">${esc(n)}</span>`).join('') || '-'}</dd>
            </dl>
            <div class="field" style="margin-top:14px"><label>Cookie 请求头（业务脚本会自动带上）</label>
              <textarea rows="3" readonly>${esc(cookie.cookie_string)}</textarea></div>
            <div class="card" style="margin-top:16px">
              <div class="card-head"><h3>最近登录 / 检测记录</h3></div>
              <div class="card-body tight"><div class="table-wrap"><table class="tbl">
                <thead><tr><th>类型</th><th>通道</th><th>状态</th><th>结果</th><th>时间</th><th></th></tr></thead>
                <tbody>${
                  runs.length
                    ? runs
                        .map(
                          (r) => `<tr>
                      <td>${r.kind === 'login' ? '登录' : '检测'}</td>
                      <td>${r.kind === 'login' ? channelBadge(r) : '<span class="cell-sub">-</span>'}</td>
                      <td>${statusBadge(r.status)}</td>
                      <td class="ellipsis cell-sub">${esc(r.result ? JSON.stringify(r.result).slice(0, 80) : r.error || '-')}</td>
                      <td class="mono">${esc(r.started_at || r.queued_at || '')}</td>
                      <td><button class="btn xs" data-gorun="${r.id}">日志</button></td>
                    </tr>`
                        )
                        .join('')
                    : '<tr><td colspan="6"><div class="empty">暂无记录</div></td></tr>'
                }</tbody></table></div></div>
            </div>`,
          footer: `<button class="btn" id="ck-ensure" ${editable ? '' : 'disabled'}>${icon('key', 14)} 按链路获取 Cookie</button>
                   <button class="btn" id="ck-copy">${icon('copy', 14)} 复制 Cookie</button>
                   <button class="btn" id="ck-download">${icon('download', 14)} 下载 JSON</button>
                   <button class="btn danger" id="ck-clear" ${editable ? '' : 'disabled'}>清空 Cookie</button>
                   <button class="btn" data-close>关闭</button>`,
          onMount({ root, close }) {
            $('#ck-ensure', root).addEventListener('click', async () => {
              const button = $('#ck-ensure', root);
              button.disabled = true;
              try {
                const data = await api.post(`/api/accounts/${account.id}/ensure-cookie`, {});
                const result = data.result || {};
                toast(result.message || '已处理', result.ready ? 'success' : 'warn', 7000);
                close();
                load();
                if (result.login_run) navigate('/runs/' + result.login_run);
              } catch (err) {
                toast(err.message, 'error');
              } finally {
                button.disabled = false;
              }
            });
            $('#ck-copy', root).addEventListener('click', () => copyText(cookie.cookie_string));
            $('#ck-download', root).addEventListener('click', () =>
              download(`/api/accounts/${account.id}/cookie/export`, `cookies_${account.name}.json`)
            );
            $('#ck-clear', root).addEventListener('click', async () => {
              const ok = await confirmBox('清空后该账号需要重新登录才能取数，确定？', { danger: true, okText: '清空' });
              if (!ok) return;
              await api.post(`/api/accounts/${account.id}/clear-cookie`);
              close();
              toast('已清空', 'success');
              load();
            });
            root.querySelectorAll('[data-gorun]').forEach((btn) =>
              btn.addEventListener('click', () => {
                close();
                navigate('/runs/' + btn.dataset.gorun);
              })
            );
          },
        });
      };

      /* ---------------- 仓库子账号 ---------------- */
      const openManualCookie = (account, sub) => {
        openModal({
          title: `粘贴 Cookie：${sub.warehouse || sub.shop_name || sub.name}`,
          body: `<div class="field"><label>Cookie 字符串</label>
            <textarea id="sc-text" rows="5" placeholder="a=1; b=2; ..."></textarea>
            <div class="help">自动切仓不方便时的兜底：在浏览器里切到该仓库后，从开发者工具复制 Cookie 请求头粘贴到这里。</div></div>`,
          footer: `<button class="btn" data-close>取消</button><button class="btn primary" id="sc-ok">保存</button>`,
          onMount({ root, close }) {
            $('#sc-ok', root).addEventListener('click', async () => {
              const text = $('#sc-text', root).value.trim();
              if (!text) {
                toast('请粘贴 Cookie', 'warn');
                return;
              }
              try {
                await api.post(`/api/accounts/${account.id}/subs/${sub.id}/cookie`, { cookie_string: text });
                toast('已保存', 'success');
                close();
                load();
              } catch (err) {
                toast(err.message, 'error');
              }
            });
          },
        });
      };

      const openSubs = async (account) => {
        let data;
        try {
          data = await api.get(`/api/accounts/${account.id}`);
        } catch (err) {
          toast(err.message, 'error');
          return;
        }
        const subs = data.subs || [];
        const whs = data.warehouses || [];
        openModal({
          title: `仓库子账号：${account.name}`,
          width: 'wide',
          body: `
            <div class="hint-bar">${icon('info')}<span>
              该账号配置了 ${whs.length} 个仓库。点「登录」时会依次「选仓 → 抓 Cookie → 清 Cookie → 重登」，
              分别抓取各仓 Cookie 存为下面的子账号；取数管道运行时会对每个子账号各跑一遍（并行）。
            </span></div>
            <div style="margin:10px 0">${
              whs.length
                ? whs.map((w) => `<span class="tag">${esc(w.name)}</span>`).join('')
                : '<span class="cell-sub">还没有配置仓库，请在「编辑」里添加。</span>'
            }</div>
            <div class="table-wrap"><table class="tbl">
              <thead><tr><th>仓库</th><th>登录状态</th><th>Cookie</th><th>最近更新</th><th style="width:190px">操作</th></tr></thead>
              <tbody>${
                subs.length
                  ? subs
                      .map(
                        (s) => `<tr>
                    <td><div class="cell-main">${esc(s.warehouse || s.shop_name || s.name)}</div></td>
                    <td>${LOGIN_BADGE[s.login_status] || LOGIN_BADGE.unknown}</td>
                    <td>${s.cookie_count || 0} 个</td>
                    <td>${s.cookie_updated_at ? esc(fmtRelative(s.cookie_updated_at)) : '<span class="cell-sub">-</span>'}</td>
                    <td>
                      <button class="btn xs" data-sub-cookie="${s.id}">粘贴 Cookie</button>
                      <button class="btn xs danger" data-sub-del="${s.id}">删除</button>
                    </td>
                  </tr>`
                      )
                      .join('')
                  : '<tr><td colspan="5"><div class="empty">还没有子账号。点该账号的「登录」即可抓取各仓库 Cookie。</div></td></tr>'
              }</tbody></table></div>`,
          footer: `<button class="btn" id="sub-sync">${icon('import', 14)} 从 Cookie 表同步子账号</button>
                   <button class="btn" data-close>关闭</button>`,
          onMount({ root, close }) {
            $('#sub-sync', root).addEventListener('click', async () => {
              try {
                await api.post(`/api/accounts/${account.id}/sync-subs`);
                toast('已从 Cookie 表同步仓库子账号', 'success');
                close();
                openSubs(account);
                load();
              } catch (err) {
                toast(err.message, 'error');
              }
            });
            root.querySelectorAll('[data-sub-del]').forEach((btn) =>
              btn.addEventListener('click', async () => {
                const ok = await confirmBox('删除该仓库子账号？', { danger: true, okText: '删除' });
                if (!ok) return;
                await api.del(`/api/accounts/${account.id}/subs/${btn.dataset.subDel}`);
                toast('已删除', 'success');
                close();
                openSubs(account);
                load();
              })
            );
            root.querySelectorAll('[data-sub-cookie]').forEach((btn) =>
              btn.addEventListener('click', () => {
                const sub = subs.find((x) => String(x.id) === btn.dataset.subCookie);
                if (sub) openManualCookie(account, sub);
              })
            );
          },
        });
      };

      /* ---------------- 批量 ---------------- */
      const picked = () => $$('[data-pick]').filter((el) => el.checked).map((el) => Number(el.dataset.pick));
      const batch = async (mode, headless) => {
        const ids = picked();
        if (!ids.length) {
          toast('请先勾选账号', 'warn');
          return;
        }
        try {
          const result = await api.post(`/api/accounts/${mode === 'login' ? 'batch-login' : 'batch-check'}`, {
            account_ids: ids,
            headless,
          });
          const label = mode === 'login' ? (headless === false ? '人工登录' : '登录') : '登录态检测';
          toast(
            `已发起 ${result.created.length} 个${label}任务${
              result.failed.length ? `；${result.failed.length} 个未发起：${result.failed[0].reason}` : ''
            }`,
            result.failed.length ? 'warn' : 'success',
            7000
          );
          load();
        } catch (err) {
          toast(err.message, 'error');
        }
      };

      $('#check-all', container).addEventListener('change', (ev) => {
        $$('[data-pick]').forEach((el) => {
          el.checked = ev.target.checked;
        });
      });
      $('#btn-batch-login', container).addEventListener('click', () => batch('login', true));
      $('#btn-batch-manual', container).addEventListener('click', async () => {
        const ok = await confirmBox(
          '人工登录会在服务器上弹出浏览器窗口，请到那台机器上完成滑块 / 验证码 / 扫码。是否继续？',
          { okText: '开始' }
        );
        if (ok) batch('login', false);
      });
      $('#btn-batch-check', container).addEventListener('click', () => batch('check'));

      $('#btn-search', container).addEventListener('click', () => {
        state = {
          keyword: $('#f-keyword', container).value.trim(),
          platform_id: $('#f-platform', container).value,
          login_status: $('#f-status', container).value,
        };
        load();
      });
      $('#f-keyword', container).addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') $('#btn-search', container).click();
      });

      $('#btn-new', container).addEventListener('click', () => openEditor(null));
      container.querySelectorAll('[data-edit]').forEach((btn) =>
        btn.addEventListener('click', () => openEditor(list.find((a) => String(a.id) === btn.dataset.edit)))
      );
      container.querySelectorAll('[data-login]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const account = list.find((a) => String(a.id) === btn.dataset.login);
          try {
            const run = await api.post(`/api/accounts/${account.id}/login`, { headless: account.login_headless });
            const hint = run.target_hint ? `：${run.target_hint}` : '';
            const tip = account.login_headless && account.fallback_manual_login !== false
              ? '（若登录失败会自动弹出浏览器窗口转人工登录）'
              : '';
            const wh = (account.warehouses || []).length;
            const whTip = wh ? `（将依次切换并抓取 ${wh} 个仓库的 Cookie）` : '';
            toast(`已发起登录任务 #${run.id}${hint}${tip}${whTip}`, 'success', 7000);
            navigate('/runs/' + run.id);
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
      container.querySelectorAll('[data-manual]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const ok = await confirmBox(
            '人工登录会在服务器上弹出浏览器窗口（非无头模式），适合处理滑块、短信验证码、扫码。是否继续？',
            { okText: '开始' }
          );
          if (!ok) return;
          try {
            const run = await api.post(`/api/accounts/${btn.dataset.manual}/login`, { headless: false });
            toast(`已发起人工登录任务 #${run.id}${run.target_hint ? '：' + run.target_hint : ''}`, 'success', 8000);
            navigate('/runs/' + run.id);
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
      container.querySelectorAll('[data-check]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          try {
            const run = await api.post(`/api/accounts/${btn.dataset.check}/check`);
            toast(`已发起登录态检测 #${run.id}`, 'success');
            navigate('/runs/' + run.id);
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
      container.querySelectorAll('[data-cookie]').forEach((btn) =>
        btn.addEventListener('click', () => openCookie(list.find((a) => String(a.id) === btn.dataset.cookie)))
      );
      container.querySelectorAll('[data-subs]').forEach((btn) =>
        btn.addEventListener('click', () => openSubs(list.find((a) => String(a.id) === btn.dataset.subs)))
      );
      container.querySelectorAll('[data-del]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const account = list.find((a) => String(a.id) === btn.dataset.del);
          const ok = await confirmBox(`删除账号「${esc(account.name)}」？引用它的脚本会执行失败。`, {
            danger: true,
            okText: '删除',
          });
          if (!ok) return;
          await api.del('/api/credentials/' + account.id);
          toast('已删除', 'success');
          load();
        })
      );

      $('#btn-export', container).addEventListener('click', () => download('/api/credentials/export', '平台账号.csv'));
      const fullBtn = null;
      void fullBtn;
      if (admin) {
        const btn = node('<button class="btn" id="btn-export-full">导出(含密码)</button>');
        $('#btn-export', container).after(btn);
        btn.addEventListener('click', async () => {
          const ok = await confirmBox('导出文件将包含明文密码，请确认在安全环境下操作。', {
            danger: true,
            okText: '继续导出',
          });
          if (ok) download('/api/credentials/export?with_password=1', '平台账号_含密码.csv');
        });
      }

      $('#btn-import', container).addEventListener('click', () => {
        openModal({
          title: '批量导入平台账号',
          width: 'wide',
          body: `<div class="hint-bar">${icon('info')}<span>
              从 Excel 复制粘贴：表头 <code class="inline">名称,平台,店铺,账号,密码,备注</code>，
              额外列自动存为扩展字段。名称相同会被更新；导入后请到列表里设置「所属平台」并执行登录。
            </span></div>
            <div class="field"><label>CSV 内容</label>
              <textarea id="imp-text" rows="12" placeholder="名称,平台,店铺,账号,密码,备注&#10;淘宝主账号,淘宝,旗舰店,shop001,pass123,主店铺"></textarea></div>`,
          footer: `<button class="btn" data-close>取消</button><button class="btn primary" id="imp-ok">导入</button>`,
          onMount({ root, close }) {
            $('#imp-ok', root).addEventListener('click', async () => {
              try {
                const result = await api.post('/api/credentials/import', { text: $('#imp-text', root).value });
                close();
                toast(`导入完成：新增 ${result.created} 个，更新 ${result.updated} 个`, 'success');
                load();
              } catch (err) {
                toast(err.message, 'error');
              }
            });
          },
        });
      });
    }

    function statCard(label, value, foot, tone) {
      const color =
        tone === 'success'
          ? 'var(--success)'
          : tone === 'failed'
          ? 'var(--danger)'
          : tone === 'warning'
          ? 'var(--warning)'
          : 'var(--gray-900)';
      return `<div class="stat"><div class="label">${esc(label)}</div>
        <div class="value" style="color:${color}">${esc(value)}</div>
        <div class="foot">${esc(foot)}</div></div>`;
    }

    await load();
    const timer = setInterval(() => {
      const active = current.some((a) => a.login_status === 'logging');
      if (active && !document.querySelector('.modal-mask')) load();
    }, 6000);
    return () => clearInterval(timer);
  },
};
