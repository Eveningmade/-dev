import { request } from './request';

export const insightsTables = () => request('/api/insights/tables');

export const insightRows = (table, params) =>
  request(`/api/insights/tables/${encodeURIComponent(table)}/rows?${new URLSearchParams(params)}`);

export const insightLineage = (table, pipelineId) =>
  request(`/api/insights/tables/${encodeURIComponent(table)}/lineage?pipeline_id=${pipelineId}`);

export const insightQuery = (message, pipelineId) =>
  request('/api/insights/query', { method: 'POST', body: { message, pipeline_id: pipelineId } });
