import * as fs from 'node:fs';
import * as path from 'node:path';
import type { JobStatus } from '../src/api/schemas';
import { useCompanionStore } from '../src/store/companionStore';
import { followJob, type FollowedJob } from '../src/utils/followJob';
import { saveTitle } from '../src/utils/names';

const status = (over: Partial<JobStatus>): JobStatus => ({
  job_id: 'abcdef0123456789',
  type: 'saves.backup',
  status: 'running',
  progress_pct: 0,
  stage: 'copying',
  message: '',
  ...over,
});

async function follow(answers: (JobStatus | Error)[], maxMisses = 3): Promise<FollowedJob[]> {
  const seen: FollowedJob[] = [];
  let at = 0;
  await followJob(
    'abcdef0123456789',
    async () => {
      const next = answers[Math.min(at, answers.length - 1)];
      at += 1;
      if (next instanceof Error) throw next;
      return next;
    },
    { title: 'Backing up', doneMessage: 'All done.', onChange: (j) => seen.push(j), wait: async () => {}, maxMisses },
  );
  return seen;
}

test('the saves of emulators have the same name as on the computer', () => {
  expect(saveTitle('EmuDeck Saves')).toBe('Emulator saves');
  expect(saveTitle('EmuDeck Saves (D:/Emulation)')).toBe('Emulator saves (D:/Emulation)');
  expect(saveTitle('Stardew Valley')).toBe('Stardew Valley');
});

describe('a task started from the phone is followed to its end', () => {
  test('progress is shown, then the result', async () => {
    const seen = await follow([
      status({ progress_pct: 40.4, message: 'Copying Hades' }),
      status({ status: 'completed', progress_pct: 100, result: { ok: true } }),
    ]);
    expect(seen.map((j) => [j.state, j.pct, j.message])).toEqual([
      ['running', 0, 'Starting...'],
      ['running', 40, 'Copying Hades'],
      ['done', 100, 'All done.'],
    ]);
  });

  test.each([
    ['failed', status({ status: 'failed', error: 'Close Hades first.' }), 'Close Hades first.'],
    ['reported as not done', status({ status: 'completed', result: { ok: false, error: 'The card is full.' } }), 'The card is full.'],
    ['stopped', status({ status: 'cancelled' }), 'It was stopped before it was done.'],
  ])('a task that %s is never shown as done', async (_name, answer, message) => {
    const last = (await follow([answer])).pop();
    expect([last?.state, last?.message]).toEqual(['failed', message]);
  });

  test('files that were left out are told, and not as a failure', async () => {
    const skipped = { ok: false, skipped_files: [{ path: 'a.sav' }], error: '1 file could not be saved.' };
    const warned = { ok: true, warnings: ['Hades was not restored.'] };
    const some = { ok: false, games_saved: 4, error: 'Hades could not be read.', warnings: [] };
    for (const [result, message] of [
      [skipped, skipped.error],
      [warned, warned.warnings[0]],
      [some, some.error],
    ] as const) {
      const last = (await follow([status({ status: 'completed', result })])).pop();
      expect([last?.state, last?.message]).toEqual(['partly', message]);
    }
  });

  test('a short loss of connection is waited out, a long one is told', async () => {
    const lost = new Error('no answer');
    const back = await follow([lost, lost, status({ status: 'completed' })]);
    expect(back.pop()?.state).toBe('done');
    const gone = (await follow([lost])).pop();
    expect(gone?.state).toBe('unknown');
    expect(gone?.message).toContain('may still be running');
    const forgotten = (await follow([Object.assign(new Error('x'), { code: 'JOB_NOT_FOUND' })], 99)).pop();
    expect([forgotten?.state, forgotten?.askAgain, gone?.askAgain]).toEqual(['unknown', undefined, true]);
    expect(forgotten?.message).toContain('was restarted');
  });

  test('the store shows the task until it is closed', async () => {
    await useCompanionStore.getState().enterDemoMode();
    const ended = await useCompanionStore.getState().followStartedJob('demo_1', 'Backing up your saves', 'Done.');
    expect(ended.state).toBe('done');
    expect(useCompanionStore.getState().jobs.map((j) => [j.title, j.state])).toEqual([['Backing up your saves', 'done']]);
    useCompanionStore.getState().dismissJob('demo_1');
    expect(useCompanionStore.getState().jobs).toEqual([]);
  });

  test('a task goes on being followed after the app was closed', async () => {
    const saved = new Map<string, string>();
    const answers: Record<string, JobStatus | Error> = {};
    const asked: string[] = [];
    // Loads the app's own code afresh, as opening the app does. Only the phone's storage stays.
    const openApp = async (): Promise<typeof useCompanionStore> => {
      jest.resetModules();
      jest.doMock('react-native-mmkv', () => ({
        MMKV: class {
          getString = (k: string) => saved.get(k);
          set = (k: string, v: string) => void saved.set(k, v);
          delete = (k: string) => void saved.delete(k);
        },
      }));
      const { EndpointResolver } = await import('../src/api/endpointResolver');
      const { CompanionApiClient } = await import('../src/api/client');
      jest.spyOn(EndpointResolver.prototype, 'resolve').mockResolvedValue({
        state: 'DIRECT_LAN', activeEndpoint: {}, latencyMs: 1,
      } as never);
      for (const name of Object.getOwnPropertyNames(CompanionApiClient.prototype).filter((n) => n.startsWith('fetch'))) {
        jest.spyOn(CompanionApiClient.prototype, name as 'fetchOverview').mockResolvedValue({} as never);
      }
      jest.spyOn(CompanionApiClient.prototype, 'fetchJobStatus').mockImplementation(async (id) => {
        asked.push(id);
        const answer = answers[id];
        if (answer instanceof Error) throw answer;
        return answer ?? new Promise<never>(() => {});
      });
      return (await import('../src/store/companionStore')).useCompanionStore;
    };
    const settle = () => new Promise((done) => setTimeout(done, 30));
    const profile = (deviceId: string) =>
      ({ deviceId, deviceName: 'Ally', role: 'handheld', endpoints: [], lastSyncedAtMs: null }) as never;
    saved.set('ally_profiles_v1', JSON.stringify([profile('one'), profile('two')]));

    let app = await openApp();
    await app.getState().probeAndRefreshAll();
    void app.getState().followStartedJob('job-a', 'Moving Hades', 'Hades was moved.');
    void app.getState().followStartedJob('job-b', 'Backing up your saves', 'Done.');
    app.setState({ activeDeviceId: 'two' });
    void app.getState().followStartedJob('job-c', 'On another handheld', 'Done.');
    await settle();

    answers['job-a'] = status({ job_id: 'job-a', status: 'completed', result: { ok: true } });
    answers['job-b'] = Object.assign(new Error('x'), { code: 'JOB_NOT_FOUND' });
    asked.length = 0;
    app = await openApp();
    expect(app.getState().jobs).toEqual([]);
    await app.getState().probeAndRefreshAll();
    await settle();
    expect(app.getState().jobs.map((j) => [j.title, j.state]).sort()).toEqual([
      ['Backing up your saves', 'unknown'],
      ['Moving Hades', 'done'],
    ]);
    // Each was asked about once, although every ending refreshes the screens again.
    expect(asked.sort()).toEqual(['job-a', 'job-b']);

    app = await openApp();
    await app.getState().probeAndRefreshAll();
    await settle();
    expect(app.getState().jobs).toEqual([]);
    jest.dontMock('react-native-mmkv');
    jest.restoreAllMocks();
  });

  test('every screen that starts a task follows it', () => {
    for (const [file, starts] of [['saves', 2], ['mods', 1], ['storage', 2]] as const) {
      const source = fs.readFileSync(path.join(__dirname, `../src/app/(tabs)/${file}.tsx`), 'utf-8');
      expect(source.match(/await getClient\(\)\.execute(SaveBackup|SaveRestore|ModInstall|SteamMove|SdNtfsMigration)\(/g)).toHaveLength(starts);
      expect(source.match(/void followStartedJob\(\s*job\.job_id/g)).toHaveLength(starts);
      expect(source).toContain('<JobCards />');
    }
  });
});

test('the screens and sample data use everyday words', () => {
  const src = path.join(__dirname, '../src');
  const files = [
    ...['app', 'components'].flatMap((dir) =>
      fs.readdirSync(path.join(src, dir), { recursive: true }).map((f) => path.join(src, dir, String(f))),
    ).filter((f) => f.endsWith('.tsx')),
    path.join(src, 'api/demoFixtures.ts'),
  ];
  expect(files.length).toBeGreaterThan(14);
  const jargon =
    /SHA-256|parity|\bstag(e on|ing) |snapshot of|zip-slip|symlink|libraryfolders|appmanifest_|Ed25519 |\bSPKI |RTCWAKE|PBUTTONACTION|Hiberboot|elevation|\(PID |preset_backup|orphaned |Modern Standby|job\.job_id\}/;
  const bad: string[] = [];
  for (const file of files) {
    fs.readFileSync(file, 'utf-8').split('\n').forEach((line, i) => {
      const isCode = /^\s*(\/\/|\*|\/\*|import )/.test(line);
      if (!isCode && jargon.test(line)) bad.push(`${path.basename(file)}:${i + 1}: ${line.trim()}`);
    });
  }
  expect(bad).toEqual([]);
});
