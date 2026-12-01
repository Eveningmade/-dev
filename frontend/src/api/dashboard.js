import { request } from './request';

/** 总览大屏：概览指标 + 系统状态 + 趋势 */
export const dashboard = () => request('/api/dashboard/all');

/** 运行概览：任务统计与趋势 */
export const runOverview = () => request('/api/runs/overview');
