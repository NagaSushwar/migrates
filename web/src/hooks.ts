import { useCallback, useEffect, useRef, useState } from "react";
import { api, Job, m } from "./api";

/** Load JSON from a URL; reload() refetches. */
export function useData<T>(url: string | null) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const seq = useRef(0);
  const reload = useCallback(async () => {
    if (!url) return;
    const n = ++seq.current;
    setLoading(true);
    try {
      const d = await api.get<T>(url);
      if (n === seq.current) { setData(d); setError(null); }
    } catch (e) {
      if (n === seq.current) setError((e as Error).message);
    } finally {
      if (n === seq.current) setLoading(false);
    }
  }, [url]);
  useEffect(() => { setData(null); reload(); }, [reload]);
  return { data, error, loading, reload, setData };
}

/** Poll the migration's latest job while it runs; calls onFinish once when it stops running. */
export function useJob(mid: string, onFinish: (job: Job) => void) {
  const [job, setJob] = useState<Job | null>(null);
  const finish = useRef(onFinish);
  finish.current = onFinish;
  const wasRunning = useRef(false);
  const poll = useCallback(async () => {
    try {
      const j = await api.get<Job | Record<string, never>>(`${m(mid)}/jobs/latest`);
      const job = "id" in j ? (j as Job) : null;
      setJob(job);
      const running = job?.state === "running";
      if (wasRunning.current && !running && job) finish.current(job);
      wasRunning.current = running;
      return running;
    } catch {
      return wasRunning.current;
    }
  }, [mid]);
  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    const tick = async () => {
      const running = await poll();
      if (alive) timer = window.setTimeout(tick, running ? 600 : 4000);
    };
    tick();
    return () => { alive = false; window.clearTimeout(timer); };
  }, [poll]);
  const start = useCallback(async (kind: string, options: Record<string, unknown> = {}) => {
    const j = await api.post<Job>(`${m(mid)}/jobs`, { kind, options });
    wasRunning.current = true;
    setJob(j);
    window.setTimeout(poll, 300);
  }, [mid, poll]);
  const stop = useCallback(() => api.post(`${m(mid)}/jobs/stop`), [mid]);
  return { job, start, stop, running: job?.state === "running" };
}

/** A value remembered in this browser (e.g. the reviewer's name). Safe when storage is blocked. */
export function useRemembered(key: string, initial = ""): [string, (v: string) => void] {
  const [v, setV] = useState(() => { try { return localStorage.getItem(key) ?? initial; } catch { return initial; } });
  const set = (x: string) => { setV(x); try { localStorage.setItem(key, x); } catch { /* storage blocked */ } };
  return [v, set];
}
