import { request } from './request';

export const login = (username, password) =>
  request('/api/auth/login', { method: 'POST', body: { username, password } });

export const me = () => request('/api/auth/me');
