<script setup>
import { computed } from 'vue';

const props = defineProps({ result: { type: Object, required: true }, small: { type: Boolean, default: false } });

const rows = computed(() => (props.result.rows || []).slice(0, 20));
const max = computed(() => Math.max(1, ...rows.value.map((row) => Number(row.value) || 0)));

const LEFT = 36;
const CHART_W = 688;
const BASE_Y = 204;
const CHART_H = 168;
const BAR_RADIUS = 4;

const step = computed(() => CHART_W / Math.max(rows.value.length, 1));

const bars = computed(() =>
  rows.value.map((row, i) => {
    const width = Math.max(step.value * 0.64, 4);
    const x = LEFT + i * step.value + step.value * 0.18;
    const height = Math.max(((Number(row.value) || 0) / max.value) * CHART_H, 2);
    const y = BASE_Y - height;
    const r = Math.min(BAR_RADIUS, width / 2, height);
    // 顶部圆角、底部贴基线
    const path = `M${x},${BASE_Y} V${y + r} Q${x},${y} ${x + r},${y} H${x + width - r} Q${x + width},${y} ${x + width},${y + r} V${BASE_Y} Z`;
    return { path, center: x + width / 2, dim: String(row.dim ?? '') };
  })
);

const gridLines = [0.25, 0.5, 0.75, 1].map((ratio) => BASE_Y - CHART_H * ratio);
</script>

<template>
  <div v-if="!rows.length" class="py-8 text-center text-sm text-slate-400">暂无可绘制的数据</div>
  <svg v-else viewBox="0 0 760 240" class="w-full" :class="small ? 'h-40' : 'h-64'" preserveAspectRatio="xMidYMid meet">
    <g>
      <line
        v-for="(y, i) in gridLines"
        :key="i"
        :x1="LEFT"
        :y1="y"
        :x2="LEFT + CHART_W"
        :y2="y"
        stroke="#e2e8f0"
        stroke-width="1"
        stroke-dasharray="4 6"
      />
    </g>
    <line :x1="LEFT" :y1="BASE_Y" :x2="LEFT + CHART_W" :y2="BASE_Y" stroke="#e2e8f0" stroke-width="1" />
    <g v-for="(bar, i) in bars" :key="i">
      <path :d="bar.path" fill="#2563eb" />
      <text :x="bar.center" y="226" text-anchor="middle" font-size="10" fill="#94a3b8">{{ bar.dim.slice(-6) }}</text>
    </g>
  </svg>
</template>
