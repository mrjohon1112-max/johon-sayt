/** Bound independent work: leave headroom for durable reads/writes within six connections. */
export async function pooledSettled<T, R>(items: readonly T[], task: (item: T) => Promise<R>, concurrency = 3): Promise<PromiseSettledResult<R>[]> {
  const results: PromiseSettledResult<R>[] = [];
  let index = 0;
  const workers = Array.from({ length: Math.min(items.length, Math.max(1, Math.min(6, concurrency))) }, async () => {
    while (index < items.length) {
      const slot = index++;
      const item = items[slot];
      if (item === undefined) continue;
      try { results[slot] = { status: "fulfilled", value: await task(item) }; }
      catch (reason) { results[slot] = { status: "rejected", reason }; }
    }
  });
  await Promise.all(workers);
  return results;
}