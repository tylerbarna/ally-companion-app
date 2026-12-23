import type { JobStatus } from '../api/schemas';

/** A long task on the handheld, as the person sees it. */
export interface FollowedJob {
  jobId: string;
  title: string;
  /** partly: it ended, but the message holds something the person has to know. */
  state: 'running' | 'done' | 'partly' | 'failed' | 'unknown';
  pct: number;
  message: string;
  /** The handheld could not be reached, so it can still tell how this went later. */
  askAgain?: boolean;
}

const FORGOTTEN_MESSAGE =
  'Ally Companion was restarted, so it no longer knows how this went. Check on the handheld.';
const LOST_MESSAGE =
  'The handheld stopped answering, so it is not known how this went. It may still be running. Check on the handheld.';

export interface FollowOptions {
  title: string;
  doneMessage: string;
  onChange: (job: FollowedJob) => void;
  wait?: (ms: number) => Promise<void>;
  /** About three minutes, because the handheld can be slow to answer while it copies. */
  maxMisses?: number;
}

/** Asks about a task until it ends. Ends itself, and says so, when nothing can be learned any more. */
export async function followJob(
  jobId: string,
  fetchStatus: (jobId: string) => Promise<JobStatus>,
  options: FollowOptions,
): Promise<FollowedJob> {
  const wait = options.wait ?? ((ms: number) => new Promise<void>((done) => setTimeout(done, ms)));
  const maxMisses = options.maxMisses ?? 60;
  let current: FollowedJob = {
    jobId,
    title: options.title,
    state: 'running',
    pct: 0,
    message: 'Starting...',
  };
  const say = (next: Partial<FollowedJob>): FollowedJob => {
    current = { ...current, ...next };
    options.onChange(current);
    return current;
  };
  say({});

  let misses = 0;
  while (misses < maxMisses) {
    let status: JobStatus;
    try {
      status = await fetchStatus(jobId);
    } catch (err) {
      if ((err as { code?: string }).code === 'JOB_NOT_FOUND') {
        return say({ state: 'unknown', message: FORGOTTEN_MESSAGE });
      }
      misses += 1;
      await wait(3000);
      continue;
    }
    misses = 0;
    // Some tasks end normally but report that they could not do their work.
    const result = status.result ?? {};
    const count = (value: unknown): number => (Array.isArray(value) ? value.length : 0);
    const keptSome = count(result.skipped_files) > 0 || Number(result.games_saved) > 0;
    const refused = status.status === 'completed' && result.ok === false && !keptSome;
    if (status.status === 'failed' || refused) {
      const reason = status.error || result.error || status.message;
      return say({ state: 'failed', message: String(reason || 'It did not work. Try again.') });
    }
    if (status.status === 'cancelled') {
      return say({ state: 'failed', message: 'It was stopped before it was done.' });
    }
    if (status.status === 'completed' && (result.ok === false || count(result.warnings) > 0)) {
      const notes = (result.ok === false && result.error) || ((result.warnings as unknown[]) ?? []).join(' ');
      return say({ state: 'partly', pct: 100, message: String(notes || status.message) });
    }
    if (status.status === 'completed') {
      return say({ state: 'done', pct: 100, message: options.doneMessage });
    }
    say({ pct: Math.round(status.progress_pct), message: status.message || 'Working...' });
    await wait(1500);
  }
  return say({ state: 'unknown', message: LOST_MESSAGE, askAgain: true });
}
