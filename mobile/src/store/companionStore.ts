import { create } from 'zustand';
import { CompanionApiClient, CompanionApiError } from '../api/client';
import {
  EndpointResolver,
  type ConnectionState,
  type PairedEndpointConfig,
} from '../api/endpointResolver';
import type {
  BrowsableRoot,
  DeviceRole,
  DoctorReport,
  GameEntry,
  ModDetailResponse,
  ModsGamesResponse,
  OverviewResponse,
  PairedClient,
  PresetsStatusResponse,
  SaveSnapshot,
  StreamingStatusResponse,
} from '../api/schemas';
import type { TransferProgressSnapshot } from '../api/transfers';
import { followJob, type FollowedJob } from '../utils/followJob';
import {
  deleteDeviceCredentials,
  loadDeviceCredentials,
  type StoredDeviceCredentials,
} from '../security/keychain';

export interface PairedDeviceProfile {
  deviceId: string;
  deviceName: string;
  role: DeviceRole;
  endpoints: PairedEndpointConfig[];
  lastSyncedAtMs: number | null;
}

export interface CachedDeviceSnapshots {
  overview?: OverviewResponse;
  games?: GameEntry[];
  saveSnapshots?: SaveSnapshot[];
  modsGames?: ModsGamesResponse;
  modDetailsByGameId: Record<string, ModDetailResponse>;
  presets?: PresetsStatusResponse;
  streaming?: StreamingStatusResponse;
  doctor?: DoctorReport;
  fileRoots?: BrowsableRoot[];
  pairedClients?: PairedClient[];
  lastSyncedAtMs: number | null;
}

interface KeyValueCacheDriver {
  getString(key: string): string | undefined;
  set(key: string, value: string): void;
  delete(key: string): void;
}

function createCacheDriver(): KeyValueCacheDriver {
  try {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const mmkvPkg = require('react-native-mmkv') as {
      MMKV?: new (cfg: { id: string }) => KeyValueCacheDriver;
    };
    if (typeof mmkvPkg.MMKV === 'function') {
      return new mmkvPkg.MMKV({ id: 'ally-companion-offline-cache' });
    }
  } catch {
    // Fall back to in-memory map in Node/Jest or before native prebuild
  }
  const map = new Map<string, string>();
  return {
    getString: (k) => map.get(k),
    set: (k, v) => {
      map.set(k, v);
    },
    delete: (k) => {
      map.delete(k);
    },
  };
}

const cacheDriver = createCacheDriver();
const PROFILES_STORAGE_KEY = 'ally_profiles_v1';
const SNAPSHOT_KEY_PREFIX = 'ally_snapshot_v1_';

const JOBS_STORAGE_KEY = 'ally_running_jobs_v1';

/** A task that had not ended when it was last looked at. */
interface RememberedJob {
  deviceId: string;
  jobId: string;
  title: string;
  doneMessage: string;
}

function readRememberedJobs(): RememberedJob[] {
  try {
    const parsed: unknown = JSON.parse(cacheDriver.getString(JOBS_STORAGE_KEY) ?? '[]');
    return Array.isArray(parsed) ? (parsed as RememberedJob[]) : [];
  } catch {
    return [];
  }
}

function rememberJobs(change: (jobs: RememberedJob[]) => RememberedJob[]): void {
  try {
    cacheDriver.set(JOBS_STORAGE_KEY, JSON.stringify(change(readRememberedJobs())));
  } catch {
    // Only the result after a restart of the app is lost
  }
}

function persistProfiles(profiles: PairedDeviceProfile[]): void {
  try {
    cacheDriver.set(PROFILES_STORAGE_KEY, JSON.stringify(profiles));
  } catch {
    // Ignore storage write failures
  }
}

function readPersistedProfiles(): PairedDeviceProfile[] {
  try {
    const raw = cacheDriver.getString(PROFILES_STORAGE_KEY);
    if (!raw) {
      return [];
    }
    const parsed: unknown = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as PairedDeviceProfile[]) : [];
  } catch {
    return [];
  }
}

function persistDeviceSnapshots(deviceId: string, snapshots: CachedDeviceSnapshots): void {
  try {
    cacheDriver.set(`${SNAPSHOT_KEY_PREFIX}${deviceId}`, JSON.stringify(snapshots));
  } catch {
    // Ignore cache write errors
  }
}

function readPersistedSnapshots(deviceId: string): CachedDeviceSnapshots {
  try {
    const raw = cacheDriver.getString(`${SNAPSHOT_KEY_PREFIX}${deviceId}`);
    if (!raw) {
      return { modDetailsByGameId: {}, lastSyncedAtMs: null };
    }
    const parsed = JSON.parse(raw) as Partial<CachedDeviceSnapshots>;
    return {
      ...parsed,
      modDetailsByGameId: parsed.modDetailsByGameId ?? {},
      lastSyncedAtMs: parsed.lastSyncedAtMs ?? null,
    };
  } catch {
    return { modDetailsByGameId: {}, lastSyncedAtMs: null };
  }
}

const sharedResolver = new EndpointResolver();

export interface CompanionStoreState {
  isDemoMode: boolean;
  profiles: PairedDeviceProfile[];
  activeDeviceId: string | null;
  connectionState: ConnectionState;
  latencyMs: number | null;
  pinMismatchWarning: string | null;
  requireBiometricsForMutations: boolean;
  activeCredentials: StoredDeviceCredentials | null;
  snapshotsByDevice: Record<string, CachedDeviceSnapshots>;
  transfers: Record<string, TransferProgressSnapshot>;
  /** Tasks started from this phone, newest first. */
  jobs: FollowedJob[];
  isRefreshing: boolean;
  lastError: string | null;

  enterDemoMode: () => Promise<void>;
  exitDemoMode: () => void;
  registerPairedDevice: (
    profile: PairedDeviceProfile,
    credentials: StoredDeviceCredentials,
  ) => Promise<void>;
  selectDevice: (deviceId: string) => Promise<void>;
  renameDeviceProfile: (deviceId: string, nextName: string) => void;
  removeDeviceProfile: (deviceId: string) => Promise<void>;
  setRequireBiometrics: (enabled: boolean) => void;
  probeAndRefreshAll: () => Promise<void>;
  markHandheldAsleepAfterPowerAction: () => void;
  upsertTransferSnapshot: (snapshot: TransferProgressSnapshot) => void;
  /** Shows a started task until it ends. Resolves with how it ended. */
  followStartedJob: (jobId: string, title: string, doneMessage: string) => Promise<FollowedJob>;
  dismissJob: (jobId: string) => void;
  clearError: () => void;
  getClient: () => CompanionApiClient;
  getActiveSnapshots: () => CachedDeviceSnapshots;
}

const DEMO_DEVICE_ID = 'demo-handheld-rc72la';

export const useCompanionStore = create<CompanionStoreState>((set, get) => ({
  isDemoMode: false,
  profiles: readPersistedProfiles(),
  activeDeviceId: readPersistedProfiles()[0]?.deviceId ?? null,
  connectionState: 'HANDHELD_ASLEEP',
  latencyMs: null,
  pinMismatchWarning: null,
  requireBiometricsForMutations: true,
  activeCredentials: null,
  snapshotsByDevice: {},
  transfers: {},
  jobs: [],
  isRefreshing: false,
  lastError: null,

  getClient: () => {
    const state = get();
    const activeProfile = state.profiles.find((p) => p.deviceId === state.activeDeviceId);
    return new CompanionApiClient({
      isDemoMode: state.isDemoMode,
      resolver: sharedResolver,
      candidates: activeProfile?.endpoints ?? [],
      credentials: state.activeCredentials,
    });
  },

  getActiveSnapshots: () => {
    const state = get();
    const key = state.isDemoMode ? DEMO_DEVICE_ID : (state.activeDeviceId ?? '');
    if (!key) {
      return { modDetailsByGameId: {}, lastSyncedAtMs: null };
    }
    return (
      state.snapshotsByDevice[key] ??
      readPersistedSnapshots(key)
    );
  },

  enterDemoMode: async () => {
    set({
      isDemoMode: true,
      connectionState: 'PREVIEW_DEMO',
      latencyMs: 2,
      pinMismatchWarning: null,
      lastError: null,
    });
    await get().probeAndRefreshAll();
  },

  exitDemoMode: () => {
    const profiles = get().profiles;
    set((prev) => ({
      isDemoMode: false,
      activeDeviceId: profiles[0]?.deviceId ?? null,
      connectionState: 'HANDHELD_ASLEEP',
      latencyMs: null,
      jobs: prev.jobs.filter((j) => !j.jobId.startsWith('demo_')),
    }));
  },

  registerPairedDevice: async (profile, credentials) => {
    const existing = get().profiles.filter((p) => p.deviceId !== profile.deviceId);
    const updatedProfiles = [profile, ...existing];
    persistProfiles(updatedProfiles);
    set({
      isDemoMode: false,
      profiles: updatedProfiles,
      activeDeviceId: profile.deviceId,
      activeCredentials: credentials,
      lastError: null,
    });
    await get().probeAndRefreshAll();
  },

  selectDevice: async (deviceId) => {
    const creds = await loadDeviceCredentials(deviceId);
    const cached = readPersistedSnapshots(deviceId);
    sharedResolver.clearActiveEndpoint();
    set((prev) => ({
      isDemoMode: false,
      activeDeviceId: deviceId,
      activeCredentials: creds,
      snapshotsByDevice: {
        ...prev.snapshotsByDevice,
        [deviceId]: cached,
      },
      lastError: null,
    }));
    await get().probeAndRefreshAll();
  },

  renameDeviceProfile: (deviceId, nextName) => {
    const trimmed = nextName.trim();
    if (!trimmed) {
      return;
    }
    const updated = get().profiles.map((p) =>
      p.deviceId === deviceId ? { ...p, deviceName: trimmed } : p,
    );
    persistProfiles(updated);
    set({ profiles: updated });
  },

  removeDeviceProfile: async (deviceId) => {
    await deleteDeviceCredentials(deviceId);
    cacheDriver.delete(`${SNAPSHOT_KEY_PREFIX}${deviceId}`);
    rememberJobs((jobs) => jobs.filter((j) => j.deviceId !== deviceId));
    const remaining = get().profiles.filter((p) => p.deviceId !== deviceId);
    persistProfiles(remaining);
    const nextActiveId = remaining[0]?.deviceId ?? null;
    const nextCreds = nextActiveId ? await loadDeviceCredentials(nextActiveId) : null;
    sharedResolver.clearActiveEndpoint();
    set((prev) => {
      const nextSnaps = { ...prev.snapshotsByDevice };
      delete nextSnaps[deviceId];
      return {
        profiles: remaining,
        activeDeviceId: nextActiveId,
        activeCredentials: nextCreds,
        connectionState: 'HANDHELD_ASLEEP',
        snapshotsByDevice: nextSnaps,
      };
    });
  },

  setRequireBiometrics: (enabled) => {
    set({ requireBiometricsForMutations: enabled });
  },

  markHandheldAsleepAfterPowerAction: () => {
    sharedResolver.clearActiveEndpoint();
    if (get().isDemoMode) {
      return;
    }
    set({
      connectionState: 'HANDHELD_ASLEEP',
      latencyMs: null,
    });
  },

  upsertTransferSnapshot: (snapshot) => {
    set((prev) => ({
      transfers: {
        ...prev.transfers,
        [snapshot.transferId]: snapshot,
      },
    }));
  },

  followStartedJob: async (jobId, title, doneMessage) => {
    // The client keeps the device it was made for, also when another one is chosen meanwhile.
    const client = get().getClient();
    const { isDemoMode: wasDemo, activeDeviceId } = get();
    if (!wasDemo && activeDeviceId) {
      const job = { deviceId: activeDeviceId, jobId, title, doneMessage };
      rememberJobs((jobs) => [job, ...jobs.filter((j) => j.jobId !== jobId)]);
    }
    set((prev) => ({
      jobs: [
        { jobId, title, state: 'running', pct: 0, message: 'Starting...' },
        ...prev.jobs.filter((j) => j.jobId !== jobId),
      ],
    }));
    const ended = await followJob(jobId, (id) => client.fetchJobStatus(id), {
      title,
      doneMessage,
      onChange: (job) => {
        set((prev) => ({ jobs: prev.jobs.map((j) => (j.jobId === jobId ? job : j)) }));
      },
    });
    if (!ended.askAgain) {
      rememberJobs((jobs) => jobs.filter((j) => j.jobId !== jobId));
    }
    if (get().isDemoMode === wasDemo) {
      await get().probeAndRefreshAll();
    }
    return ended;
  },

  dismissJob: (jobId) => {
    rememberJobs((jobs) => jobs.filter((j) => j.jobId !== jobId));
    set((prev) => ({ jobs: prev.jobs.filter((j) => j.jobId !== jobId) }));
  },

  clearError: () => {
    set({ lastError: null });
  },

  probeAndRefreshAll: async () => {
    const state = get();
    set({ isRefreshing: true, lastError: null });

    try {
      if (state.isDemoMode) {
        const client = state.getClient();
        const [
          overview,
          games,
          saveSnapshots,
          modsGames,
          presets,
          streaming,
          doctor,
          fileRoots,
          pairedClients,
        ] = await Promise.all([
          client.fetchOverview(),
          client.fetchGames(),
          client.fetchSaveSnapshots(),
          client.fetchModsGames(),
          client.fetchPresets(),
          client.fetchStreamingStatus(),
          client.fetchDoctorReport(),
          client.fetchFileRoots(),
          client.fetchPairedDevices(),
        ]);
        const modDetail = modsGames.active[0]
          ? await client.fetchModDetail(modsGames.active[0].game_id)
          : undefined;

        const nowMs = Date.now();
        const snap: CachedDeviceSnapshots = {
          overview,
          games,
          saveSnapshots,
          modsGames,
          modDetailsByGameId: modDetail ? { [modDetail.game.game_id]: modDetail } : {},
          presets,
          streaming,
          doctor,
          fileRoots,
          pairedClients,
          lastSyncedAtMs: nowMs,
        };
        set((prev) => ({
          isRefreshing: false,
          connectionState: 'PREVIEW_DEMO',
          snapshotsByDevice: {
            ...prev.snapshotsByDevice,
            [DEMO_DEVICE_ID]: snap,
          },
        }));
        return;
      }

      const activeId = state.activeDeviceId;
      const profile = state.profiles.find((p) => p.deviceId === activeId);
      if (!activeId || !profile) {
        set({ isRefreshing: false, connectionState: 'HANDHELD_ASLEEP' });
        return;
      }

      let creds = state.activeCredentials;
      if (!creds || creds.deviceId !== activeId) {
        creds = await loadDeviceCredentials(activeId);
        set({ activeCredentials: creds });
      }

      const previousCached =
        state.snapshotsByDevice[activeId] ?? readPersistedSnapshots(activeId);

      const resolution = await sharedResolver.resolve(profile.endpoints);
      if (!resolution.activeEndpoint) {
        set((prev) => ({
          isRefreshing: false,
          connectionState: resolution.state,
          latencyMs: null,
          pinMismatchWarning: resolution.pinMismatchWarning ?? null,
          snapshotsByDevice: {
            ...prev.snapshotsByDevice,
            [activeId]: previousCached,
          },
        }));
        return;
      }

      set({
        connectionState: resolution.state,
        latencyMs: resolution.latencyMs,
        pinMismatchWarning: resolution.pinMismatchWarning ?? null,
      });

      const client = get().getClient();
      const [
        overview,
        games,
        saveSnapshots,
        modsGames,
        presets,
        streaming,
        doctor,
        fileRoots,
        pairedClients,
      ] = await Promise.all([
        client.fetchOverview(),
        client.fetchGames(),
        client.fetchSaveSnapshots(),
        client.fetchModsGames(),
        client.fetchPresets(),
        client.fetchStreamingStatus(),
        client.fetchDoctorReport(),
        client.fetchFileRoots(),
        client.fetchPairedDevices(),
      ]);

      const syncedAtMs = Date.now();
      const updatedSnapshots: CachedDeviceSnapshots = {
        ...previousCached,
        overview,
        games,
        saveSnapshots,
        modsGames,
        presets,
        streaming,
        doctor,
        fileRoots,
        pairedClients,
        lastSyncedAtMs: syncedAtMs,
      };
      persistDeviceSnapshots(activeId, updatedSnapshots);

      const updatedProfiles = get().profiles.map((p) =>
        p.deviceId === activeId ? { ...p, lastSyncedAtMs: syncedAtMs } : p,
      );
      persistProfiles(updatedProfiles);

      set((prev) => ({
        isRefreshing: false,
        profiles: updatedProfiles,
        snapshotsByDevice: {
          ...prev.snapshotsByDevice,
          [activeId]: updatedSnapshots,
        },
      }));

      // Tasks this phone started before it was closed or lost the handheld: ask how they went.
      if (get().activeDeviceId === activeId && !get().isDemoMode) {
        for (const { deviceId, jobId, title, doneMessage } of readRememberedJobs()) {
          const followed = get().jobs.some((j) => j.jobId === jobId && j.state === 'running');
          if (deviceId === activeId && !followed) void get().followStartedJob(jobId, title, doneMessage);
        }
      }
    } catch (err) {
      if (
        err instanceof CompanionApiError &&
        (err.status === 503 || err.code === 'HANDHELD_UNREACHABLE')
      ) {
        const activeId = get().activeDeviceId;
        const fallbackCached = activeId
          ? (get().snapshotsByDevice[activeId] ?? readPersistedSnapshots(activeId))
          : undefined;
        sharedResolver.clearActiveEndpoint();
        set((prev) => ({
          isRefreshing: false,
          connectionState: 'HANDHELD_ASLEEP',
          latencyMs: null,
          lastError: null,
          snapshotsByDevice:
            activeId && fallbackCached
              ? { ...prev.snapshotsByDevice, [activeId]: fallbackCached }
              : prev.snapshotsByDevice,
        }));
        return;
      }
      const msg = err instanceof Error ? err.message : String(err);
      set({
        isRefreshing: false,
        lastError: msg,
      });
    }
  },
}));
