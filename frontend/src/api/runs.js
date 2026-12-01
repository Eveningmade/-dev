import { buildQuery, request } from './request';

export const runs = (params) => request('/api/runs' + buildQuery(params));

export const run = (id) => request('/api/runs/' + id);

export const runLogs = (id, offset = 0) => request(`/api/runs/${id}/logs?offset=${offset}`);

export const cancelRun = (id) => request(`/api/runs/${id}/cancel`, { method: 'POST' });

export const retryRun = (id) => request(`/api/runs/${id}/retry`, { method: 'POST' });
