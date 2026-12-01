/* 路由工具（独立模块，避免页面与 app.js 形成循环依赖） */

export function navigate(path) {
  const target = '#' + (path.startsWith('/') ? path : '/' + path);
  if (location.hash === target) return;
  location.hash = target;
}

export function parseHash() {
  const raw = location.hash.replace(/^#/, '') || '/dashboard';
  // 支持 #/runs?pipeline=10 这种带查询串的地址：path 只取问号前的部分
  const [pathPart, queryPart = ''] = raw.split('?');
  const parts = pathPart.split('/').filter(Boolean);
  const query = {};
  new URLSearchParams(queryPart).forEach((value, key) => {
    query[key] = value;
  });
  return { path: '/' + (parts[0] || 'dashboard'), args: parts.slice(1), query };
}

export function currentPath() {
  return parseHash().path;
}
