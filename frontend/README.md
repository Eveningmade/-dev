# Vue3 前端（重写版）

Vue 3 + Vite + Tailwind CSS + shadcn-vue 风格本地组件，作为 RPA 智能调度平台的新前端。旧 Admin（原生 JS）继续保留，本目录可独立开发、独立部署。

## 运行

```bash
cd script-platform/vue-web
npm install
npm run dev
```

打开 `http://127.0.0.1:5174`。Vite 已把 `/api` 与 `/ws` 代理到 `http://127.0.0.1:8000`，需先启动 FastAPI 后端。

## 已包含

- `Layout.vue`：深色侧栏（选中态 4px 蓝色高亮条）+ 全局 Top Bar（面包屑、环境状态、通知、用户头像菜单）。
- `views/Login.vue`：平台账号登录。
- `views/Dashboard.vue`：从 `/api/dashboard/all` 拉取统计卡片与平台状态。
- `views/Assistant.vue`：Chat 页面，结构化卡片（任务列表 / 运行 / 图表 / 明细 / 日报 / BI 跳转），WebSocket 在 `onMounted` 建立、`onUnmounted` 断开。
- `views/Insights.vue`：数据洞察，ChatGPT 式输入卡片（内嵌数据表选择与发送按钮）、空状态 SVG、图表区、数据浏览器、血缘拓扑、本地“我的看板”。

## 目录

```
src/
├── components/ui/   # shadcn-vue 风格 Button/Card/Input/Textarea/Badge/Select
├── layouts/         # Layout.vue
├── lib/             # api.js（fetch + WebSocket + 下载）、utils.js
├── router/          # hash 路由 + 登录守卫
└── views/           # Login / Dashboard / Assistant / Insights
```

`components/ui` 采用 shadcn-vue 的写法（CVA + tailwind-merge + 本地组件），避免引入额外 CLI 依赖；后续可直接替换为官方 shadcn-vue 生成组件。
