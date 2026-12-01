import { computed, ref } from 'vue';

/**
 * 列表分页：分页状态 + 加载 + 错误统一处理。
 * fetcher({ page, page_size, ...filters }) => { items, total }
 */
export function usePagination(fetcher, { pageSize = 20 } = {}) {
  const page = ref(1);
  const size = ref(pageSize);
  const total = ref(0);
  const items = ref([]);
  const loading = ref(false);
  const error = ref('');

  const totalPages = computed(() => Math.max(1, Math.ceil(total.value / size.value)));

  async function load({ silent = false, params = {} } = {}) {
    if (!silent) loading.value = true;
    error.value = '';
    try {
      const data = await fetcher({ page: page.value, page_size: size.value, ...params });
      items.value = data?.items || [];
      total.value = data?.total || 0;
      return data;
    } catch (err) {
      error.value = err.message;
      return null;
    } finally {
      loading.value = false;
    }
  }

  /** 条件变化时回到第一页 */
  function search(params) {
    page.value = 1;
    return load({ params });
  }

  function go(next) {
    if (next < 1 || next > totalPages.value) return Promise.resolve(null);
    page.value = next;
    return load();
  }

  function reset(params = {}) {
    page.value = 1;
    total.value = 0;
    return load({ params });
  }

  return { page, size, total, items, loading, error, totalPages, load, search, go, reset };
}
