const TOKEN_KEY = 'chat_sp_token';

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || '';
}

export function setToken(token) {
  localStorage.setItem(TOKEN_KEY, token);
}

export function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
}

async function request(path, { method = 'GET', body } = {}) {
  const headers = {};
  const token = getToken();
  if (token) headers.Authorization = 'Bearer ' + token;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const resp = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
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
    throw new Error(detail || 'HTTP ' + resp.status);
  }
  return data;
}

export const api = {
  login: (username, password) => request('/api/auth/login', { method: 'POST', body: { username, password } }),
  me: () => request('/api/auth/me'),
  skills: () => request('/api/agent/skills'),
  chat: (message, dryRun = false, pipelineId = null) => {
    const body = { message, dry_run: dryRun };
    if (pipelineId) body.pipeline_id = pipelineId;
    return request('/api/agent/chat', { method: 'POST', body });
  },
  run: (id) => request(`/api/agent/runs/${id}`),
  runStream: (runId, onMessage) => {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    const token = encodeURIComponent(getToken());
    const socket = new WebSocket(`${scheme}://${location.host}/ws/runs/${runId}?token=${token}`);
    socket.onmessage = (event) => onMessage(JSON.parse(event.data));
    return () => socket.close();
  },
  download: async (path, fallbackName = 'download') => {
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
  },
};
