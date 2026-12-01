/**
 * 统一出口：页面只 import { api } from '@/api'，
 * 接口地址/参数变化时只改对应模块，不动页面。
 */
import * as authApi from './auth';
import * as chatApi from './chat';
import * as dashboardApi from './dashboard';
import * as insightsApi from './insights';
import * as runsApi from './runs';

export {
  buildQuery,
  clearToken,
  download,
  getToken,
  openRunStream,
  request,
  runSocketUrl,
  setToken,
} from './request';

export const api = {
  ...authApi,
  ...dashboardApi,
  ...chatApi,
  ...insightsApi,
  ...runsApi,
};

export default api;
