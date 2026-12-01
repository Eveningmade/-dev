/* 系统设置：运行参数 / 账号安全 / 用户管理 / 审计日志 */
import { api, getUser, isAdmin, qs } from '../api.js';
import { $, confirmBox, esc, fmtTime, formModal, icon, openModal, toast } from '../ui.js';

export default {
  title: '系统设置',
  async render(container, args, ctx) {
    const admin = isAdmin();
    let tab = args && args[0] ? args[0] : 'runtime';
    if (!admin && ['users', 'audit'].includes(tab)) tab = 'account';

    async function load() {
      const [settings, info] = await Promise.all([api.get('/api/system/settings'), api.get('/api/system/info')]);
      const user = getUser() || {};

      container.innerHTML = `
        <div class="tabs">
          <div class="tab ${tab === 'runtime' ? 'active' : ''}" data-tab="runtime">运行设置</div>
          ${admin ? `<div class="tab ${tab === 'integrations' ? 'active' : ''}" data-tab="integrations">集成凭据</div>` : ''}
          <div class="tab ${tab === 'account' ? 'active' : ''}" data-tab="account">我的账号</div>
          ${admin ? `<div class="tab ${tab === 'users' ? 'active' : ''}" data-tab="users">用户管理</div>` : ''}
          ${admin ? `<div class="tab ${tab === 'audit' ? 'active' : ''}" data-tab="audit">审计日志</div>` : ''}
        </div>
        <div id="tab-body"></div>`;
      const body = $('#tab-body', container);

      const renderRuntime = () => {
        const browser = info.browser || {};
        const browserOk = browser.playwright && (browser.channels || []).length > 0;
        body.innerHTML = `
          <div class="grid cols-2" style="align-items:start">
            <div class="card">
              <div class="card-head"><h3>影刀与执行环境</h3></div>
              <div class="card-body">
                <div class="field">
                  <label>影刀命令行可执行文件</label>
                  <div class="row">
                    <input type="text" id="s-yingdao" value="${esc(settings.yingdao_cli || '')}" placeholder="D:\\ShadowBot\\shadowbot.shell-cli.exe" style="flex:1">
                    <button class="btn" id="btn-scan">${icon('search', 14)} 自动探测</button>
                  </div>
                  <div class="help">影刀流程需要安装影刀的机器来执行（影刀 6.x 用 <code class="inline">shadowbot.shell-cli.exe</code>，5.x 用 ShadowBot.exe）。填写后本机节点会自动获得 yingdao 能力标签。</div>
                </div>
                <div class="field">
                  <label>影刀执行命令模板</label>
                  <input type="text" id="s-template" value="${esc(settings.yingdao_run_template || '')}">
                  <div class="help">可用占位符：<code class="inline">{cli}</code> <code class="inline">{app_id}</code> <code class="inline">{app_name}</code>
                    <code class="inline">{entry}</code> <code class="inline">{params}</code> <code class="inline">{dir}</code>
                    <code class="inline">{run_id}</code> <code class="inline">{timeout}</code>（如 30m）。
                    影刀 6.x 默认按应用 ID 运行并同步回传日志（<code class="inline">console task run --app-id ... --inputs-file ... --wait-timeout ...</code>）；
                    其他影刀版本按实际命令行调整即可。</div>
                </div>
                <div class="field">
                  <label>Python 解释器路径</label>
                  <input type="text" id="s-python" value="${esc(settings.python_exe || '')}" placeholder="留空使用平台自带解释器">
                  <div class="help">影刀内置 Python 环境路径示例：<code class="inline">D:\\ShadowBot\\python\\python.exe</code></div>
                </div>
                <div class="field">
                  <label>无头浏览器（平台账号登录用）</label>
                  <div class="hint-bar ${browserOk ? '' : 'warn'}" style="margin:0">${icon(browserOk ? 'check' : 'warn')}<span>
                    ${
                      browserOk
                        ? `Playwright ${esc(info.browser.version || '')} 可用，浏览器通道：${esc(
                            (info.browser.channels || []).map((c) => c.value).join(' / ')
                          )}`
                        : esc(info.browser.message || '未检测到可用的浏览器环境')
                    }
                    <br/>安装方式：<code class="inline">pip install playwright</code>（可直接使用系统 Edge / Chrome，无需下载内核）</span>
                  </div>
                </div>
                <button class="btn primary" id="btn-save-env" ${admin ? '' : 'disabled'}>${icon('check', 14)} 保存</button>
              </div>
            </div>

            <div class="card">
              <div class="card-head"><h3>执行与调度</h3></div>
              <div class="card-body">
                <div class="field"><label>单次执行默认超时(秒)</label>
                  <input type="number" id="s-timeout" value="${esc(settings.default_timeout)}"></div>
                <label class="checkline"><input type="checkbox" id="s-local-enabled" ${String(settings.local_worker_enabled).toLowerCase() !== 'false' ? 'checked' : ''}>
                  启用本机执行节点（平台所在机器直接运行脚本）</label>
                <div class="field"><label>本机节点并发数</label>
                  <input type="number" id="s-concurrency" value="${esc(settings.local_worker_concurrency)}">
                  <div class="help">同时可运行的任务数：多账号运行、多个管道同时跑时按这个数并行，超出的排队。
                    接口取数这类网络 IO 任务可设大一些（如 5~8）；纯 Python 计算建议不超过 CPU 核心数的 2 倍</div></div>
                <div class="field"><label>节点心跳/轮询间隔(秒)</label>
                  <input type="number" id="s-poll" value="${esc(settings.worker_poll_interval)}"></div>
                <label class="checkline"><input type="checkbox" id="s-fallback" ${
                  String(settings.login_fallback_manual).toLowerCase() !== 'false' ? 'checked' : ''
                }>
                  无头登录失败自动转人工登录（弹出浏览器窗口，人工完成后自动抓取 Cookie）</label>
                <div class="field"><label>人工登录等待时长(秒)</label>
                  <input type="number" id="s-manual-timeout" value="${esc(settings.login_manual_timeout || 300)}">
                  <div class="help">平台未单独设置人工等待时长时使用；超时未完成人工登录则判定失败</div></div>
                <div class="field"><label>对外访问地址</label>
                  <input type="text" id="s-host" value="${esc(settings.public_host || '')}" placeholder="例如 127.0.0.1:8000">
                  <div class="help">用于在通知消息里生成任务详情链接，可留空</div></div>
                <button class="btn primary" id="btn-save-run" ${admin ? '' : 'disabled'}>${icon('check', 14)} 保存</button>
              </div>
            </div>

            <div class="card">
              <div class="card-head"><h3>局域网访问</h3></div>
              <div class="card-body">
                <dl class="desc">
                  <dt>访问地址</dt><dd>${(info.access_urls || []).map((u) => `<code class="inline">${esc(u)}</code>`).join(' ')}</dd>
                  <dt>主机名</dt><dd>${esc(info.hostname)}</dd>
                  <dt>服务端口</dt><dd class="mono">${esc(settings.port)}</dd>
                  <dt>数据目录</dt><dd class="mono">${esc(settings.absolute_paths ? settings.absolute_paths.data_dir : '')}</dd>
                  <dt>日志目录</dt><dd class="mono">${esc(settings.absolute_paths ? settings.absolute_paths.logs_dir : '')}</dd>
                  <dt>脚本包目录</dt><dd class="mono">${esc(settings.absolute_paths ? settings.absolute_paths.packages_dir : '')}</dd>
                </dl>
                <div class="hint-bar warn" style="margin-top:14px">${icon('warn')}<span>
                  若局域网内其他电脑无法访问，请在 Windows 防火墙放行 ${esc(settings.port)} 端口，或执行：<br/>
                  <code class="inline">netsh advfirewall firewall add rule name="RPA平台" dir=in action=allow protocol=TCP localport=${esc(settings.port)}</code>
                </span></div>
              </div>
            </div>

            <div class="card">
              <div class="card-head"><h3>维护</h3></div>
              <div class="card-body">
                <div class="field"><label>清理历史日志文件</label>
                  <div class="row">
                    <input type="number" id="s-log-days" value="15" style="width:120px">
                    <span class="cell-sub">天前的日志文件</span>
                    <button class="btn danger" id="btn-clean-logs" ${admin ? '' : 'disabled'}>立即清理</button>
                  </div>
                  <div class="help">任务记录本身不受影响，只删除磁盘上的日志文本文件</div></div>
                <dl class="desc" style="margin-top:14px">
                  <dt>平台版本</dt><dd>v${esc(info.version)}</dd>
                  <dt>运行环境</dt><dd>${esc(info.platform)} · Python ${esc(info.python)}</dd>
                  <dt>调度器</dt><dd>${info.scheduler && info.scheduler.running ? '<span class="badge success">运行中</span>' : '<span class="badge failed">未运行</span>'}
                      <span class="cell-sub">共 ${info.scheduler ? info.scheduler.jobs.length : 0} 个计划任务</span></dd>
                </dl>
              </div>
            </div>
          </div>`;

        $('#btn-scan', body).addEventListener('click', async () => {
          try {
            const result = await api.post('/api/system/scan-yingdao');
            if (result.found.length) {
              $('#s-yingdao', body).value = result.found[0];
              toast(`找到 ${result.found.length} 个候选，已填入第一个`, 'success');
            } else {
              toast(result.hint, 'warn', 6000);
            }
          } catch (err) {
            toast(err.message, 'error');
          }
        });

        const saveEnv = async () => {
          try {
            await api.put('/api/system/settings', {
              yingdao_cli: $('#s-yingdao', body).value.trim(),
              yingdao_run_template: $('#s-template', body).value.trim(),
              python_exe: $('#s-python', body).value.trim(),
            });
            toast('已保存', 'success');
            load();
          } catch (err) {
            toast(err.message, 'error');
          }
        };
        $('#btn-save-env', body).addEventListener('click', saveEnv);

        $('#btn-save-run', body).addEventListener('click', async () => {
          try {
            await api.put('/api/system/settings', {
              default_timeout: $('#s-timeout', body).value,
              local_worker_enabled: $('#s-local-enabled', body).checked,
              local_worker_concurrency: $('#s-concurrency', body).value,
              worker_poll_interval: $('#s-poll', body).value,
              public_host: $('#s-host', body).value.trim(),
              login_fallback_manual: $('#s-fallback', body).checked,
              login_manual_timeout: $('#s-manual-timeout', body).value,
            });
            toast('已保存', 'success');
            load();
          } catch (err) {
            toast(err.message, 'error');
          }
        });

        $('#btn-clean-logs', body).addEventListener('click', async () => {
          const ok = await confirmBox('确定清理过期日志文件？', { danger: true, okText: '清理' });
          if (!ok) return;
          const result = await api.post('/api/system/cleanup-logs', { days: Number($('#s-log-days', body).value) || 15 });
          toast(`已清理 ${result.removed} 个日志文件`, 'success');
        });
      };

      const renderAccount = () => {
        body.innerHTML = `
          <div class="grid cols-2" style="align-items:start">
            <div class="card">
              <div class="card-head"><h3>当前登录账号</h3></div>
              <div class="card-body">
                <dl class="desc">
                  <dt>账号</dt><dd class="mono">${esc(user.username)}</dd>
                  <dt>姓名</dt><dd>${esc(user.display_name || '-')}</dd>
                  <dt>角色</dt><dd>${esc({ admin: '管理员', operator: '操作员', viewer: '只读' }[user.role] || user.role)}</dd>
                  <dt>最近登录</dt><dd>${esc(user.last_login_at || '-')}</dd>
                </dl>
              </div>
            </div>
            <div class="card">
              <div class="card-head"><h3>修改密码</h3></div>
              <div class="card-body">
                <div class="field"><label>原密码</label><input type="password" id="a-old" autocomplete="current-password"></div>
                <div class="field"><label>新密码</label><input type="password" id="a-new" autocomplete="new-password">
                  <div class="help">至少 6 位</div></div>
                <div class="field"><label>确认新密码</label><input type="password" id="a-new2" autocomplete="new-password"></div>
                <button class="btn primary" id="btn-pwd">${icon('check', 14)} 修改密码</button>
              </div>
            </div>
          </div>`;
        $('#btn-pwd', body).addEventListener('click', async () => {
          const oldPassword = $('#a-old', body).value;
          const newPassword = $('#a-new', body).value;
          if (newPassword !== $('#a-new2', body).value) {
            toast('两次输入的新密码不一致', 'warn');
            return;
          }
          try {
            await api.post('/api/auth/change-password', { old_password: oldPassword, new_password: newPassword });
            toast('密码已修改，请重新登录', 'success');
            setTimeout(() => {
              localStorage.removeItem('sp_token');
              location.reload();
            }, 1200);
          } catch (err) {
            toast(err.message, 'error');
          }
        });
      };

      const renderUsers = async () => {
        const users = await api.get('/api/users');
        body.innerHTML = `
          <div class="toolbar">
            <button class="btn primary" id="u-new">${icon('plus', 15)} 新增用户</button>
          </div>
          <div class="card"><div class="card-body tight"><div class="table-wrap">
            <table class="tbl">
              <thead><tr><th>账号</th><th>姓名</th><th>角色</th><th>状态</th><th>创建时间</th><th>最近登录</th><th style="width:170px">操作</th></tr></thead>
              <tbody>${users
                .map(
                  (u) => `<tr>
                  <td class="mono">${esc(u.username)}</td>
                  <td>${esc(u.display_name || '-')}</td>
                  <td>${esc({ admin: '管理员', operator: '操作员', viewer: '只读' }[u.role] || u.role)}</td>
                  <td>${u.is_active ? '<span class="badge success">启用</span>' : '<span class="badge">停用</span>'}</td>
                  <td class="mono">${fmtTime(u.created_at)}</td>
                  <td class="mono">${fmtTime(u.last_login_at)}</td>
                  <td>
                    <button class="btn xs" data-uedit="${u.id}">${icon('edit', 13)} 编辑</button>
                    <button class="btn xs danger" data-udel="${u.id}">${icon('trash', 13)}</button>
                  </td></tr>`
                )
                .join('')}</tbody>
            </table>
          </div></div></div>`;

        const userFields = (item) => [
          { name: 'username', label: '账号', required: !item, full: true, help: item ? '账号创建后不可修改' : '' },
          { name: 'display_name', label: '姓名' },
          {
            name: 'role',
            label: '角色',
            type: 'select',
            options: [
              { value: 'admin', label: '管理员（全部权限）' },
              { value: 'operator', label: '操作员（可执行与配置）' },
              { value: 'viewer', label: '只读（仅查看）' },
            ],
          },
          { name: 'password', label: item ? '重置密码（留空不改）' : '初始密码', type: 'password' },
          { name: 'is_active', label: '启用账号', type: 'checkbox', default: true },
        ];

        $('#u-new', body).addEventListener('click', () =>
          formModal({
            title: '新增用户',
            fields: userFields(null),
            values: { role: 'operator', is_active: true },
            async onSubmit(values, { close }) {
              await api.post('/api/users', values);
              close();
              toast('已创建', 'success');
              renderUsers();
            },
          })
        );
        body.querySelectorAll('[data-uedit]').forEach((btn) =>
          btn.addEventListener('click', () => {
            const item = users.find((u) => String(u.id) === btn.dataset.uedit);
            formModal({
              title: `编辑用户：${item.username}`,
              fields: userFields(item),
              values: { ...item, password: '' },
              async onSubmit(values, { close }) {
                await api.put('/api/users/' + item.id, { ...values, username: item.username });
                close();
                toast('已保存', 'success');
                renderUsers();
              },
            });
          })
        );
        body.querySelectorAll('[data-udel]').forEach((btn) =>
          btn.addEventListener('click', async () => {
            const ok = await confirmBox('删除该用户？', { danger: true, okText: '删除' });
            if (!ok) return;
            try {
              await api.del('/api/users/' + btn.dataset.udel);
              toast('已删除', 'success');
              renderUsers();
            } catch (err) {
              toast(err.message, 'error');
            }
          })
        );
      };

      const renderAudit = async (page = 1, keyword = '') => {
        const data = await api.get('/api/system/audit-logs' + qs({ page, page_size: 30, keyword }));
        const totalPages = Math.max(1, Math.ceil(data.total / 30));
        body.innerHTML = `
          <div class="toolbar">
            <input type="text" class="search" id="lg-keyword" placeholder="搜索操作人 / 动作 / 对象" value="${esc(keyword)}">
            <button class="btn" id="lg-search">${icon('search', 14)} 查询</button>
          </div>
          <div class="card"><div class="card-body tight">
            <div class="table-wrap"><table class="tbl">
              <thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>详情</th><th>IP</th></tr></thead>
              <tbody>${
                data.items.length
                  ? data.items
                      .map(
                        (l) => `<tr>
                    <td class="mono">${fmtTime(l.created_at)}</td>
                    <td>${esc(l.username)}</td>
                    <td>${esc(l.action)}</td>
                    <td class="mono">${esc(l.target || '-')}</td>
                    <td class="ellipsis">${esc(l.detail || '-')}</td>
                    <td class="mono">${esc(l.ip || '-')}</td></tr>`
                      )
                      .join('')
                  : '<tr><td colspan="6"><div class="empty">暂无审计记录</div></td></tr>'
              }</tbody>
            </table></div>
            <div class="pager"><span>共 ${data.total} 条，第 ${page} / ${totalPages} 页</span>
              <div class="pages">
                <button class="btn sm" id="lg-prev" ${page <= 1 ? 'disabled' : ''}>上一页</button>
                <button class="btn sm" id="lg-next" ${page >= totalPages ? 'disabled' : ''}>下一页</button>
              </div></div>
          </div></div>`;
        $('#lg-search', body).addEventListener('click', () => renderAudit(1, $('#lg-keyword', body).value.trim()));
        $('#lg-prev', body).addEventListener('click', () => renderAudit(Math.max(1, page - 1), keyword));
        $('#lg-next', body).addEventListener('click', () => renderAudit(page + 1, keyword));
      };

      const integrationFieldHtml = (item, field, datasourceOptions) => {
        const values = item.values || {};
        const id = `ig-${item.key}-${field.key}`;
        const required = field.required ? ' <span class="required">*</span>' : '';
        if (field.type === 'select') {
          const options =
            field.options_from === 'datasources' ? datasourceOptions || [] : field.options || [];
          const current = values[field.key] === undefined || values[field.key] === null ? '' : String(values[field.key]);
          return `<div class="field"><label>${esc(field.label)}${required}</label>
            <select id="${id}" data-field="${field.key}">
              ${options
                .map(
                  (option) =>
                    `<option value="${esc(option.value)}" ${current === String(option.value) ? 'selected' : ''}>${esc(
                      option.label
                    )}</option>`
                )
                .join('')}
            </select>
            ${field.help ? `<div class="help">${esc(field.help)}</div>` : ''}</div>`;
        }
        if (field.type === 'password') {
          const saved = values[`${field.key}_set`];
          const placeholder = saved
            ? `已保存（${values[`${field.key}_masked`] || '已加密'}），留空=不修改`
            : field.help || '';
          return `<div class="field"><label>${esc(field.label)}${required}</label>
            <div class="row">
              <input type="password" id="${id}" data-secret="${field.key}" value="" style="flex:1"
                autocomplete="new-password" placeholder="${esc(placeholder)}">
              ${saved ? `<button class="btn sm" data-clear="${field.key}">清空</button>` : ''}
            </div>
            <div class="help">${esc(field.help || '')}</div></div>`;
        }
        return `<div class="field"><label>${esc(field.label)}${required}</label>
          <input type="${field.type === 'number' ? 'number' : 'text'}" id="${id}" data-field="${field.key}"
            value="${esc(values[field.key] === undefined || values[field.key] === null ? '' : values[field.key])}"
            placeholder="${esc(field.placeholder || '')}">
          ${field.help ? `<div class="help">${esc(field.help)}</div>` : ''}</div>`;
      };

      const integrationCard = (item, datasourceOptions) => `
        <div class="card" data-integration="${item.key}">
          <div class="card-head"><h3>${esc(item.name)}</h3>
            <div class="actions">${
              item.enabled === false
                ? '<span class="badge">停用</span>'
                : item.ready
                ? '<span class="badge success">已配置</span>'
                : `<span class="badge warn">${esc(item.reason || '未配置')}</span>`
            }</div></div>
          <div class="card-body">
            <div class="help" style="margin-bottom:10px">${esc(item.desc)}</div>
            <div class="form-grid">${item.fields
              .map((field) => integrationFieldHtml(item, field, datasourceOptions))
              .join('')}</div>
            <div class="row" style="margin-top:12px">
              <button class="btn primary" data-save>${icon('check', 14)} 保存</button>
              <button class="btn" data-test>${icon('play', 14)} ${esc(item.test_label || '测试')}</button>
              ${
                item.fields.some((field) => String(field.type) === 'password')
                  ? `<button class="btn" data-reveal>${icon('eye', 14)} 查看明文</button>`
                  : ''
              }
              <div class="spacer"></div>
              <span class="cell-sub">${item.updated_at ? '更新于 ' + esc(item.updated_at) : ''}</span>
            </div>
            ${
              item.last && item.last.at
                ? `<div class="help" style="margin-top:6px">最近一次落库：${esc(item.last.at)} ·
                     <b>${item.last.ok ? '成功' : '失败'}</b> · ${esc(item.last.account || '')} ·
                     ${esc(item.last.message || '')}</div>`
                : ''
            }
            ${item.test_hint ? `<div class="help" style="margin-top:6px">${esc(item.test_hint)}</div>` : ''}
          </div>
        </div>`;

      const renderIntegrations = async () => {
        const [data, datasources] = await Promise.all([
          api.get('/api/integrations'),
          api.get('/api/datasources').catch(() => []),
        ]);
        const datasourceOptions = (datasources || []).map((ds) => ({
          value: String(ds.id),
          label: `${ds.name}（${ds.kind}${ds.host ? ' ' + ds.host : ''}${ds.database ? ' / ' + ds.database : ''}）`,
        }));
        body.innerHTML = `
          <div class="hint-bar">${icon('info')}<span>
            这里是<b>全局凭据</b>，配一次全平台共用：影刀 AppKey/Secret 填好后，平台管理里的「影刀流程登录 → 开放接口」
            只需填任务 uuid 与应用 uuid；钉钉的 CorpId/AppSecret 与群机器人用于<b>在线表读写、工作通知、群消息通知</b>，
            业务脚本里可直接用 <code class="inline">sp_sdk.dingtalk()</code>、<code class="inline">sp_sdk.yingdao()</code>。
            密钥加密保存、接口不回显明文。
          </span></div>
          <div class="grid cols-2" style="align-items:start">${data.items
            .map((item) => integrationCard(item, datasourceOptions))
            .join('')}</div>`;

        data.items.forEach((item) => {
          const card = $(`[data-integration="${item.key}"]`, body);
          const clearing = new Set();
          card.querySelectorAll('[data-clear]').forEach((btn) =>
            btn.addEventListener('click', () => {
              const name = btn.dataset.clear;
              if (clearing.has(name)) {
                clearing.delete(name);
                btn.textContent = '清空';
              } else {
                clearing.add(name);
                btn.textContent = '取消清空';
              }
            })
          );
          card.querySelector('[data-save]').addEventListener('click', async () => {
            const payload = { values: {}, clear: [...clearing] };
            card.querySelectorAll('[data-field]').forEach((el) => {
              payload.values[el.dataset.field] = el.value.trim();
            });
            card.querySelectorAll('[data-secret]').forEach((el) => {
              const text = el.value.trim();
              if (text) payload.values[el.dataset.secret] = text;
            });
            try {
              await api.put('/api/integrations/' + item.key, payload);
              toast('已保存（密钥已加密）', 'success');
              renderIntegrations();
            } catch (err) {
              toast(err.message, 'error');
            }
          });
          card.querySelector('[data-test]').addEventListener('click', async (event) => {
            const button = event.currentTarget;
            button.disabled = true;
            try {
              const result = await api.post(`/api/integrations/${item.key}/test`, {});
              toast(result.message || (result.ok ? '测试通过' : '测试失败'), result.ok ? 'success' : 'error', 9000);
            } catch (err) {
              toast(err.message, 'error', 9000);
            } finally {
              button.disabled = false;
            }
          });
          const revealBtn = card.querySelector('[data-reveal]');
          if (revealBtn)
            revealBtn.addEventListener('click', async () => {
            try {
              const data2 = await api.post(`/api/integrations/${item.key}/reveal`, {});
              const lines = Object.entries(data2.values || {})
                .map(([key, value]) => `${key} = ${value || '（未配置）'}`)
                .join('\n');
              openModal({
                title: `${item.name} · 密钥`,
                body: `<div class="mono" style="white-space:pre-wrap">${esc(lines)}</div>`,
                footer: '<button class="btn" data-close>关闭</button>',
              });
            } catch (err) {
              toast(err.message, 'error');
            }
          });
        });
      };

      const renderTab = () => {
        if (tab === 'runtime') renderRuntime();
        else if (tab === 'integrations') renderIntegrations();
        else if (tab === 'account') renderAccount();
        else if (tab === 'users') renderUsers();
        else renderAudit();
      };

      container.querySelectorAll('.tab').forEach((el) =>
        el.addEventListener('click', () => {
          tab = el.dataset.tab;
          container.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === el));
          renderTab();
        })
      );
      renderTab();
      ctx.setSubtitle(admin ? '管理员视图' : '部分设置仅管理员可修改');
    }

    await load();
    void openModal;
    return null;
  },
};
