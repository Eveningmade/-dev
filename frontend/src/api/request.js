/**
 * 统一请求层：Token 注入、错误归一化、文件下载、查询串拼装。
 * 页面/组件不要直接 fetch，统一走 api/* 模块。
 */
const TOKEN_KEY = 'vue_sp_token';

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || '';
}

export function setToken(token) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

export function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
}

/** 过滤空值后拼查询串：{ page: 1, keyword: '' } -> "?page=1" */
export function buildQuery(params = {}) {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== '' && value !== null && value !== undefined) search.set(key, value);
  });
  const text = search.toString();
  return text ? `?${text}` : '';
}

export async function request(path, { method = 'GET', body } = {}) {
  const headers = {};
  const token = getToken();
  if (token) headers.Authorization = 'Bearer ' + token;
  if (body !== undefined) headers['Content-Type'] = 'application/json';

  let resp;
  try {
    resp = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (err) {
    throw new Error('网络异常，请检查服务是否已启动');
  }

  const text = await resp.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!resp.ok) {
    const detail = data && typeof data === 'object' ? data.detail || data.message : data;
    const error = new Error(detail || 'HTTP ' + resp.status);
    error.status = resp.status;
    if (resp.status === 401) clearToken();
    throw error;
  }
  return data;
}

export async function download(path, fallbackName = 'download') {
  const token = getToken();
  const resp = await fetch(path, { headers: token ? { Authorization: 'Bearer ' + token } : {} });
  if (!resp.ok) throw new Error('HTTP ' + resp.status);
  const blob = await resp.blob();
  const disposition = resp.headers.get('content-disposition') || '';
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  const plain = /filename="?([^";]+)"?/i.exec(disposition);
  const name = utf8 ? decodeURIComponent(utf8[1]) : plain ? plain[1].trim() : fallbackName;
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function runSocketUrl(runId) {
  const token = encodeURIComponent(getToken());
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  return `${scheme}://${location.host}/ws/runs/${runId}?token=${token}`;
}

/** 兼容旧调用：返回一个关闭函数 */
export function openRunStream(runId, onMessage) {
  const socket = new WebSocket(runSocketUrl(runId));
  socket.onmessage = (event) => {
    try {
      onMessage(JSON.parse(event.data));
    } catch {
      /* 忽略非 JSON 心跳 */
    }
  };
  return () => socket.close();
}
