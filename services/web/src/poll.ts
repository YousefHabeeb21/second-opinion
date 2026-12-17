// Run a task now and then every `seconds`, pausing while the tab is hidden (no point re-reading files nobody
// is looking at). Returns a stop function. One task at a time: a slow fetch never piles up behind itself.

export function poll(seconds: number, task: () => Promise<void>): () => void {
  let timer: number | undefined;
  let stopped = false;
  let running = false;

  const tick = async () => {
    if (stopped || running) return;
    running = true;
    try {
      await task();
    } finally {
      running = false;
      if (!stopped && !document.hidden) timer = window.setTimeout(tick, seconds * 1000);
    }
  };
  const onVisibility = () => {
    window.clearTimeout(timer);
    if (!document.hidden) void tick();
  };

  document.addEventListener("visibilitychange", onVisibility);
  void tick();
  return () => {
    stopped = true;
    window.clearTimeout(timer);
    document.removeEventListener("visibilitychange", onVisibility);
  };
}
