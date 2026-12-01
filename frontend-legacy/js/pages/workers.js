/* 执行节点管理 */
import { api, canEdit, download } from '../api.js';
import { $, confirmBox, esc, fmtRelative, formModal, icon, node, openModal, toast, statusBadge, copyText } from '../ui.js';

// 能力标签说明：脚本的「运行标签 + 脚本类型」必须被节点全部具备，任务才会派过来
const TAG_HELP =
  '逗号分隔，标签决定这台机器能领到哪些任务：python=跑 Python 脚本；' +
  'pipeline=接口取数管道（没有这个标签，取数任务永远不会派到该节点）；' +
  'yingdao=装了影刀命令行，能跑影刀流程；browser=装了 Playwright，能跑登录 / 登录态检测';

const TAG_PRESETS = 'python,pipeline';

function agentCommand(info, worker) {
  const server = (info.access_urls || ['http://127.0.0.1:8000'])[0];
  return `python worker_agent.py --server ${server} --key ${worker.worker_key} --name "${worker.name}" --concurrency ${worker.concurrency} --tags ${(worker.tags || []).join(',')}`;
}

function showTokenModal(worker, info) {
  const config = {
    server: (info.access_urls || ['http://127.0.0.1:8000'])[0],
    worker_key: worker.worker_key,
    name: worker.name,
    concurrency: worker.concurrency,
    tags: worker.tags,
    python_exe: '',
    yingdao_cli: '',
  };
  const command = agentCommand(info, worker);
  openModal({
    title: `节点令牌：${worker.name}`,
    width: 'wide',
    body: `
      <div class="hint-bar warn">${icon('warn')}<span>该令牌只显示一次，请立即复制保存。把 Agent 文件夹（script-platform/agent）复制到目标机器，按下面任一方式启动即可。</span></div>
      <div class="field"><label>方式一：命令行启动（推荐）</label>
        <pre class="code" id="cmd">${esc(command)}</pre>
        <div class="row" style="margin-top:8px"><button class="btn sm" data-copy-cmd>${icon('copy', 14)} 复制命令</button></div>
      </div>
      <div class="field"><label>方式二：写入 agent/config.json 后直接运行 python worker_agent.py</label>
        <pre class="code">${esc(JSON.stringify(config, null, 2))}</pre>
        <div class="row" style="margin-top:8px"><button class="btn sm" data-copy-cfg>${icon('copy', 14)} 复制配置</button></div>
      </div>
      <div class="hint-bar">${icon('info')}<span>节点启动后约 3 秒内会变为「在线」（Agent 每 3 秒来平台领一次任务）。
        标签决定它能领到哪些任务：<code class="inline">python</code>（Python 脚本）、
        <code class="inline">pipeline</code>（<b>接口取数管道必须带上</b>，否则取数任务只在本机跑）、
        <code class="inline">yingdao</code>（影刀流程）、<code class="inline">browser</code>（登录 / 登录态检测，
        该机器还需 <code class="inline">pip install playwright</code>）。
        注意：标签与并发数以 Agent 的 config.json / 命令行为准，每次心跳会回写到平台，界面里改了会被覆盖。</span></div>
      <div class="hint-bar">${icon('info')}<span>目标机器无需安装平台后端，只要有 Python 3.8+；
        Agent 会自己把脚本包下载下来、跑完把日志与结果回传，工作文件放在 Agent 目录下的 <code class="inline">work/</code>。
        同一台机器想多开几个节点，复制一份 Agent 目录、换个 config.json 即可。
        如果要跑「接口取数入库」，该机器还要能连通目标数据库并装好对应驱动（如 <code class="inline">pymssql</code> / <code class="inline">pymysql</code>）。</span></div>`,
    footer: `<button class="btn primary" data-close>我已保存</button>`,
    onMount({ root }) {
      $('[data-copy-cmd]', root).addEventListener('click', () => copyText(command));
      $('[data-copy-cfg]', root).addEventListener('click', () => copyText(JSON.stringify(config, null, 2)));
    },
  });
}

export default {
  title: '执行节点',
  async render(container, args, ctx) {
    let info = {};
    try {
      info = await api.get('/api/system/info');
    } catch (e) {
      /* ignore */
    }

    async function load() {
      const list = await api.get('/api/workers');
      const editable = canEdit();
      container.innerHTML = `
        <div class="hint-bar">${icon('info')}<span>
          平台采用「中心调度 + 多节点并行」架构：<b>光填 IP 不够</b>，需要在那台机器上跑一个 Agent（执行端），
          由它主动来平台领取任务。接入顺序：在这里「新增执行节点」拿到令牌 → 把 <code class="inline">script-platform/agent</code>
          目录拷到目标机器（Python 3.8+，零第三方依赖）→ 用令牌启动 Agent → 节点变「在线」后即可分担任务。
          节点并发数越大，单机可同时运行的任务越多。
        </span></div>

        <div class="toolbar">
          <button class="btn primary" id="btn-new">${icon('plus', 15)} 新增执行节点</button>
          <div class="spacer"></div>
          <button class="btn" id="btn-refresh">${icon('refresh', 15)} 刷新</button>
        </div>

        <div class="card">
          <div class="card-body tight">
            <div class="table-wrap">
              <table class="tbl">
                <thead><tr>
                  <th>节点名称</th><th>状态</th><th>能力标签</th><th>并发</th><th>正在运行</th>
                  <th>IP / 主机</th><th>最后心跳</th><th>版本</th><th style="width:220px">操作</th>
                </tr></thead>
                <tbody>
                  ${
                    list.length
                      ? list
                          .map(
                            (w) => `<tr>
                      <td><div class="cell-main">${esc(w.name)} ${
                              w.is_local ? '<span class="badge plain primary" style="margin-left:4px">本机</span>' : ''
                            }</div><div class="cell-sub">${esc(w.remark || '')}</div></td>
                      <td>${statusBadge(w.enabled ? w.status : 'disabled')}</td>
                      <td>${(w.tags || []).map((t) => `<span class="tag">${esc(t)}</span>`).join('') || '-'}</td>
                      <td>${w.concurrency}</td>
                      <td>${w.running_count ? `<span class="badge running">${w.running_count}</span>` : '0'}</td>
                      <td class="mono">${esc(w.ip || '-')}<div class="cell-sub">${esc(w.host || '')}</div></td>
                      <td>${esc(fmtRelative(w.last_heartbeat))}</td>
                      <td class="mono">${esc(w.version || '-')}</td>
                      <td>
                        ${
                          w.is_local
                            ? `<span class="cell-sub">请到「系统设置」调整本机节点</span>`
                            : `<button class="btn xs" data-edit="${w.id}">${icon('edit', 13)} 设置</button>
                               <button class="btn xs" data-key="${w.id}">${icon('key', 13)} 令牌</button>
                               <button class="btn xs ${w.enabled ? '' : 'primary'}" data-toggle="${w.id}">${
                                w.enabled ? '停用' : '启用'
                              }</button>
                               <button class="btn xs danger" data-del="${w.id}">${icon('trash', 13)}</button>`
                        }
                      </td>
                    </tr>`
                          )
                          .join('')
                      : `<tr><td colspan="9"><div class="empty">还没有远程执行节点，点击「新增执行节点」开始接入</div></td></tr>`
                  }
                </tbody>
              </table>
            </div>
          </div>
        </div>`;

      ctx.setSubtitle(`共 ${list.length} 个节点，在线 ${list.filter((w) => w.status === 'online').length} 个`);

      const btnNew = $('#btn-new', container);
      btnNew.disabled = !editable;
      btnNew.addEventListener('click', () => {
        formModal({
          title: '新增执行节点',
          fields: [
            { name: 'name', label: '节点名称', required: true, placeholder: '例如：影刀节点-01' },
            {
              name: 'tags',
              label: '能力标签',
              default: TAG_PRESETS,
              help: TAG_HELP,
            },
            { name: 'concurrency', label: '并发数', type: 'number', default: 2, help: '该节点同时可运行的任务数' },
            { name: 'remark', label: '备注', full: true },
          ],
          async onSubmit(values, { close }) {
            const created = await api.post('/api/workers', values);
            close();
            toast('节点已创建', 'success');
            await load();
            showTokenModal(created, info);
          },
        });
      });

      $('#btn-refresh', container).addEventListener('click', load);

      container.querySelectorAll('[data-edit]').forEach((btn) =>
        btn.addEventListener('click', () => {
          const worker = list.find((w) => String(w.id) === btn.dataset.edit);
          formModal({
            title: `编辑节点：${worker.name}`,
            fields: [
              { name: 'name', label: '节点名称', required: true },
              { name: 'tags', label: '能力标签', help: TAG_HELP },
              { name: 'concurrency', label: '并发数', type: 'number' },
              { name: 'remark', label: '备注', full: true },
            ],
            values: { ...worker, tags: (worker.tags || []).join(',') },
            async onSubmit(values, { close }) {
              await api.put('/api/workers/' + worker.id, values);
              close();
              toast('已保存', 'success');
              load();
            },
          });
        })
      );

      container.querySelectorAll('[data-key]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const ok = await confirmBox('重置令牌后，原令牌将立即失效，需要更新该节点 Agent 的配置。是否继续？', {
            danger: true,
            okText: '重置令牌',
          });
          if (!ok) return;
          const updated = await api.post(`/api/workers/${btn.dataset.key}/reset-key`);
          showTokenModal(updated, info);
          load();
        })
      );

      container.querySelectorAll('[data-toggle]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const worker = list.find((w) => String(w.id) === btn.dataset.toggle);
          await api.put('/api/workers/' + worker.id, { enabled: !worker.enabled });
          toast(worker.enabled ? '节点已停用' : '节点已启用', 'success');
          load();
        })
      );

      container.querySelectorAll('[data-del]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const ok = await confirmBox('删除后该节点将无法再领取任务，确定删除？', { danger: true, okText: '删除' });
          if (!ok) return;
          await api.del('/api/workers/' + btn.dataset.del);
          toast('已删除', 'success');
          load();
        })
      );
    }

    await load();
    const timer = setInterval(load, 8000);
    return () => clearInterval(timer);
  },
};
