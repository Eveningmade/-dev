/* 登录平台管理：登录步骤、成功判定、登录态检测、Cookie 过滤 */
import { api, canEdit } from '../api.js';
import {
  $,
  $$,
  CHANNEL_ORDER,
  CHANNEL_TEXT,
  CHANNEL_TEXT_FULL,
  confirmBox,
  esc,
  icon,
  openModal,
  parseJsonSafe,
  toast,
} from '../ui.js';
import { navigate } from '../router.js';

const YINGDAO_MODE_TEXT = {
  openapi: '影刀开放接口（推荐）',
  http: '通用 HTTP 调用',
};

/** 影刀通道配置状态徽标（列表页用） */
function yingdaoBadge(api) {
  const config = api || {};
  const mode = config.mode || (config.access_key_id || config.schedule_uuid ? 'openapi' : 'http');
  if (mode === 'openapi') {
    // 应用 robotUuid 可留空（按任务里编排的默认应用执行），有任务/应用 uuid 就算配好了
    if (config.schedule_uuid || config.robot_uuid) {
      return ' · <span class="badge plain primary">影刀开放接口</span>';
    }
    if (config.access_key_id) return ' · <span class="badge plain warn">影刀配置不完整</span>';
    return '';
  }
  return config.url ? ' · <span class="badge plain primary">影刀 HTTP</span>' : '';
}

const HTTP_FIELDS = [
  ['url', '调用地址', 'http://127.0.0.1:9000/api/flow/login'],
  ['method', '请求方法', 'POST'],
  ['body_type', '请求体类型', 'json / form / raw'],
  ['retry', '失败重试次数', '1'],
  ['success_path', '成功判定路径', 'code'],
  ['success_value', '成功判定值', '0'],
  ['message_path', '失败提示路径', 'message'],
];

const OPENAPI_FIELDS = [
  ['domain', '调用域名', 'https://api.yingdao.com（专有云填自己的）'],
  ['access_key_id', 'accessKeyId', '影刀控制台 → 开放接口 里创建的 AppKey'],
  ['schedule_uuid', '任务 scheduleUuid', '影刀控制台 → 任务管理 → 右键获取'],
  ['robot_uuid', '应用 robotUuid（可留空）', '留空=按任务里已编排的默认应用与运行参数执行'],
  ['account_name', '影刀账号名（直接启动应用时填）', ''],
  ['output_param', '取 Cookie 的输出参数名', '留空=自动按 cookies/cookie/data 等常见名找'],
  ['output_path', '输出参数所在路径', 'robotParams.outputs'],
  ['poll_interval', '轮询间隔(秒)', '5'],
  ['run_timeout', '应用运行超时(秒，0=不限制)', '0'],
];

const SHARED_FIELDS = [
  ['timeout', '等待/请求超时(秒)', '600'],
  ['cookie_path', 'Cookie 数组路径', 'data.cookies'],
  ['cookie_string_path', 'Cookie 字符串路径', 'data.cookie_string'],
  ['expire_minutes', 'Cookie 有效期(分钟，可留空)', ''],
];

function fieldHtml(api, [key, label, placeholder]) {
  const value = key === 'verify_ssl' ? api[key] !== false : api[key];
  return `<div class="field"><label>${esc(label)}</label>
    <input type="text" data-yd="${key}" value="${esc(value === undefined || value === null ? '' : value)}"
      placeholder="${esc(placeholder)}"></div>`;
}

/** 影刀通道配置：开放接口 / 通用 HTTP 两种接入方式 */
function yingdaoFormHtml(api_) {
  const api = api_ || {};
  // 没显式声明时按已有配置推断：有 AppKey/任务 uuid → 开放接口；只有调用地址 → 通用 HTTP；都没有则默认开放接口
  const mode =
    api.mode === 'http' || api.mode === 'openapi'
      ? api.mode
      : api.access_key_id || api.schedule_uuid
      ? 'openapi'
      : api.url
      ? 'http'
      : 'openapi';
  const secretHint = api.access_key_secret_set
    ? `已保存（${esc(api.access_key_secret_masked || '已加密')}），留空表示不修改`
    : '影刀控制台 → 开放接口 里创建的 AppSecret（加密保存，接口不回显）';
  return `<div class="form-grid">
      <div class="field"><label>接入方式</label>
        <select data-yd="mode">
          ${Object.entries(YINGDAO_MODE_TEXT)
            .map(([value, text]) => `<option value="${value}" ${mode === value ? 'selected' : ''}>${esc(text)}</option>`)
            .join('')}
        </select>
        <div class="help">开放接口：平台直接调影刀云（AppKey + 任务 uuid）；通用 HTTP：调用任意返回 Cookie 的接口</div></div>
    </div>

    <div data-yd-pane="openapi" ${mode === 'openapi' ? '' : 'hidden'}>
      <div class="form-grid">
        ${OPENAPI_FIELDS.map((item) => fieldHtml(api, item)).join('')}
      </div>
      <div class="form-grid">
        <div class="field"><label>accessKeySecret</label>
          <input type="password" data-yd="access_key_secret" value="" autocomplete="new-password"
            placeholder="${secretHint}">
          <div class="help">留空=沿用已保存的密钥；更换密钥时直接填新的即可</div></div>
        <div class="field"><label>启动方式</label>
          <select data-yd="start_api">
            <option value="task" ${(api.start_api || 'task') === 'task' ? 'selected' : ''}>启动调度任务（task/start，推荐）</option>
            <option value="job" ${api.start_api === 'job' ? 'selected' : ''}>直接启动应用（job/start，需填账号名）</option>
          </select>
          <div class="help">一般用「启动调度任务」：影刀控制台里先建好任务并编排应用与机器人</div></div>
        <div class="field"><label>调用带幂等 uuid</label>
          <select data-yd="idempotent">
            <option value="true" ${api.idempotent !== false ? 'selected' : ''}>是（网络重试不会重复触发）</option>
            <option value="false" ${api.idempotent === false ? 'selected' : ''}>否</option>
          </select></div>
        <div class="field"><label>校验 HTTPS 证书</label>
          <select data-yd="verify_ssl">
            <option value="true" ${api.verify_ssl !== false ? 'selected' : ''}>校验（推荐）</option>
            <option value="false" ${api.verify_ssl === false ? 'selected' : ''}>不校验（自签名证书时用）</option>
          </select></div>
      </div>
      <div class="form-grid">
        <div class="field full"><label>应用运行参数（JSON 数组，name/value/type）</label>
          <textarea data-yd-json="params" rows="7">${esc(
            JSON.stringify(
              api.params || [
                { name: 'username', value: '{{username}}', type: 'str' },
                { name: 'password', value: '{{password}}', type: 'str' },
                { name: 'shop_name', value: '{{shop_name}}', type: 'str' },
                { name: 'platform_code', value: '{{platform_code}}', type: 'str' },
              ],
              null,
              2
            )
          )}</textarea>
          <div class="help">
            这些参数会发给影刀应用；<code class="inline">{{username}}</code> <code class="inline">{{password}}</code>
            <code class="inline">{{shop_name}}</code> <code class="inline">{{platform_code}}</code>
            <code class="inline">{{account_name}}</code> <code class="inline">{{timestamp}}</code> 会被替换成实际值。
            影刀建议单次参数合计不超过 8000 字符
          </div></div>
      </div>
      <div class="hint-bar" style="margin:8px 0 0">${icon('info')}<span>
        流程跑完后，平台从 <code class="inline">job/query</code> 的
        <code class="inline">robotParams.outputs</code> 里取 Cookie：输出值可以是 Cookie 字符串，
        也可以是「含 cookies / cookie_string 字段的 JSON 字符串」。任务日志里能看到完整调用与轮询过程。
      </span></div>
    </div>

    <div data-yd-pane="http" ${mode === 'http' ? '' : 'hidden'}>
      <div class="form-grid">
        ${HTTP_FIELDS.map((item) => fieldHtml(api, item)).join('')}
        ${fieldHtml(api, ['verify_ssl', '校验 HTTPS 证书（true/false）', 'true'])}
      </div>
      <div class="form-grid">
        <div class="field full"><label>请求体（JSON，占位符：{{username}} {{password}} {{shop_name}} {{platform_code}} {{timestamp}}）</label>
          <textarea data-yd-json="body" rows="6">${esc(JSON.stringify(api.body || {}, null, 2))}</textarea>
          <div class="help">平台会把这些参数发给影刀流程；影刀流程登录成功后按下面的「Cookie 路径」把 Cookie 返回即可</div></div>
        <div class="field full"><label>附加请求头（JSON，可留空）</label>
          <textarea data-yd-json="headers" rows="3">${esc(JSON.stringify(api.headers || {}, null, 2))}</textarea></div>
      </div>
    </div>

    <div class="form-grid" style="margin-top:10px">
      ${SHARED_FIELDS.map((item) => fieldHtml(api, item)).join('')}
    </div>`;
}

function collectYingdao(root) {
  const api = {};
  const numbers = ['timeout', 'retry', 'expire_minutes', 'poll_interval', 'run_timeout'];
  const booleans = ['verify_ssl', 'idempotent'];
  $$('[data-yd]', root).forEach((el) => {
    const key = el.dataset.yd;
    const text = el.value.trim();
    if (text === '') return;
    if (numbers.includes(key)) api[key] = Number(text);
    else if (booleans.includes(key)) api[key] = text !== 'false';
    else api[key] = text;
  });
  $$('[data-yd-json]', root).forEach((el) => {
    const key = el.dataset.ydJson;
    const text = el.value.trim();
    if (!text) return;
    const parsed = parseJsonSafe(text, null);
    if (parsed === null) throw new Error(`「${key === 'body' ? '请求体' : key === 'headers' ? '附加请求头' : '应用运行参数'}」不是合法的 JSON`);
    api[key] = parsed;
  });
  return api;
}

const ACTIONS = {
  goto: [{ key: 'url', label: '地址' }],
  fill: [{ key: 'selector', label: '选择器' }, { key: 'value', label: '填入内容' }],
  type: [{ key: 'selector', label: '选择器' }, { key: 'value', label: '填入内容' }, { key: 'delay', label: '间隔(ms)' }],
  click: [{ key: 'selector', label: '选择器' }, { key: 'timeout', label: '超时(ms)' }],
  click_if_exists: [{ key: 'selector', label: '选择器' }],
  press: [{ key: 'key', label: '按键' }],
  wait_for: [{ key: 'selector', label: '等待元素' }, { key: 'timeout', label: '超时(ms)' }],
  wait_url: [{ key: 'value', label: '地址包含' }, { key: 'timeout', label: '超时(ms)' }],
  wait_time: [{ key: 'seconds', label: '等待秒数' }],
  check: [{ key: 'selector', label: '断言元素' }],
  scroll: [{ key: 'pixels', label: '滚动像素' }],
  eval: [{ key: 'script', label: 'JS 表达式' }, { key: 'save_as', label: '结果变量名' }],
  switch_tab: [{ key: 'index', label: '标签页序号' }],
  wait_manual: [{ key: 'message', label: '提示文案' }, { key: 'timeout', label: '等待(ms)' }],
};

const ACTION_LABEL = {
  goto: '打开地址',
  fill: '填入文本',
  type: '模拟输入',
  click: '点击元素',
  click_if_exists: '存在则点击',
  press: '按键',
  wait_for: '等待元素出现',
  wait_url: '等待地址跳转',
  wait_time: '固定等待',
  check: '断言元素',
  scroll: '滚动页面',
  eval: '执行 JS',
  switch_tab: '切换标签页',
  wait_manual: '等待人工（滑块/验证码/扫码）',
};

const TEMPLATE_HINT = {
  '{{account.username}}': '登录账号',
  '{{account.password}}': '登录密码',
  '{{account.shop_name}}': '店铺名称',
  '{{account.extra.字段名}}': '账号扩展字段',
  '{{platform.login_url}}': '平台登录地址',
};

function stepsEditorHtml(steps) {
  return `<div id="steps-list">
      ${
        steps.length
          ? steps.map((step, index) => stepRowHtml(step, index, steps.length)).join('')
          : '<div class="cell-sub" style="padding:12px 0">还没有步骤，点击下方「添加步骤」开始配置</div>'
      }
    </div>
    <div class="row" style="margin-top:10px">
      <button class="btn sm" id="step-add">${icon('plus', 14)} 添加步骤</button>
      <button class="btn sm" id="step-json">JSON 模式</button>
      <span class="cell-sub">可用变量：${Object.entries(TEMPLATE_HINT)
        .map(([k, v]) => `<code class="inline" title="${esc(v)}">${esc(k)}</code>`)
        .join(' ')}</span>
    </div>`;
}

function stepRowHtml(step, index, total) {
  const action = step.action || 'fill';
  const fields = ACTIONS[action] || [];
  return `<div class="step-row" data-step="${index}" style="display:flex;gap:8px;align-items:flex-start;padding:8px;border:1px solid var(--gray-200);border-radius:8px;margin-bottom:8px;background:#fff">
      <div style="width:26px;text-align:center;color:var(--gray-400);font-size:12px;padding-top:8px">${index + 1}</div>
      <select data-skey="action" style="width:150px">
        ${Object.keys(ACTIONS)
          .map((key) => `<option value="${key}" ${key === action ? 'selected' : ''}>${esc(ACTION_LABEL[key] || key)}</option>`)
          .join('')}
      </select>
      <div style="flex:1;display:grid;grid-template-columns:repeat(${Math.max(1, Math.min(3, fields.length))},minmax(0,1fr));gap:8px">
        ${fields
          .map(
            (field) => `<input type="text" data-skey="${field.key}" placeholder="${esc(field.label)}"
              value="${esc(step[field.key] === undefined ? '' : step[field.key])}" title="${esc(field.label)}">`
          )
          .join('')}
      </div>
      <label class="checkline" style="margin:0;padding-top:8px;font-size:12px">
        <input type="checkbox" data-skey="optional" ${step.optional ? 'checked' : ''}> 可选
      </label>
      <button class="btn xs" data-move="-1" ${index === 0 ? 'disabled' : ''} title="上移">↑</button>
      <button class="btn xs" data-move="1" ${index === total - 1 ? 'disabled' : ''} title="下移">↓</button>
      <button class="btn xs danger" data-remove="${index}">${icon('trash', 13)}</button>
    </div>`;
}

function collectSteps(root, steps) {
  const list = [];
  $$('[data-step]', root).forEach((row) => {
    const index = Number(row.dataset.step);
    const base = steps[index] || {};
    const item = { ...base };
    $$('[data-skey]', row).forEach((el) => {
      const key = el.dataset.skey;
      if (el.type === 'checkbox') item[key] = el.checked;
      else if (el.value !== '') item[key] = el.value;
    });
    if (!item.action) item.action = 'fill';
    list.push(item);
  });
  return list;
}

function checkConfigHtml(config) {
  const type = config.type || 'http';
  return `<div class="form-grid">
      <div class="field"><label>检测方式</label>
        <select id="ck-type">
          <option value="http" ${type === 'http' ? 'selected' : ''}>HTTP 请求（推荐，快）</option>
          <option value="browser" ${type === 'browser' ? 'selected' : ''}>无头浏览器打开页面</option>
          <option value="cookie" ${type === 'cookie' ? 'selected' : ''}>仅检查本地 Cookie</option>
        </select>
        <div class="help">优先使用 HTTP：请求一个需要登录的接口/页面并判断返回内容</div></div>
      <div class="field"><label>检测地址</label>
        <input type="text" id="ck-url" value="${esc(config.url || '')}" placeholder="https://xxx/api/user/info"></div>
      <div class="field"><label>期望状态码</label>
        <input type="number" id="ck-status" value="${esc(config.status || 200)}"></div>
      <div class="field"><label>页面需包含</label>
        <input type="text" id="ck-expect" value="${esc(config.expect || '')}" placeholder="登录有效时才会出现的文字"></div>
      <div class="field"><label>页面不能包含（失效特征）</label>
        <input type="text" id="ck-not" value="${esc(config.not_expect || '')}" placeholder="如 请登录 / login"></div>
      <div class="field"><label>浏览器检测用选择器 / 期望地址</label>
        <input type="text" id="ck-selector" value="${esc(config.selector || '')}" placeholder=".user-name"></div>
      <div class="field"><label>关键 Cookie 名</label>
        <input type="text" id="ck-name" value="${esc(config.name || '')}" placeholder="如 session"></div>
    </div>
    <div class="help">HTTP 方式下的「检测地址」建议填一个登录后才有数据的接口；失效特征是最灵敏的判断条件。</div>`;
}

function collectCheckConfig(root) {
  const value = (id) => ($(id, root) ? $(id, root).value.trim() : '');
  const status = value('#ck-status');
  return {
    type: value('#ck-type') || 'http',
    url: value('#ck-url'),
    status: status ? Number(status) : undefined,
    expect: value('#ck-expect'),
    not_expect: value('#ck-not'),
    selector: value('#ck-selector'),
    name: value('#ck-name'),
  };
}

export default {
  title: '平台管理',
  async render(container, args, ctx) {
    let env = { browser: { playwright: false, channels: [], message: '' } };
    let meta = { channels: [], default_chain: ['auto', 'yingdao', 'manual'], yingdao_api_default: {} };
    // 全局影刀凭据（系统设置 → 集成凭据）：平台侧 AppKey/Secret 可以留空，这里只用来提示
    let globalYingdao = { ready: false };
    let editing = null;

    async function load() {
      const [platforms, reference, overview, platformMeta, yingdaoIntegration] = await Promise.all([
        api.get('/api/platforms'),
        api.get('/api/platforms/step-reference'),
        api.get('/api/accounts/overview').catch(() => null),
        api.get('/api/platforms/meta').catch(() => null),
        api.get('/api/integrations/yingdao').catch(() => null),
      ]);
      env = reference;
      if (platformMeta && platformMeta.channels) meta = platformMeta;
      if (yingdaoIntegration) globalYingdao = yingdaoIntegration;
      const editable = canEdit();
      const browser = reference.browser || {};
      const browserOk = browser.playwright && (browser.channels || []).length > 0;

      container.innerHTML = `
        ${
          browserOk
            ? ''
            : `<div class="hint-bar danger">${icon('warn')}<span>
                未检测到可用的无头浏览器环境，登录任务无法执行。请在平台所在机器执行
                <code class="inline">pip install playwright</code> 后重启服务（无需下载浏览器内核，可直接使用系统 Edge / Chrome）。
                当前提示：${esc(browser.message || '-')}</span></div>`
        }
        <div class="hint-bar">${icon('info')}<span>
          登录与取数分离：这里为每个平台配置一次登录规则（填写账号密码、点击登录、等待跳转）与
          <b>获取 Cookie 的登录通道</b>（自动登录 → 影刀流程 → 人工登录，逐级降级），
          平台账号页中维护各平台下的账号，由平台自动登录并保存 Cookie，
          业务脚本运行时直接复用 Cookie 调取数接口，不再重复登录。
        </span></div>

        <div class="toolbar">
          <button class="btn primary" id="p-new" ${editable ? '' : 'disabled'}>${icon('plus', 15)} 新建平台</button>
          <button class="btn" id="p-tpl">${icon('script', 15)} 从模板创建</button>
          <div class="spacer"></div>
          <span class="badge ${browserOk ? 'success' : 'failed'}">浏览器环境${browserOk ? '正常' : '不可用'}</span>
          <span class="badge plain">通道：${esc((browser.channels || []).map((c) => c.value).join(' / ') || '无')}</span>
          <button class="btn" id="p-refresh">${icon('refresh', 15)} 刷新</button>
        </div>

        <div class="card">
          <div class="card-body tight">
            <div class="table-wrap">
              <table class="tbl" style="min-width:1080px">
                <thead><tr>
                  <th style="min-width:250px">平台</th>
                  <th style="width:120px">登录步骤</th><th style="min-width:160px">获取 Cookie 通道</th>
                  <th style="min-width:130px">账号情况</th>
                  <th style="min-width:150px">自动检测</th><th style="width:80px">状态</th>
                  <th style="width:350px">操作</th>
                </tr></thead>
                <tbody>
                  ${
                    platforms.length
                      ? platforms
                          .map(
                            (p) => `<tr>
                      <td><div class="cell-main" style="white-space:normal">${esc(p.name)}</div>
                          <div class="cell-sub mono">${esc(p.code)} · ${esc(p.category || '')}</div>
                          <div class="cell-sub mono" style="max-width:330px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(p.login_url || '')}">${esc(p.login_url || '-')}</div></td>
                      <td>${(p.login_steps || []).length} 步
                          <div class="cell-sub nowrap" title="${esc((p.login_steps || []).map((s) => ACTION_LABEL[s.action] || s.action).join(' → '))}">${esc(
                            (p.login_steps || [])
                              .slice(0, 2)
                              .map((s) => ACTION_LABEL[s.action] || s.action)
                              .join(' → ') + ((p.login_steps || []).length > 2 ? ' …' : '')
                          )}</div></td>
                      <td>
                        <span class="badge success">${p.valid} 有效</span>
                        ${p.invalid ? `<span class="badge failed">${p.invalid} 失效</span>` : ''}
                        <div class="cell-sub">共 ${p.account_count} 个账号${p.pending ? ` · ${p.pending} 个任务进行中` : ''}</div>
                      </td>
                      <td style="white-space:normal">${
                        (p.login_channels || []).length
                          ? (p.login_channels || []).map((c) => CHANNEL_TEXT[c] || c).join(' → ')
                          : '<span class="cell-sub">自动登录 → 人工登录</span>'
                      }
                          <div class="cell-sub">${
                            p.fallback_manual_login !== false ? '失败自动降级到下一通道' : '失败后不再降级'
                          }${yingdaoBadge(p.yingdao_api)}</div></td>
                      <td>${p.auto_check_interval ? `每 ${p.auto_check_interval} 分钟` : '<span class="cell-sub">未开启</span>'}
                          <div class="cell-sub">${p.auto_relogin ? '失效自动重登' : '不自动重登'}${
                              p.auto_login_cron ? ` · 定时登录 ${esc(p.auto_login_cron)}` : ''
                            }</div>
                          <div class="cell-sub">${
                            p.fallback_manual_login !== false
                              ? `<span class="badge plain queued">失败转人工</span>${
                                  (p.manual_node || 'local') === 'local' ? ' 本机窗口' : ' 节点窗口'
                                }`
                              : '不转人工'
                          }</div></td>
                      <td>${p.enabled ? '<span class="badge success">启用</span>' : '<span class="badge">停用</span>'}</td>
                      <td>
                        <button class="btn xs primary" data-login-all="${p.id}" ${editable ? '' : 'disabled'}>批量登录</button>
                        <button class="btn xs" data-check-all="${p.id}" ${editable ? '' : 'disabled'}>批量检测</button>
                        <button class="btn xs" data-accounts="${p.id}">账号</button>
                        <button class="btn xs" data-edit="${p.id}" ${editable ? '' : 'disabled'}>${icon('edit', 13)}</button>
                        <button class="btn xs danger" data-del="${p.id}" ${editable ? '' : 'disabled'}>${icon('trash', 13)}</button>
                      </td>
                    </tr>`
                          )
                          .join('')
                      : `<tr><td colspan="7"><div class="empty">还没有平台，点击「从模板创建」可一键生成淘宝 / 京东 / 内容平台C等平台的登录配置</div></td></tr>`
                  }
                </tbody>
              </table>
            </div>
          </div>
        </div>`;

      const overviewText = overview
        ? `账号 ${overview.total} 个：有效 ${overview.valid}，失效 ${overview.invalid}，未知 ${overview.unknown}`
        : '';
      ctx.setSubtitle(`${platforms.length} 个平台 · ${overviewText}`);

      const openEditor = (platform, template) => {
        editing = platform || template || null;
        const model = platform || {
          name: template ? template.name : '',
          category: template ? template.category : '电商平台',
          login_url: template ? template.login_url : '',
          home_url: template ? template.home_url : '',
          login_steps: template ? JSON.parse(JSON.stringify(template.login_steps)) : [],
          success_check: template ? template.success_check : { type: 'element', value: '', timeout: 30000 },
          check_config: template ? template.check_config : { type: 'http', url: '', status: 200 },
          cookie_domains: template ? template.cookie_domains : [],
          cookie_names: [],
          manual_timeout: 180,
          browser_channel: 'auto',
          auto_check_interval: 0,
          auto_relogin: true,
          fallback_manual_login: true,
          manual_node: 'local',
          login_channels: ['auto', 'yingdao', 'manual'],
          yingdao_api: JSON.parse(JSON.stringify(meta.yingdao_api_default || {})),
          cookie_wait_seconds: 900,
          cookie_source: 'local',
          enabled: true,
          remark: template ? template.remark : '',
        };
        let steps = JSON.parse(JSON.stringify(model.login_steps || []));
        const channels = ((model.login_channels || []).length ? model.login_channels : meta.default_chain || ['auto', 'yingdao', 'manual'])
          .filter((item) => CHANNEL_TEXT[item]);
        // 影刀密钥是加密保存的：表单里只显示「已保存」，留空表示不修改
        const secretSaved = Boolean((model.yingdao_api || {}).access_key_secret_set);
        // 「系统设置 → 集成凭据」里配了全局影刀凭据时，平台侧可以完全不填 AppKey/Secret
        const globalKeySaved = Boolean(globalYingdao.ready);

        const modal = openModal({
          title: platform ? `编辑平台：${platform.name}` : '新建平台',
          width: 'xwide',
          body: `
            <div class="form-grid">
              <div class="field"><label>平台名称 <span class="required">*</span></label>
                <input type="text" id="f-name" value="${esc(model.name || '')}" placeholder="例如：淘宝 / 内容平台C商家后台"></div>
              <div class="field"><label>分类</label>
                <input type="text" id="f-category" value="${esc(model.category || '')}"></div>
              <div class="field full"><label>登录页地址</label>
                <input type="text" id="f-login-url" value="${esc(model.login_url || '')}" placeholder="https://login.xxx.com"></div>
              <div class="field full"><label>登录后首页（用于生成 Cookie 头与检测）</label>
                <input type="text" id="f-home-url" value="${esc(model.home_url || '')}"></div>
            </div>

            <div class="card" style="margin:6px 0 18px">
              <div class="card-head"><h3>登录步骤</h3>
                <div class="actions"><span class="cell-sub">按顺序执行：填账号 → 填密码 → 点登录 → 等待跳转</span></div></div>
              <div class="card-body" id="steps-body">${stepsEditorHtml(steps)}</div>
            </div>

            <div class="form-grid">
              <div class="field"><label>登录成功判定方式</label>
                <select id="f-sc-type">
                  ${[
                    ['element', '出现某个元素'],
                    ['url', '地址跳转到'],
                    ['cookie', '存在某个 Cookie'],
                    ['none', '不判定（按步骤完成）'],
                  ]
                    .map(
                      ([v, l]) =>
                        `<option value="${v}" ${
                          (model.success_check || {}).type === v ? 'selected' : ''
                        }>${l}</option>`
                    )
                    .join('')}
                </select></div>
              <div class="field"><label>判定值</label>
                <input type="text" id="f-sc-value" value="${esc((model.success_check || {}).value || '')}" placeholder=".site-nav-user 或 /home"></div>
              <div class="field"><label>等待超时(ms)</label>
                <input type="number" id="f-sc-timeout" value="${esc((model.success_check || {}).timeout || 30000)}"></div>
              <div class="field"><label>浏览器通道</label>
                <select id="f-channel">
                  ${['auto', 'chromium', 'msedge', 'chrome']
                    .map((c) => `<option value="${c}" ${model.browser_channel === c ? 'selected' : ''}>${c}</option>`)
                    .join('')}
                </select>
                <div class="help">auto 会依次尝试自带 Chromium / Edge / Chrome</div></div>
              <div class="field"><label>人工介入等待(秒)</label>
                <input type="number" id="f-manual" value="${esc(model.manual_timeout || 180)}">
                <div class="help">遇到滑块/验证码时，有头登录会等待这么久</div></div>
              <div class="field"><label>保留 Cookie 域名（逗号分隔，留空=全部）</label>
                <input type="text" id="f-domains" value="${esc((model.cookie_domains || []).join(','))}"></div>
              <div class="field"><label>只保留 Cookie 名（可选）</label>
                <input type="text" id="f-names" value="${esc((model.cookie_names || []).join(','))}"></div>
              <div class="field"><label>自动检测间隔(分钟，0=关闭)</label>
                <input type="number" id="f-interval" value="${esc(model.auto_check_interval || 0)}"></div>
              <div class="field full"><label>定时自动登录（cron，留空=不开启）</label>
                <input type="text" id="f-cron" value="${esc(model.auto_login_cron || '')}" placeholder="0 8 * * *">
                <div class="help">格式：分 时 日 月 周（0=周一）。例如 <code class="inline">0 8 * * *</code> 表示每天早上 8 点自动登录该平台下所有账号以续期 Cookie。
                  <span id="cron-hint"></span></div></div>
              <label class="checkline"><input type="checkbox" id="f-relogin" ${model.auto_relogin !== false ? 'checked' : ''}> 登录失效时自动重新登录</label>
              <label class="checkline"><input type="checkbox" id="f-enabled" ${model.enabled !== false ? 'checked' : ''}> 启用该平台</label>
            </div>

            <div class="card" style="margin:0 0 18px">
              <div class="card-head"><h3>获取 Cookie 的登录通道</h3>
                <div class="actions"><span class="cell-sub">逐级降级：自动登录 → 影刀流程 → 人工登录</span></div>
              </div>
              <div class="card-body">
                <div class="row" style="gap:20px;flex-wrap:wrap">
                  ${CHANNEL_ORDER.map(
                    (key) => `<label class="checkline" style="margin:0">
                      <input type="checkbox" data-channel="${key}" ${channels.includes(key) ? 'checked' : ''}>
                      ${esc(CHANNEL_TEXT_FULL[key])}</label>`
                  ).join('')}
                </div>
                <div class="help" style="margin-top:6px">
                  不勾选的通道不会被使用；上一通道失败后自动改走下一个通道，全部失败才判定登录失败。
                  账号级还能单独禁用某些通道（「平台账号 → 编辑」）。
                </div>

                <div class="card" style="margin:12px 0 0;background:var(--gray-50)">
                  <div class="card-head"><h3>影刀流程登录（开放接口 / HTTP）</h3>
                    <div class="actions">
                      <button class="btn sm" id="f-yd-test" ${platform ? '' : 'disabled'}>${icon('play', 13)} 测试影刀流程</button>
                    </div>
                  </div>
                  <div class="card-body">
                    <div class="hint-bar" style="margin:0 0 10px">${icon('info')}<span>
                      不使用影刀通道时可留空。<b>开放接口</b>方式下平台直接调影刀云：
                      取 accessToken → 启动任务（scheduleUuid + 应用 robotUuid，应用运行参数按需传）→ 轮询任务状态
                      → 从应用输出参数里取 Cookie；<b>通用 HTTP</b>方式下平台调用你填的地址并解析返回体里的 Cookie。
                    </span></div>
                    <div id="yd-body">${yingdaoFormHtml(model.yingdao_api || {})}</div>
                  </div>
                </div>

                <div class="form-grid" style="margin-top:12px">
                  <label class="checkline"><input type="checkbox" id="f-fallback" ${model.fallback_manual_login !== false ? 'checked' : ''}>
                    通道全部失败后允许降级到人工登录</label>
                  <div class="field"><label>人工登录在哪台机器弹出窗口</label>
                    <select id="f-manual-node">
                      <option value="local" ${(model.manual_node || 'local') === 'local' ? 'selected' : ''}>平台所在机器（推荐，运维好定位）</option>
                      <option value="any" ${model.manual_node === 'any' ? 'selected' : ''}>任意具备 browser 标签的执行节点</option>
                    </select>
                    <div class="help">人工登录需要桌面环境；选「平台所在机器」时该任务会被限定在本机节点执行</div></div>
                  <div class="field"><label>取数任务等待 Cookie 恢复(秒)</label>
                    <input type="number" id="f-cookie-wait" value="${esc(model.cookie_wait_seconds || 900)}">
                    <div class="help">业务任务遇到 Cookie 失效、且获取流程正在跑时，最多排队等这么久；超时判失败并提醒人工</div></div>
                  <div class="field"><label>运行时 Cookie 来源</label>
                    <select id="f-cookie-source">
                      <option value="local" ${(model.cookie_source || 'local') !== 'cookie_store' ? 'selected' : ''}>账号自己的 Cookie（登录后写入）</option>
                      <option value="cookie_store" ${model.cookie_source === 'cookie_store' ? 'selected' : ''}>直接读 Cookie 存储表(cookie_store)最新一行</option>
                    </select>
                    <div class="help">同一登录共用一份 Cookie 的平台（如广告平台B切换广告主）可选第二项：运维只维护存储表，
                      取数时现读，不再依赖账号里那份 Cookie</div></div>
                </div>
                <div class="hint-bar" style="margin:0">${icon('info')}<span>
                  防止死循环：同一轮链路里每个通道只尝试一次，10 分钟内不重复；换一个触发来源（新的任务 / 新一轮 Cookie 获取）才会重走链路。
                  全局开关在「系统设置 → 运行设置」。
                </span></div>
              </div>
            </div>

            <div class="card" style="margin:6px 0 0">
              <div class="card-head"><h3>登录态检测</h3>
                <div class="actions"><span class="cell-sub">用于判断保存的 Cookie 是否仍然有效</span></div></div>
              <div class="card-body" id="check-body">${checkConfigHtml(model.check_config || {})}</div>
            </div>

            <div class="field full" style="margin-top:14px"><label>备注</label>
              <input type="text" id="f-remark" value="${esc(model.remark || '')}"></div>`,
          footer: `<button class="btn" data-close>取消</button>
                   ${platform ? `<button class="btn" id="f-test">保存并测试登录</button>` : ''}
                   <button class="btn primary" id="f-save">保存</button>`,
          onMount({ root, close }) {
            const stepsBody = $('#steps-body', root);
            const rerenderSteps = () => {
              stepsBody.innerHTML = stepsEditorHtml(steps);
              bindSteps();
            };
            const bindSteps = () => {
              $$('[data-step]', stepsBody).forEach((row) => {
                row.addEventListener('input', (ev) => {
                  const index = Number(row.dataset.step);
                  const key = ev.target.dataset.skey;
                  if (!key) return;
                  steps[index] = steps[index] || {};
                  if (ev.target.type === 'checkbox') steps[index][key] = ev.target.checked;
                  else steps[index][key] = ev.target.value;
                });
                row.addEventListener('change', (ev) => {
                  if (ev.target.dataset.skey === 'action') {
                    const index = Number(row.dataset.step);
                    const previous = steps[index] || {};
                    steps[index] = { action: ev.target.value, optional: previous.optional };
                    rerenderSteps();
                  }
                });
                $$('[data-move]', row).forEach((btn) =>
                  btn.addEventListener('click', () => {
                    const index = Number(row.dataset.step);
                    const target = index + Number(btn.dataset.move);
                    if (target < 0 || target >= steps.length) return;
                    const [item] = steps.splice(index, 1);
                    steps.splice(target, 0, item);
                    rerenderSteps();
                  })
                );
                const removeBtn = $('[data-remove]', row);
                if (removeBtn)
                  removeBtn.addEventListener('click', () => {
                    steps.splice(Number(row.dataset.step), 1);
                    rerenderSteps();
                  });
              });
            };
            bindSteps();
            $('#step-add', stepsBody).addEventListener('click', () => {
              steps.push({ action: 'fill', selector: '', value: '' });
              rerenderSteps();
            });
            $('#step-json', stepsBody).addEventListener('click', () => {
              const modal2 = openModal({
                title: '登录步骤 JSON',
                width: 'wide',
                body: `<div class="field"><textarea id="json-text" rows="16">${esc(JSON.stringify(steps, null, 2))}</textarea>
                    <div class="help">可直接粘贴/编辑 JSON，保存后生效</div></div>`,
                footer: `<button class="btn" data-close>取消</button><button class="btn primary" id="json-ok">应用</button>`,
                onMount({ root: r2, close: c2 }) {
                  $('#json-ok', r2).addEventListener('click', () => {
                    try {
                      steps = JSON.parse($('#json-text', r2).value || '[]');
                    } catch (err) {
                      toast('JSON 格式错误：' + err.message, 'error');
                      return;
                    }
                    c2();
                    rerenderSteps();
                    toast('已应用', 'success');
                  });
                },
              });
              void modal2;
            });

            const collect = () => {
              const value = (id) => ($(id, root) ? $(id, root).value.trim() : '');
              const number = (id, fallback) => {
                const text = value(id);
                return text === '' ? fallback : Number(text);
              };
              return {
                name: value('#f-name'),
                category: value('#f-category'),
                login_url: value('#f-login-url'),
                home_url: value('#f-home-url'),
                login_steps: collectSteps(stepsBody, steps),
                success_check: {
                  type: value('#f-sc-type'),
                  value: value('#f-sc-value'),
                  timeout: number('#f-sc-timeout', 30000),
                },
                check_config: collectCheckConfig(root),
                cookie_domains: value('#f-domains')
                  .split(',')
                  .map((s) => s.trim())
                  .filter(Boolean),
                cookie_names: value('#f-names')
                  .split(',')
                  .map((s) => s.trim())
                  .filter(Boolean),
                browser_channel: value('#f-channel'),
                manual_timeout: number('#f-manual', 180),
                auto_check_interval: number('#f-interval', 0),
                auto_login_cron: value('#f-cron'),
                auto_relogin: $('#f-relogin', root).checked,
                fallback_manual_login: $('#f-fallback', root).checked,
                manual_node: value('#f-manual-node') || 'local',
                login_channels: CHANNEL_ORDER.filter((key) => {
                  const box = $(`[data-channel="${key}"]`, root);
                  return box && box.checked;
                }),
                yingdao_api: collectYingdao(root),
                cookie_wait_seconds: Math.max(60, number('#f-cookie-wait', 900)),
                cookie_source: value('#f-cookie-source') || 'local',
                enabled: $('#f-enabled', root).checked,
                remark: value('#f-remark'),
              };
            };

            // 影刀接入方式切换：只显示当前方式的配置项
            const ydMode = $('[data-yd="mode"]', root);
            if (ydMode) {
              const switchYingdaoPane = () => {
                $$('[data-yd-pane]', root).forEach((pane) => {
                  pane.hidden = pane.dataset.ydPane !== ydMode.value;
                });
              };
              switchYingdaoPane();
              ydMode.addEventListener('change', switchYingdaoPane);
            }

            // cron 预览
            const cronInput = $('#f-cron', root);
            const previewCron = async () => {
              const cron = cronInput.value.trim();
              const hint = $('#cron-hint', root);
              if (!cron) {
                hint.textContent = '';
                return;
              }
              try {
                const data = await api.post('/api/schedules/preview', { cron });
                hint.innerHTML = ` → <b>${esc(data.description)}</b>，下次：${esc(data.next_fire_times[0] || '-')}`;
              } catch (err) {
                hint.innerHTML = ` <span style="color:var(--danger)">${esc(err.message)}</span>`;
              }
            };
            cronInput.addEventListener('blur', previewCron);
            if (model.auto_login_cron) previewCron();

            const save = async () => {
              let payload;
              try {
                payload = collect();
              } catch (err) {
                toast(err.message, 'error');
                return null;
              }
              if (!payload.name) {
                toast('请填写平台名称', 'warn');
                return null;
              }
              if (!payload.login_channels.length) {
                toast('请至少勾选一个「获取 Cookie 的登录通道」', 'warn');
                return null;
              }
              if (payload.login_channels.includes('auto') && payload.login_steps.length === 0) {
                toast('「自动登录」还没配置登录步骤，运行时会被跳过并自动改用影刀流程 / 人工登录（不会卡住）', 'warn', 7000);
              }
              if (!payload.login_channels.includes('yingdao') && !payload.login_channels.includes('manual')
                  && payload.login_steps.length === 0) {
                toast('当前既没有登录步骤、也没有勾选影刀流程或人工登录，登录时会没有可用通道', 'warn', 7000);
              }
              if (payload.login_channels.includes('yingdao')) {
                const yd = payload.yingdao_api || {};
                const mode = yd.mode || (yd.access_key_id || yd.schedule_uuid ? 'openapi' : 'http');
                if (mode === 'openapi') {
                  if (!yd.access_key_id && !globalKeySaved) {
                    toast('影刀通道选的是「开放接口」，但还没填 accessKeyId（AppKey 也可配在「系统设置 → 集成凭据」）',
                      'warn', 7000);
                  } else if (!yd.access_key_secret && !secretSaved && !globalKeySaved) {
                    toast('影刀通道选的是「开放接口」，但还没填 accessKeySecret', 'warn', 7000);
                  } else if ((yd.start_api || 'task') === 'task' && !yd.schedule_uuid) {
                    toast('影刀通道缺少任务 scheduleUuid（影刀控制台 → 任务管理 → 右键获取）', 'warn', 7000);
                  } else if ((yd.start_api || 'task') === 'job' && !yd.robot_uuid) {
                    toast('「直接启动应用」需要填应用 robotUuid', 'warn', 7000);
                  }
                } else if (!yd.url) {
                  toast('已勾选影刀流程通道但未填写调用地址，该通道会被自动跳过', 'warn', 7000);
                }
              }
              try {
                const saved = platform
                  ? await api.put('/api/platforms/' + platform.id, payload)
                  : await api.post('/api/platforms', { ...payload, template_code: template ? template.code : '' });
                return saved;
              } catch (err) {
                toast(err.message, 'error');
                return null;
              }
            };

            $('#f-save', root).addEventListener('click', async () => {
              const saved = await save();
              if (saved) {
                close();
                toast('已保存', 'success');
                load();
              }
            });
            const ydTestBtn = $('#f-yd-test', root);
            if (ydTestBtn)
              ydTestBtn.addEventListener('click', async () => {
                const saved = await save();
                if (!saved) return;
                ydTestBtn.disabled = true;
                try {
                  const run = await api.post(`/api/platforms/${saved.id}/test-yingdao`, {});
                  close();
                  load();
                  toast(
                    `已用账号「${run.account_name}」发起一次影刀流程登录 #${run.id}，可在任务日志里查看调用过程与 Cookie`,
                    'success',
                    7000
                  );
                  navigate('/runs/' + run.id);
                } catch (err) {
                  toast(err.message, 'error');
                } finally {
                  ydTestBtn.disabled = false;
                }
              });

            const testBtn = $('#f-test', root);
            if (testBtn)
              testBtn.addEventListener('click', async () => {
                const saved = await save();
                if (!saved) return;
                close();
                load();
                const accounts = await api.get(`/api/platforms/${saved.id}/accounts`);
                if (!accounts.length) {
                  toast('已保存。该平台还没有账号，请先到「平台账号」添加', 'warn', 5000);
                  navigate('/accounts');
                  return;
                }
                const first = accounts[0];
                try {
                  const run = await api.post(`/api/accounts/${first.id}/login`, { headless: true });
                  toast(`已用账号「${first.name}」发起登录测试（任务 #${run.id}）`, 'success', 5000);
                  navigate('/runs/' + run.id);
                } catch (err) {
                  toast(err.message, 'error');
                }
              });
          },
        });
        return modal;
      };

      $('#p-new', container).addEventListener('click', () => openEditor(null, null));
      $('#p-refresh', container).addEventListener('click', load);
      $('#p-tpl', container).addEventListener('click', async () => {
        const templates = await api.get('/api/platforms/templates');
        openModal({
          title: '从模板创建平台',
          width: 'wide',
          body: `<div class="hint-bar">${icon('info')}<span>
              模板只是起点：各平台登录页的元素会随版本变化，创建后请按实际页面调整选择器；
              滑块/短信/扫码请保留「等待人工」步骤，并用「人工登录」发起一次有头登录。
            </span></div>
            <div class="grid cols-2">
              ${templates
                .map(
                  (t) => `<div class="card" style="cursor:pointer" data-tpl="${esc(t.code)}">
                  <div class="card-body">
                    <div class="row"><b>${esc(t.name)}</b>
                      <span class="badge plain">${esc(t.category)}</span>
                      <span class="cell-sub" style="margin-left:auto">${(t.login_steps || []).length} 步</span></div>
                    <div class="cell-sub" style="margin-top:8px;line-height:1.7">${esc(t.remark || '')}</div>
                    <div class="cell-sub mono" style="margin-top:6px">${esc(t.login_url || '（自定义）')}</div>
                  </div></div>`
                )
                .join('')}
            </div>`,
          footer: `<button class="btn" data-close>关闭</button>`,
          onMount({ root, close }) {
            root.querySelectorAll('[data-tpl]').forEach((card) =>
              card.addEventListener('click', () => {
                const tpl = templates.find((t) => t.code === card.dataset.tpl);
                close();
                openEditor(null, tpl);
              })
            );
          },
        });
      });

      container.querySelectorAll('[data-edit]').forEach((btn) =>
        btn.addEventListener('click', () => openEditor(platforms.find((p) => String(p.id) === btn.dataset.edit), null))
      );
      container.querySelectorAll('[data-accounts]').forEach((btn) =>
        btn.addEventListener('click', () => navigate('/accounts/' + btn.dataset.accounts))
      );
      container.querySelectorAll('[data-login-all]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const platform = platforms.find((p) => String(p.id) === btn.dataset.loginAll);
          const ok = await confirmBox(
            `将对「${esc(platform.name)}」下 ${platform.account_count} 个启用账号发起无头登录，每个账号会启动一次浏览器。是否继续？`,
            { okText: '开始登录' }
          );
          if (!ok) return;
          try {
            const result = await api.post(`/api/platforms/${platform.id}/login-all`, { headless: true });
            toast(
              `已发起 ${result.created.length} 个登录任务${result.failed.length ? `，${result.failed.length} 个未发起` : ''}`,
              result.failed.length ? 'warn' : 'success',
              6000
            );
            load();
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
      container.querySelectorAll('[data-check-all]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const platform = platforms.find((p) => String(p.id) === btn.dataset.checkAll);
          try {
            const result = await api.post(`/api/platforms/${platform.id}/check-all`, {});
            toast(`已发起 ${result.created.length} 个登录态检测任务`, 'success');
            load();
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
      container.querySelectorAll('[data-del]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const platform = platforms.find((p) => String(p.id) === btn.dataset.del);
          const ok = await confirmBox(`删除平台「${esc(platform.name)}」？其下的账号需要先移除。`, {
            danger: true,
            okText: '删除',
          });
          if (!ok) return;
          try {
            await api.del('/api/platforms/' + platform.id);
            toast('已删除', 'success');
            load();
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
    }

    await load();
    if (args && args[0] === 'new') $('#p-new', container).click();
    return null;
  },
};
