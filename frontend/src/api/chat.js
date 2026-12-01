import { request } from './request';

export const skills = () => request('/api/agent/skills');

export const chat = (message, dryRun = false, pipelineId = null) => {
  const body = { message, dry_run: dryRun };
  if (pipelineId) body.pipeline_id = pipelineId;
  return request('/api/agent/chat', { method: 'POST', body });
};
