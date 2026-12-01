/* 总览 */
import { api } from '../api.js';
import { $, esc, fmtDuration, fmtRelative, icon, progressBar, statusBadge, fmtTime } from '../ui.js';
import { navigate } from '../router.js';

function statCard({ label, value, foot, ico, accent }) {
  return `<div class="stat ${accent ? 'accent' : ''}">
      <div class="label">${ico ? `<span class="ico">${icon(ico, 15)}</span>` : ''}${esc(label)}</div>
      <div class="value">${esc(value)}</div>
      <div class="foot">${foot || ''}</div>
    </div>`;
}

function chartHtml(trend) {
  const max = Math.max(1, ...trend.map((d) => d.total));
  return `<div class="chart">
    ${trend
      .map(
        (day) => `<div class="col" title="${day.date} 共 ${day.total} 个任务">
        <div class="bars">
          <div class="bar success" style="height:${Math.max(2, (day.success / max) * 100)}%"></div>
          <div class="bar failed" style="height:${Math.max(2, (day.failed / max) * 100)}%"></div>
          <div class="bar other" style="height:${Math.max(2, ((day.timeout + day.canceled) / max) * 100)}%"></div>
        </div>
        <div class="lb">${esc(day.date)}</div>
      </div>`
      )
      .join('')}
  </div>
  <div class="chart-legend">
    <span><i style="background:#94a3b8"></i>成功</span>
    <span><i style="background:#dc2626"></i>失败</span>
    <span><i style="background:#e5e7eb"></i>超时/取消</span>
  </div>`;
}

export default {
  title: '总览',
  async render(container, args, ctx) {
    let disposed = false;

    async function load() {
      let data;
      let info;
      try {
        const bundle = await api.get('/api/dashboard/all');
        data = bundle.overview;
        info = bundle.system;
      } catch (err) {
        try {
          [data, info] = await Promise.all([api.get('/api/runs/overview'), api.get('/api/system/info')]);
        } catch (fallbackErr) {
          container.innerHTML = `<div class="hint-bar danger">${icon('warn')}<span>${esc(fallbackErr.message)}</span></div>`;
          return;
        }
      }
      if (disposed) return;
      const today = data.today;
      const successRate = today.total ? Math.round(((today.success || 0) / today.total) * 100) : 0;

      container.innerHTML = `
        <div class="grid cols-6" style="margin-bottom:18px">
          ${statCard({ label: '今日任务', value: today.total, ico: 'chart', foot: `累计 ${data.all_time_total} 次` })}
          ${statCard({
            label: '今日成功',
            value: today.success,
            ico: 'check',
            foot: `成功率 ${successRate}%`,
          })}
          ${statCard({ label: '今日失败', value: today.failed, ico: 'warn', foot: `超时 ${today.timeout} 次` })}
          ${statCard({ label: '执行中', value: data.running_count, ico: 'play', foot: `平均耗时 ${fmtDuration(data.avg_duration_ms)}` })}
          ${statCard({ label: '排队中', value: data.queue_size, ico: 'schedule', foot: '等待节点领取' })}
          ${statCard({
            label: '在线节点',
            value: `${info.workers.online}/${info.workers.total}`,
            ico: 'server',
            foot: `本机并发 ${info.workers.local_concurrency}`,
          })}
        </div>

        <div class="grid cols-2" style="align-items:start">
          <div class="card">
            <div class="card-head">
              <h3>近 7 天执行趋势</h3>
              <div class="actions"><span class="badge plain">共 ${esc(data.script_count)} 个脚本</span></div>
            </div>
            <div class="card-body">${chartHtml(data.trend)}</div>
          </div>

          <div class="card">
            <div class="card-head">
              <h3>平台运行状态</h3>
              <div class="actions">
                <span class="badge ${info.scheduler.running ? 'success' : 'failed'}">调度器${
        info.scheduler.running ? '运行中' : '未启动'
      }</span>
              </div>
            </div>
            <div class="card-body">
              <dl class="desc">
                <dt>访问地址</dt><dd>${(info.access_urls || []).map((u) => `<code class="inline">${esc(u)}</code>`).join(' ')}</dd>
                <dt>影刀命令行</dt><dd>${info.yingdao_cli ? `<code class="inline">${esc(info.yingdao_cli)}</code>` : '<span class="badge failed">未配置</span>'}</dd>
                <dt>Python</dt><dd><code class="inline">${esc(info.python_exe)}</code></dd>
                <dt>数据库</dt><dd><code class="inline">${esc(info.database)}</code></dd>
                <dt>数据目录</dt><dd><code class="inline">${esc(info.data_dir)}</code></dd>
                <dt>运行环境</dt><dd>${esc(info.platform)} · <code class="inline">Python ${esc(info.python)}</code></dd>
              </dl>
              <div class="row" style="margin-top:16px">
                <button class="btn primary" id="go-scripts">${icon('script', 15)} 导入脚本</button>
                <button class="btn" id="go-platforms">${icon('link', 15)} 平台与登录</button>
                <button class="btn" id="go-accounts">${icon('key', 15)} 平台账号</button>
                <button class="btn" id="go-schedules">${icon('schedule', 15)} 新建定时任务</button>
                <button class="btn" id="go-runs">${icon('terminal', 15)} 查看任务日志</button>
              </div>
            </div>
          </div>
        </div>

        <div class="card" style="margin-top:18px">
          <div class="card-head">
            <h3>正在执行 / 排队中</h3>
            <div class="actions"><span class="badge plain">每 5 秒自动刷新</span></div>
          </div>
          <div class="card-body tight">
            ${
              data.running.length || data.queued.length
                ? `<div class="table-wrap"><table class="tbl">
                    <thead><tr><th>编号</th><th>脚本</th><th>状态</th><th style="width:170px">进度</th><th>节点</th><th>触发</th><th>开始时间</th><th></th></tr></thead>
                    <tbody>
                      ${data.running
                        .map(
                          (run) => `<tr>
                            <td class="mono">#${run.id}</td>
                            <td><div class="cell-main">${esc(run.script_name)}</div><div class="cell-sub">${esc(run.script_code)}</div></td>
                            <td>${statusBadge(run.status)}</td>
                            <td>${progressBar(run.progress)}</td>
                            <td>${esc(run.worker_name || '-')}</td>
                            <td>${esc(run.triggered_by || '-')}</td>
                            <td class="mono">${fmtTime(run.started_at || run.queued_at)}</td>
                            <td><button class="btn xs" data-goto="${run.id}">日志</button></td>
                          </tr>`
                        )
                        .join('')}
                      ${data.queued
                        .map(
                          (run) => `<tr>
                            <td class="mono">#${run.id}</td>
                            <td><div class="cell-main">${esc(run.script_name)}</div><div class="cell-sub">${esc(run.script_code)}</div></td>
                            <td>${statusBadge(run.status)}</td>
                            <td><span class="cell-sub">等待节点</span></td>
                            <td>-</td>
                            <td>${esc(run.triggered_by || '-')}</td>
                            <td class="mono">${fmtTime(run.queued_at)}</td>
                            <td><button class="btn xs" data-goto="${run.id}">日志</button></td>
                          </tr>`
                        )
                        .join('')}
                    </tbody></table></div>`
                : `<div class="empty">当前没有正在执行或排队的任务</div>`
            }
          </div>
        </div>`;

      ctx.setSubtitle(`更新于 ${fmtRelative(new Date().toISOString())}`);

      $('#go-scripts', container).addEventListener('click', () => navigate('/scripts'));
      $('#go-platforms', container).addEventListener('click', () => navigate('/platforms'));
      $('#go-accounts', container).addEventListener('click', () => navigate('/accounts'));
      $('#go-schedules', container).addEventListener('click', () => navigate('/schedules'));
      $('#go-runs', container).addEventListener('click', () => navigate('/runs'));
      container.querySelectorAll('[data-goto]').forEach((btn) => {
        btn.addEventListener('click', () => navigate('/runs/' + btn.dataset.goto));
      });
    }

    await load();
    // 后台标签页不轮询：同时开着多个页面时，隐藏页的定时请求会白白把服务端打满
    const timer = setInterval(() => {
      if (!document.hidden) load();
    }, 5000);
    return () => {
      disposed = true;
      clearInterval(timer);
    };
  },
};
