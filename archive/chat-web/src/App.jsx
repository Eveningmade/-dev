import React, { useEffect, useRef, useState } from 'react';
import {
  BarChart3, Bot, Download, ExternalLink, FileText, Loader2, LogOut, Play,
  RefreshCw, Search, Send, Settings, Sparkles, Terminal, User,
} from 'lucide-react';
import { api, clearToken, getToken, setToken } from './lib/api';
import { Badge } from './components/ui/badge';
import { Button } from './components/ui/button';
import { Card, CardBody, CardHeader } from './components/ui/card';
import { Input } from './components/ui/input';
import { Textarea } from './components/ui/textarea';

const QUICK = ['帮我抓取今天的数据', '今天巨量引擎的消耗怎么样？', '生成昨日抓取日报', '有哪些取数任务'];
const SKILL_ICONS = {
  daily_fetch: RefreshCw, run_status: BarChart3, list_pipelines: FileText,
  data_query: BarChart3, bi_summary: BarChart3, daily_digest: FileText,
};
const STATUS = {
  success: { label: '执行成功', tone: 'neutral' },
  failed: { label: '执行失败', tone: 'danger' },
  running: { label: '正在执行', tone: 'brand' },
  queued: { label: '排队中', tone: 'warning' },
  timeout: { label: '执行超时', tone: 'warning' },
  canceled: { label: '已取消', tone: 'neutral' },
};

function toneOf(status) {
  return (STATUS[status] || { tone: 'neutral' }).tone;
}

function stageText(card) {
  const name = card.title || '取数任务';
  const progress = card.progress || 0;
  if (card.status === 'queued') return `正在为您调度「${name}」，排队中…`;
  if (card.status === 'running') return `正在抓取「${name}」，进度 ${progress}%…`;
  if (card.status === 'success') return `「${name}」执行完成`;
  if (card.status === 'failed') return `「${name}」执行失败，请查看日志`;
  return `「${name}」${STATUS[card.status]?.label || card.status || '准备中'}`;
}

function Login({ onLogin }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit(ev) {
    ev.preventDefault();
    setBusy(true);
    setError('');
    try {
      const data = await api.login(username.trim(), password);
      setToken(data.token);
      onLogin(data.user);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-gray-50 px-6">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <div className="mb-3 grid h-10 w-10 place-items-center rounded-md bg-gray-800 text-white">
            <Sparkles size={18} />
          </div>
          <h1 className="text-xl font-semibold text-gray-900">智能助手</h1>
          <p className="mt-1 text-sm text-gray-500">使用平台账号登录，即可用自然语言调用取数任务</p>
        </CardHeader>
        <CardBody>
          <form onSubmit={submit} className="space-y-4">
            <div className="space-y-1.5">
              <label className="text-sm text-gray-600">用户名</label>
              <Input value={username} onChange={(e) => setUsername(e.target.value)} autoFocus required />
            </div>
            <div className="space-y-1.5">
              <label className="text-sm text-gray-600">密码</label>
              <Input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required />
            </div>
            {error && <p className="text-sm text-red-700">{error}</p>}
            <Button type="submit" className="w-full" disabled={busy}>
              {busy && <Loader2 size={15} className="animate-spin" />}
              登录
            </Button>
          </form>
        </CardBody>
      </Card>
    </div>
  );
}

function PipelineCard({ card, onRun }) {
  const [query, setQuery] = useState('');
  const keyword = query.trim().toLowerCase();
  const items = (card.items || []).filter((item) =>
    `${item.name} ${item.code || ''} ${item.id}`.toLowerCase().includes(keyword)
  );

  return (
    <Card className="mt-3 w-full">
      <CardHeader className="flex items-center gap-2">
        <FileText size={15} className="text-gray-500" />
        <span className="text-sm font-medium text-gray-900">{card.title}</span>
        <Badge className="ml-auto">{items.length} 项</Badge>
      </CardHeader>
      <div className="flex flex-wrap items-center gap-3 border-b border-gray-200 px-4 py-2.5">
        <div className="relative w-full max-w-xs">
          <Search size={13} className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
          <Input
            className="pl-8"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索任务名称或编号…"
          />
        </div>
        <span className="text-xs text-gray-400">{card.hint}</span>
      </div>
      <div>
        {items.map((item) => (
          <div
            key={item.id}
            className="flex items-center gap-3 border-b border-gray-100 px-4 py-2.5 last:border-0 hover:bg-gray-50"
          >
            <code className="rounded bg-gray-100 px-2 py-1 font-mono text-xs text-gray-600">#{item.id}</code>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm text-gray-900">{item.name}</p>
              <p className="truncate font-mono text-[11px] text-gray-400">{item.code}</p>
            </div>
            <Badge tone={toneOf(item.status)}>{item.status_label}</Badge>
            <span className="hidden w-24 text-right text-[11px] text-gray-400 sm:block">
              {item.last_run_at || '未运行'}
            </span>
            <Button size="sm" onClick={() => onRun(item)}>
              <Play size={12} /> 运行
            </Button>
          </div>
        ))}
        {!items.length && <div className="p-8 text-center text-sm text-gray-400">没有匹配的任务</div>}
      </div>
    </Card>
  );
}

function RunCard({ card, onPoll, onDownload }) {
  const meta = STATUS[card.status] || { label: card.status || '未知', tone: 'neutral' };
  const done = !['queued', 'running'].includes(card.status);
  const progress = card.progress || 0;
  return (
    <Card className="mt-3 w-full">
      <CardHeader className="flex items-center gap-2">
        <Terminal size={15} className="text-gray-500" />
        <span className="text-sm font-medium text-gray-900">{card.title}</span>
        <Badge tone={meta.tone} className="ml-auto">{meta.label}</Badge>
      </CardHeader>
      <div className="border-b border-gray-200 px-4 py-3">
        <div className="flex justify-between text-xs text-gray-600">
          <span>{stageText(card)}</span>
          <b className="font-mono text-gray-700">{progress}%</b>
        </div>
        <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-gray-100">
          <div className="h-full rounded-full bg-brand transition-all" style={{ width: `${progress}%` }} />
        </div>
        {card.log_tail && (
          <pre className="mt-3 max-h-24 overflow-auto whitespace-pre-wrap break-all rounded-md bg-gray-50 p-2 font-mono text-[11px] text-gray-500">
            {card.log_tail}
          </pre>
        )}
      </div>
      <CardBody className="space-y-1.5">
        <div className="flex justify-between text-xs text-gray-500">
          <span>任务编号</span>
          <code className="rounded bg-gray-100 px-2 py-1 font-mono text-xs">#{card.run_id}</code>
        </div>
        <div className="flex justify-between text-xs text-gray-500">
          <span>入库条数</span>
          <span className="text-sm font-semibold text-gray-900">{card.rows || 0}</span>
        </div>
        {card.error && <p className="text-xs text-red-700">{card.error}</p>}
      </CardBody>
      <div className="flex flex-wrap justify-end gap-2 border-t border-gray-200 bg-gray-50 px-4 py-2">
        {!done && (
          <Button variant="outline" size="sm" onClick={() => onPoll(card.run_id)}>
            <RefreshCw size={12} /> 刷新状态
          </Button>
        )}
        {done && card.exports?.result && (
          <Button variant="outline" size="sm" onClick={() => onDownload(card.exports.result, `run_${card.run_id}_结果.xlsx`)}>
            <Download size={12} /> 导出 Excel
          </Button>
        )}
        {done && card.exports?.dict && (
          <Button variant="outline" size="sm" onClick={() => onDownload(card.exports.dict, '任务字典表.xlsx')}>
            <FileText size={12} /> 字典表
          </Button>
        )}
      </div>
    </Card>
  );
}

function LinkCard({ card }) {
  return (
    <Card className="mt-3 w-full">
      <CardHeader className="flex items-center gap-2">
        <BarChart3 size={15} className="text-gray-500" />
        <span className="text-sm font-medium text-gray-900">{card.title}</span>
        <span className="ml-auto text-xs text-gray-500">{card.summary}</span>
      </CardHeader>
      <CardBody className="space-y-1.5">
        <div className="flex justify-between text-xs text-gray-500">
          <span>关联指标</span>
          <span className="text-sm font-medium text-gray-900">{card.metric}</span>
        </div>
        <div className="flex justify-between text-xs text-gray-500">
          <span>下钻方式</span>
          <span>保持 BI 深度分析体验</span>
        </div>
      </CardBody>
      <div className="flex justify-end border-t border-gray-200 bg-gray-50 px-4 py-2">
        <a
          href="http://127.0.0.1:8000/#/insights"
          target="_blank"
          rel="noreferrer"
          className="inline-flex h-8 items-center gap-2 rounded-md bg-brand px-3 text-xs font-medium text-white hover:bg-brand-dark"
        >
          <ExternalLink size={12} /> {card.label || '查看详情'}
        </a>
      </div>
    </Card>
  );
}

function TableCard({ card }) {
  const columns = card.columns || [];
  const rows = (card.rows || []).slice(0, 20);
  return (
    <Card className="mt-3 w-full">
      <CardHeader className="flex items-center gap-2">
        <FileText size={15} className="text-gray-500" />
        <span className="text-sm font-medium text-gray-900">{card.title}</span>
        <span className="ml-auto text-xs text-gray-500">{card.summary}</span>
      </CardHeader>
      <div className="max-h-80 overflow-auto px-4 py-3">
        <table className="w-full border-collapse text-left text-xs">
          <thead className="sticky top-0 bg-gray-50 text-gray-500">
            <tr>{columns.map((col) => <th key={col.key} className="border-b border-gray-200 px-3 py-2 font-medium">{col.label}</th>)}</tr>
          </thead>
          <tbody>
            {rows.map((row, i) => (
              <tr key={i} className="hover:bg-gray-50">
                {columns.map((col) => (
                  <td key={col.key} className="max-w-[220px] truncate border-b border-gray-100 px-3 py-2 text-gray-700">
                    {String(row[col.key] ?? '-')}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        {!rows.length && <div className="py-8 text-center text-sm text-gray-400">没有匹配的记录</div>}
      </div>
      <details className="border-t border-gray-200">
        <summary className="cursor-pointer px-4 py-2 text-xs text-gray-500">查看 SQL（只读）</summary>
        <pre className="overflow-x-auto px-4 pb-3 font-mono text-[11px] text-gray-600">{card.sql}</pre>
      </details>
    </Card>
  );
}

function DigestCard({ card }) {
  return (
    <Card className="mt-3 w-full">
      <CardHeader className="flex items-center gap-2">
        <FileText size={15} className="text-gray-500" />
        <span className="text-sm font-medium text-gray-900">{card.title}</span>
        <span className="ml-auto text-xs text-gray-500">{card.summary}</span>
      </CardHeader>
      <CardBody className="space-y-1.5">
        {(card.items || []).map((item, i) => (
          <div key={i} className="flex items-start gap-2 text-sm leading-7 text-gray-700">
            <span className="mt-2.5 h-1.5 w-1.5 shrink-0 rounded-full bg-brand" />
            {item}
          </div>
        ))}
      </CardBody>
    </Card>
  );
}

function ChartCard({ card, onDownload }) {
  const rows = (card.rows || []).slice(0, 12);
  const values = rows.map((r) => Number(r.value) || 0);
  const max = Math.max(...values, 1);
  const width = 640;
  const height = 180;
  const pad = 28;
  const step = (width - pad * 2) / Math.max(rows.length, 1);
  const semantic = card.semantic || {};
  const params = new URLSearchParams();
  if (semantic.pipeline_id) params.set('pipeline_id', semantic.pipeline_id);
  if (semantic.date_start) params.set('start', semantic.date_start);
  if (semantic.date_end) params.set('end', semantic.date_end);

  return (
    <Card className="mt-3 w-full">
      <CardHeader className="flex items-center gap-2">
        <BarChart3 size={15} className="text-gray-500" />
        <span className="text-sm font-medium text-gray-900">{card.title}</span>
        <span className="ml-auto text-xs text-gray-500">{card.summary}</span>
      </CardHeader>
      <div className="px-4 py-3">
        {rows.length ? (
          <svg viewBox={`0 0 ${width} ${height}`} className="h-44 w-full" preserveAspectRatio="xMidYMid meet">
            <line x1={pad} y1={height - pad} x2={width - pad} y2={height - pad} stroke="#e5e7eb" />
            {rows.map((row, i) => {
              const value = Number(row.value) || 0;
              const h = Math.max((value / max) * (height - pad * 2), 1);
              return (
                <g key={`${row.dim}-${i}`}>
                  <rect x={pad + i * step + step * 0.2} y={height - pad - h} width={step * 0.6} height={h} rx="3" fill="#2563eb">
                    <title>{`${row.dim}: ${row.value}`}</title>
                  </rect>
                  <text x={pad + i * step + step / 2} y={height - 8} textAnchor="middle" fontSize="10" fill="#6b7280">
                    {String(row.dim).slice(-5)}
                  </text>
                </g>
              );
            })}
          </svg>
        ) : (
          <div className="py-8 text-center text-sm text-gray-400">暂无数据</div>
        )}
      </div>
      <div className="flex flex-wrap gap-4 border-t border-gray-200 bg-gray-50 px-4 py-2 text-xs text-gray-500">
        <span>语义映射 <b className="text-gray-900">{semantic.metric_cn}</b> <code className="rounded bg-gray-100 px-2 py-1 font-mono">{semantic.metric}</code></span>
        <span>维度 <b className="text-gray-900">{semantic.dimension_cn}</b></span>
      </div>
      <details className="border-t border-gray-200">
        <summary className="cursor-pointer px-4 py-2 text-xs text-gray-500">查看 SQL（只读）</summary>
        <pre className="overflow-x-auto px-4 pb-3 font-mono text-[11px] text-gray-600">{card.sql}</pre>
      </details>
      <div className="flex justify-end gap-2 border-t border-gray-200 bg-gray-50 px-4 py-2">
        {semantic.pipeline_id && (
          <Button variant="outline" size="sm" onClick={() => onDownload(`/api/export/result?${params.toString()}`, `${semantic.table || 'data'}_结果.xlsx`)}>
            <Download size={12} /> 导出数据
          </Button>
        )}
      </div>
    </Card>
  );
}

function SuggestCard({ card, onQuick }) {
  return (
    <Card className="mt-3 w-full">
      <CardHeader>
        <span className="text-sm font-medium text-gray-900">{card.title}</span>
      </CardHeader>
      <CardBody className="flex flex-wrap gap-2">
        {(card.items || []).map((item) => (
          <button
            key={item.text}
            className="rounded-full border border-gray-300 bg-white px-4 py-1.5 text-xs text-gray-600 hover:border-brand hover:text-brand"
            onClick={() => onQuick(item.text)}
          >
            {item.text}
          </button>
        ))}
      </CardBody>
    </Card>
  );
}

function Chat({ user, onLogout }) {
  const [skills, setSkills] = useState([]);
  const [role, setRole] = useState('');
  const [messages, setMessages] = useState([
    {
      role: 'assistant',
      text: '你好，我是智能助手。试着说「帮我抓取今天的数据」，我会调用后台取数任务并把结果回传给你。',
      card: null,
    },
  ]);
  const [input, setInput] = useState('');
  const [dryRun, setDryRun] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const logRef = useRef(null);
  const streamsRef = useRef(new Map());

  useEffect(() => {
    api.skills().then(setSkills).catch(() => {});
    api.me().then((data) => setRole(data.role || data.user?.role || '')).catch(() => {});
  }, []);

  useEffect(() => {
    const pending = messages.filter((m) => m.card && ['queued', 'running'].includes(m.card.status));
    pending.forEach((msg) => {
      const runId = msg.card.run_id;
      if (streamsRef.current.has(runId)) return;
      const close = api.runStream(runId, (run) => {
        if (!run.status) return;
        const rows = (run.summary || {})['入库成功'] || (run.summary || {})['提取条数'] || run.rows || 0;
        setMessages((prev) =>
          prev.map((m) =>
            m.card && m.card.run_id === runId
              ? {
                  ...m,
                  card: {
                    ...m.card,
                    status: run.status,
                    progress: run.progress || 0,
                    rows,
                    log_tail: run.log_tail || m.card.log_tail || '',
                  },
                }
              : m
          )
        );
        if (run.done) {
          close();
          streamsRef.current.delete(runId);
        }
      });
      streamsRef.current.set(runId, close);
    });
  }, [messages]);

  useEffect(() => () => {
    streamsRef.current.forEach((close) => close());
    streamsRef.current.clear();
  }, []);

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [messages]);

  async function send(text, options = {}) {
    const value = (text || input).trim();
    if (!value || busy) return;
    setInput('');
    setBusy(true);
    setMessages((prev) => [
      ...prev,
      { role: 'user', text: options.display || value, card: null },
      { role: 'assistant', text: '正在理解您的指令…', card: null },
    ]);
    try {
      const result = await api.chat(value, dryRun, options.pipeline_id || null);
      setMessages((prev) => {
        const next = [...prev];
        next[next.length - 1] = { role: 'assistant', text: result.reply, card: result.card, skill: result.skill };
        return next;
      });
    } catch (err) {
      setMessages((prev) => {
        const next = [...prev];
        next[next.length - 1] = { role: 'assistant', text: '调用失败：' + err.message, card: null };
        return next;
      });
    } finally {
      setBusy(false);
    }
  }

  async function pollOnce(runId) {
    try {
      const run = await api.run(runId);
      const rows = (run.summary || {})['入库成功'] || (run.summary || {})['提取条数'] || 0;
      setMessages((prev) =>
        prev.map((m) =>
          m.card && m.card.run_id === runId
            ? { ...m, card: { ...m.card, status: run.status, progress: run.progress || 0, rows, log_tail: run.log_tail || '' } }
            : m
        )
      );
    } catch {
      /* ignore */
    }
  }

  async function downloadFile(path, name) {
    try {
      await api.download(path, name);
    } catch (err) {
      console.error(err);
    }
  }

  const visibleQuick = skills.length
    ? skills.map((skill) => skill.examples?.[0]).filter(Boolean).slice(0, 4)
    : QUICK;

  function runPipeline(item) {
    send('帮我抓取今天的数据', {
      pipeline_id: item.id,
      display: `运行「${item.name}」今天的数据`,
    });
  }

  function renderCard(card) {
    if (!card) return null;
    if (card.type === 'list') return <PipelineCard card={card} onRun={runPipeline} />;
    if (card.type === 'suggest') return <SuggestCard card={card} onQuick={(text) => send(text)} />;
    if (card.type === 'chart') return <ChartCard card={card} onDownload={downloadFile} />;
    if (card.type === 'link') return <LinkCard card={card} />;
    if (card.type === 'table') return <TableCard card={card} />;
    if (card.type === 'digest') return <DigestCard card={card} />;
    return <RunCard card={card} onPoll={pollOnce} onDownload={downloadFile} />;
  }

  return (
    <div className="flex h-screen flex-col bg-gray-50">
      <header className="flex h-14 shrink-0 items-center gap-3 border-b border-gray-200 bg-white px-6">
        <div className="grid h-7 w-7 place-items-center rounded bg-gray-800 text-white">
          <Sparkles size={14} />
        </div>
        <div>
          <h1 className="text-sm font-semibold text-gray-900">智能助手</h1>
          <p className="text-xs text-gray-500">RPA 数据平台 · Agent / Skill</p>
        </div>
        <div className="ml-auto flex items-center gap-3">
          <span className="text-xs text-gray-500">{user?.display_name || user?.username}</span>
          <Button variant="ghost" size="icon" title="退出登录" onClick={() => { clearToken(); onLogout(); }}>
            <LogOut size={15} />
          </Button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <aside className="hidden w-60 shrink-0 overflow-y-auto border-r border-gray-200 bg-white p-5 lg:block">
          <p className="text-xs font-medium text-gray-500">智能交互</p>
          <div className="mt-3 rounded-md border border-gray-200 bg-gray-50 px-3 py-2 text-sm text-gray-900">
            智能助手（当前）
          </div>
          {role === 'admin' && (
            <div className="mt-6 border-t border-gray-200 pt-5">
              <p className="text-xs font-medium text-gray-500">后台管理</p>
              <a
                href="http://127.0.0.1:8000"
                target="_blank"
                rel="noreferrer"
                className="mt-3 flex items-center justify-between rounded-md px-3 py-2 text-sm text-gray-600 hover:bg-gray-100"
              >
                打开 Admin 后台 <ExternalLink size={13} />
              </a>
            </div>
          )}
          <div className="mt-6 border-t border-gray-200 pt-5">
            <p className="text-xs font-medium text-gray-500">已注册 Skill</p>
            <div className="mt-3 space-y-2">
              {skills.map((skill) => {
                const Icon = SKILL_ICONS[skill.name] || Terminal;
                return (
                  <button
                    key={skill.name}
                    type="button"
                    title={skill.description}
                    onClick={() => send(skill.examples[0] || skill.name)}
                    className="flex w-full items-start gap-2 rounded-full border border-gray-200 bg-gray-100 px-3 py-2 text-left hover:bg-gray-200"
                  >
                    <Icon size={14} className="mt-0.5 shrink-0 text-gray-500" />
                    <span>
                      <span className="block text-xs font-medium text-gray-800">{skill.label || skill.name}</span>
                      <span className="mt-0.5 block text-[11px] leading-4 text-gray-500">{skill.description}</span>
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        </aside>

        <main className="flex min-w-0 flex-1 flex-col gap-4 p-6">
          <div className="mx-auto flex w-full max-w-4xl flex-wrap gap-2">
            {visibleQuick.map((q) => (
              <button
                key={q}
                className="rounded-full border border-gray-300 bg-white px-4 py-1.5 text-xs text-gray-600 hover:border-brand hover:text-brand disabled:opacity-50"
                onClick={() => send(q)}
                disabled={busy}
              >
                {q}
              </button>
            ))}
          </div>

          <div ref={logRef} className="min-h-0 flex-1 space-y-5 overflow-y-auto rounded-lg border border-gray-200 bg-white p-5">
            {messages.map((msg, index) => (
              <div key={index} className={`mx-auto flex w-full max-w-4xl gap-3 ${msg.role === 'user' ? 'flex-row-reverse' : ''}`}>
                <div className={`grid h-8 w-8 shrink-0 place-items-center rounded-full text-xs font-semibold ${
                  msg.role === 'user' ? 'bg-gray-200 text-gray-600' : 'bg-gray-800 text-white'
                }`}>
                  {msg.role === 'user' ? <User size={14} /> : <Bot size={14} />}
                </div>
                <div className={`min-w-0 ${msg.role === 'user' ? 'max-w-[70%] text-right' : 'w-full max-w-[800px]'}`}>
                  <p className="mb-1 text-xs text-gray-400">
                    {msg.role === 'user' ? '我' : '智能助手'}{msg.skill ? ` · ${msg.skill}` : ''}
                  </p>
                  <div className={`whitespace-pre-wrap break-words rounded-xl border px-4 py-2.5 text-left text-sm leading-7 ${
                    msg.role === 'user'
                      ? 'border-brand bg-brand text-white'
                      : 'border-gray-200 bg-gray-50 text-gray-800'
                  }`}>
                    {msg.text}
                  </div>
                  {msg.card && renderCard(msg.card)}
                </div>
              </div>
            ))}
          </div>

          <div className="mx-auto w-full max-w-4xl">
            {settingsOpen && (
              <div className="mb-2 flex items-center gap-3 rounded-xl border border-gray-200 bg-white px-4 py-2.5">
                <label className="flex items-center gap-2 text-xs text-gray-600">
                  <input
                    type="checkbox"
                    className="h-3.5 w-3.5 accent-brand"
                    checked={dryRun}
                    onChange={(e) => setDryRun(e.target.checked)}
                  />
                  试运行（只抓取不写业务库）
                </label>
                <span className="text-[11px] text-gray-400">仍会创建任务记录，便于查看日志</span>
              </div>
            )}
            <div className="flex items-end gap-3 rounded-xl border border-gray-200 bg-white p-3">
              <Button variant="ghost" size="icon" title="发送设置" onClick={() => setSettingsOpen((v) => !v)}>
                <Settings size={16} />
              </Button>
              <Textarea
                rows={1}
                className="min-h-[44px] rounded-xl py-3"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    send();
                  }
                }}
                placeholder="输入指令，例如：帮我抓取今天的数据"
              />
              <Button className="h-10 rounded-full px-5" onClick={() => send()} disabled={busy || !input.trim()}>
                {busy ? <Loader2 size={15} className="animate-spin" /> : <Send size={15} />}
                发送
              </Button>
            </div>
          </div>
        </main>
      </div>
    </div>
  );
}

export default function App() {
  const [token, setTokenState] = useState(getToken());
  const [user, setUser] = useState(null);

  if (!token) {
    return <Login onLogin={(u) => { setUser(u); setTokenState(getToken()); }} />;
  }
  return <Chat user={user} onLogout={() => setTokenState('')} />;
}
