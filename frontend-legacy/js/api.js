/* 后端接口封装 */
const TOKEN_KEY = 'sp_token';
const USER_KEY = 'sp_user';

// 登录态失效只处理一次：老标签页（看板 / 任务页）有自己的定时器，
// 失效后仍会每 5 秒请求一次并收到 401，把服务端日志刷爆、页面也越来越卡。
let redirecting = false;

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || '';
}

export function setSession(token, user) {
  localStorage.setItem(TOKEN_KEY, token);
  if (user) localStorage.setItem(USER_KEY, JSON.stringify(user));
}

export function getUser() {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) || 'null');
  } catch (e) {
    return null;
  }
}

export function clearSession() {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
}

export function isAdmin() {
  const user = getUser();
  return user && user.role === 'admin';
}

export function canEdit() {
  const user = getUser();
  return user && (user.role === 'admin' || user.role === 'operator');
}

async function request(path, { method = 'GET', body, raw = false, headers = {} } = {}) {
  const options = { method, headers: { ...headers } };
  const token = getToken();
  if (token) options.headers['Authorization'] = 'Bearer ' + token;
  if (body instanceof FormData) {
    options.body = body;
  } else if (body !== undefined && body !== null) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  let resp;
  try {
    resp = await fetch(path, options);
  } catch (err) {
    throw new Error('无法连接服务器，请确认平台服务是否运行');
  }
  if (resp.status === 401) {
    const hadToken = !!token;
    clearSession();
    if (!location.hash.startsWith('#/login')) location.hash = '#/login';
    if (hadToken && !redirecting) {
      // 带着已失效的登录态 → 整个页面重载一次，一次性清掉页面上所有轮询定时器
      // （否则会一直 401 空转；登录页自身的请求失败不会触发重载，不会死循环）
      redirecting = true;
      setTimeout(() => location.reload(), 50);
    }
    throw new Error('登录状态已失效，请重新登录');
  }
  if (raw) {
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    return resp;
  }
  const text = await resp.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (e) {
      data = text;
    }
  }
  if (!resp.ok) {
    let msg = 'HTTP ' + resp.status;
    if (data && typeof data === 'object') msg = data.detail || data.message || msg;
    else if (typeof data === 'string' && data) msg = data;
    if (Array.isArray(msg)) msg = msg.map((m) => m.msg || JSON.stringify(m)).join('；');
    throw new Error(msg);
  }
  return data;
}

export const api = {
  get: (path) => request(path),
  post: (path, body) => request(path, { method: 'POST', body }),
  put: (path, body) => request(path, { method: 'PUT', body }),
  del: (path) => request(path, { method: 'DELETE' }),
  upload: (path, formData) => request(path, { method: 'POST', body: formData }),
  raw: (path) => request(path, { raw: true }),
  // 带登录态取二进制并生成可在 <img> 中显示的 objectURL（用于任务截图）
  blobUrl: async (path) => {
    const resp = await request(path, { raw: true });
    return URL.createObjectURL(await resp.blob());
  },
};

export async function download(path, fallbackName = 'download') {
  const resp = await api.raw(path);
  const blob = await resp.blob();
  let filename = fallbackName;
  const disposition = resp.headers.get('content-disposition') || '';
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  const plain = /filename="?([^";]+)"?/i.exec(disposition);
  if (utf8) filename = decodeURIComponent(utf8[1]);
  else if (plain && plain[1].trim()) filename = plain[1].trim();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function openDownload(path) {
  window.open(path, '_blank');
}

export function qs(params) {
  const search = new URLSearchParams();
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') search.append(key, value);
  });
  const text = search.toString();
  return text ? '?' + text : '';
}
