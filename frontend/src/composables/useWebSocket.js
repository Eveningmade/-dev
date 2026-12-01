import { onUnmounted, ref } from 'vue';
import { runSocketUrl } from '@/api/request';

/**
 * 任务实时日志流：连接 / 自动重连 / 组件卸载时统一关闭。
 * 用法：const { connect, closeAll } = useRunStream(); connect(runId, (msg) => {...})
 */
export function useRunStream({ maxRetries = 5, baseDelay = 1200 } = {}) {
  const entries = new Map();
  const openCount = ref(0);

  function close(runId) {
    const entry = entries.get(runId);
    if (!entry) return;
    entry.closed = true;
    clearTimeout(entry.timer);
    try {
      entry.socket?.close();
    } catch {
      /* 已关闭 */
    }
    entries.delete(runId);
    openCount.value = Math.max(0, openCount.value - (entry.opened ? 1 : 0));
  }

  function connect(runId, onMessage) {
    close(runId);
    const entry = { socket: null, closed: false, opened: false, retries: 0, timer: null };
    entries.set(runId, entry);

    const open = () => {
      if (entry.closed) return;
      const socket = new WebSocket(runSocketUrl(runId));
      entry.socket = socket;

      socket.onopen = () => {
        entry.retries = 0;
        if (!entry.opened) {
          entry.opened = true;
          openCount.value += 1;
        }
      };

      socket.onmessage = (event) => {
        let payload;
        try {
          payload = JSON.parse(event.data);
        } catch {
          return;
        }
        onMessage(payload);
        if (payload && payload.done) close(runId);
      };

      socket.onclose = () => {
        if (entry.closed) return;
        if (entry.retries >= maxRetries) return;
        entry.retries += 1;
        entry.timer = setTimeout(open, baseDelay * entry.retries);
      };

      socket.onerror = () => {
        try {
          socket.close();
        } catch {
          /* noop */
        }
      };
    };

    open();
    return () => close(runId);
  }

  function closeAll() {
    Array.from(entries.keys()).forEach(close);
  }

  onUnmounted(closeAll);

  return { connect, close, closeAll, openCount };
}
