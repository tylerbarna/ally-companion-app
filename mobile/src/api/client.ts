import {
  AllyTls,
  TlsPinMismatchError,
  normalizeSpkiBase64Url,
  type AllyTlsTransport,
  type PinnedHttpResponse,
} from 'ally-tls';
import { z } from 'zod';
import {
  generateEd25519Keypair,
  generateNonceHex,
  signCanonicalRequest,
  type Ed25519DeviceKeypair,
  type ParsedPairingQrPayload,
} from '../security/ed25519Auth';
import {
  deleteConfirmKey,
  storeConfirmKey,
  type ConfirmKeyInfo,
} from '../security/confirmKey';
import {
  loadDeviceCredentials,
  saveDeviceCredentials,
  type StoredDeviceCredentials,
} from '../security/keychain';
import {
  REPAIR_FOR_APPROVALS_MESSAGE,
  sendWithConfirmation,
  type ConfirmationSigning,
} from './confirmedRequest';
import {
  classifyEndpointUrl,
  type EndpointResolver,
  type PairedEndpointConfig,
} from './endpointResolver';
import {
  createDemoBatteryDiagnostics,
  createDemoBrowsableRoots,
  createDemoCapabilities,
  createDemoCapabilitySetupResult,
  createDemoCatalogItems,
  createDemoCompletedJob,
  createDemoDoctorReport,
  createDemoFiles,
  createDemoFomodPreview,
  createDemoGames,
  createDemoMediaList,
  createDemoModDetail,
  createDemoModsGames,
  createDemoOrphanedCachePreview,
  createDemoOverview,
  createDemoPairedClients,
  createDemoPowerPreview,
  createDemoPresetPreview,
  createDemoPresets,
  createDemoRescueCloseResult,
  createDemoRescueProcesses,
  createDemoSaveBackupPreview,
  createDemoSaveRestorePreview,
  createDemoSaveSnapshots,
  createDemoSdNtfsMigratePreview,
  createDemoSteamMovePreview,
  createDemoStreamingStatus,
  createDemoTravelReadiness,
} from './demoFixtures';
import {
  ApiErrorEnvelopeSchema,
  BatteryDiagnosticsResponseSchema,
  BrowsableRootSchema,
  CapabilitiesResponseSchema,
  CapabilitySetupResponseSchema,
  DevicesListResponseSchema,
  DoctorReportSchema,
  FileListResponseSchema,
  GamesListResponseSchema,
  JobAcceptedResponseSchema,
  JobStatusSchema,
  MediaListResponseSchema,
  ModCatalogResponseSchema,
  ModDetailResponseSchema,
  ModInstallPreviewSchema,
  ModsGamesResponseSchema,
  OrphanedCacheCleanupResponseSchema,
  OverviewResponseSchema,
  PairCompleteResponseSchema,
  PowerActionResponseSchema,
  PresetApplyPreviewSchema,
  PresetsStatusResponseSchema,
  RescueCloseResponseSchema,
  RescueProcessesResponseSchema,
  SaveBackupPreviewSchema,
  SaveRestorePreviewSchema,
  SaveSnapshotSchema,
  SdNtfsMigratePreviewSchema,
  SteamMovePreviewSchema,
  StreamingStatusResponseSchema,
  TravelReadinessResponseSchema,
  type AllowlistedStreamingAppId,
  type BatteryDiagnosticsResponse,
  type BrowsableRoot,
  type CapabilitiesResponse,
  type CapabilitySetupResponse,
  type CanonicalErrorCode,
  type DoctorReport,
  type FileEntry,
  type GameEntry,
  type JobAcceptedResponse,
  type JobStatus,
  type MediaListResponse,
  type ModCatalogResponse,
  type ModDetailResponse,
  type ModInstallPreview,
  type ModsGamesResponse,
  type OrphanedCacheCleanupResponse,
  type OverviewResponse,
  type PairCompleteResponse,
  type PairedClient,
  type PowerAction,
  type PowerActionResponse,
  type PresetApplyPreview,
  type PresetsStatusResponse,
  type RescueCloseResponse,
  type RescueProcessesResponse,
  type SaveBackupPreview,
  type SaveRestorePreview,
  type SaveSnapshot,
  type SdNtfsMigratePreview,
  type SteamMovePreview,
  type StreamingStatusResponse,
  type TravelReadinessResponse,
} from './schemas';

/** Listing the saves of 105 games took 38 seconds on a real handheld; without this, a request ends after 15. */
const PREVIEW_TIMEOUT_MS = 300_000;
const MOD_PREVIEW_TIMEOUT_MS = 300_000;
// The saves may be backed up first.
const MOD_CHANGE_TIMEOUT_MS = 300_000;
const MOD_SEARCH_TIMEOUT_MS = 45_000;

export class CompanionApiError extends Error {
  public readonly status: number;
  public readonly code?: CanonicalErrorCode;
  public readonly recoverable: boolean;
  public readonly details?: Record<string, unknown>;

  constructor(params: {
    message: string;
    status: number;
    code?: CanonicalErrorCode;
    recoverable?: boolean;
    details?: Record<string, unknown>;
  }) {
    super(params.message);
    this.name = 'CompanionApiError';
    this.status = params.status;
    this.code = params.code;
    this.recoverable = params.recoverable ?? true;
    this.details = params.details;
  }
}

export interface CompanionClientContext {
  isDemoMode: boolean;
  resolver: EndpointResolver;
  candidates: PairedEndpointConfig[];
  credentials: StoredDeviceCredentials | null;
  tls?: AllyTlsTransport;
}

/** The agent answered, but not as the device the user chose to pair with. */
export class PairingIdentityError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'PairingIdentityError';
  }
}

/** Pairing would overwrite a device this phone already trusts; the user has to agree first. */
export class PairingReplacesExistingError extends Error {
  public readonly fingerprintChanged: boolean;

  constructor(fingerprintChanged: boolean) {
    super(
      fingerprintChanged
        ? 'A device with this ID is already paired, but its security fingerprint is different. Only replace it if you reinstalled or reset Ally Companion on that device.'
        : 'This device is already paired. Replace the existing pairing?',
    );
    this.name = 'PairingReplacesExistingError';
    this.fingerprintChanged = fingerprintChanged;
  }
}

export async function completeQrPairingHandshake(params: {
  qr: ParsedPairingQrPayload;
  clientName: string;
  platform: 'ios' | 'android';
  tls?: AllyTlsTransport;
  /** Set only after the user agreed to replace a pairing this phone already has. */
  allowReplace?: boolean;
  /** Existing pairings, so a typed code (which carries no device id) can be matched by pin. */
  knownPairings?: ReadonlyArray<{ deviceId: string; spkiSha256: string }>;
}): Promise<{
  response: PairCompleteResponse;
  credentials: StoredDeviceCredentials;
  endpoints: PairedEndpointConfig[];
}> {
  const tls = params.tls ?? AllyTls;
  const qrPin = normalizeSpkiBase64Url(params.qr.spkiSha256);

  if (!params.allowReplace) {
    // Checked before the one-time token is spent, so declining costs nothing.
    const existing = params.qr.deviceIdIsPlaceholder
      ? null
      : await loadDeviceCredentials(params.qr.deviceId);
    if (existing) {
      throw new PairingReplacesExistingError(
        normalizeSpkiBase64Url(existing.pinnedSpkiSha256) !== qrPin,
      );
    }
    if (params.knownPairings?.some((p) => normalizeSpkiBase64Url(p.spkiSha256) === qrPin)) {
      throw new PairingReplacesExistingError(false);
    }
  }

  const keypair = generateEd25519Keypair();
  const confirmKeypair = generateEd25519Keypair();
  const confirmKey = await storeConfirmKey(confirmKeypair.privateKeyHex);
  try {
    return await exchangePairingKeys({ ...params, tls, keypair, confirmKeypair, confirmKey, qrPin });
  } catch (err) {
    await deleteConfirmKey(confirmKey).catch(() => undefined);
    throw err;
  }
}

async function exchangePairingKeys(params: {
  qr: ParsedPairingQrPayload;
  clientName: string;
  platform: 'ios' | 'android';
  tls: AllyTlsTransport;
  allowReplace?: boolean;
  keypair: Ed25519DeviceKeypair;
  confirmKeypair: Ed25519DeviceKeypair;
  confirmKey: ConfirmKeyInfo;
  qrPin: string;
}): Promise<{
  response: PairCompleteResponse;
  credentials: StoredDeviceCredentials;
  endpoints: PairedEndpointConfig[];
}> {
  const { tls, keypair, qrPin } = params;
  const requestBody = JSON.stringify({
    pairing_token: params.qr.pairingToken,
    client_name: params.clientName,
    platform: params.platform,
    ed25519_pubkey_b64: keypair.publicKeyBase64,
    confirm_public_key: params.confirmKeypair.publicKeyBase64,
  });

  let lastError: Error | null = null;
  for (const endpointOrigin of params.qr.endpoints) {
    try {
      const resp = await tls.pinnedRequest({
        url: `${endpointOrigin.replace(/\/+$/, '')}/api/v1/pair/complete`,
        method: 'POST',
        pinnedSpkiSha256: params.qr.spkiSha256,
        headers: { 'Content-Type': 'application/json' },
        bodyText: requestBody,
        timeoutMs: 8000,
      });

      if (resp.status < 200 || resp.status >= 300) {
        const parsedErr = ApiErrorEnvelopeSchema.safeParse(JSON.parse(resp.bodyText));
        if (parsedErr.success) {
          throw new CompanionApiError({
            message: parsedErr.data.error.message,
            status: resp.status,
            code: parsedErr.data.error.code,
            recoverable: parsedErr.data.error.recoverable,
            details: parsedErr.data.error.details,
          });
        }
        throw new Error(`Pairing did not work (error ${resp.status}). Make a new QR code and try again.`);
      }

      const parsed = PairCompleteResponseSchema.parse(JSON.parse(resp.bodyText));
      if (!params.qr.deviceIdIsPlaceholder && parsed.device_id !== params.qr.deviceId) {
        throw new PairingIdentityError(
          'The device that answered is not the one in the QR code. Nothing was saved.',
        );
      }
      if (!params.qr.deviceIdIsPlaceholder && parsed.role !== params.qr.role) {
        throw new PairingIdentityError(
          `Expected to pair with a ${params.qr.role}, but a ${parsed.role} answered. Nothing was saved.`,
        );
      }
      if (parsed.spki_sha256 && normalizeSpkiBase64Url(parsed.spki_sha256) !== qrPin) {
        throw new PairingIdentityError(
          'The device reported a different security fingerprint from the one you verified. Nothing was saved.',
        );
      }
      const previous = await loadDeviceCredentials(parsed.device_id);
      if (previous && !params.allowReplace) {
        throw new PairingReplacesExistingError(
          normalizeSpkiBase64Url(previous.pinnedSpkiSha256) !== qrPin,
        );
      }
      const effectivePin = params.qr.spkiSha256;
      const credentials: StoredDeviceCredentials = {
        deviceId: parsed.device_id,
        clientId: parsed.client_id,
        privateKeyHex: keypair.privateKeyHex,
        publicKeyBase64: keypair.publicKeyBase64,
        pinnedSpkiSha256: effectivePin,
        pairedAtMs: Date.now(),
        confirmKey: params.confirmKey,
      };
      await saveDeviceCredentials(credentials);
      if (previous?.confirmKey) {
        await deleteConfirmKey(previous.confirmKey).catch(() => undefined);
      }

      const endpoints: PairedEndpointConfig[] =
        parsed.endpoints.length > 0
          ? parsed.endpoints.map((ep) =>
              typeof ep === 'string'
                ? {
                    kind: classifyEndpointUrl(ep, parsed.role),
                    url: ep,
                    spkiSha256: effectivePin,
                    expectedDeviceId: parsed.device_id,
                  }
                : {
                    ...ep,
                    spkiSha256: effectivePin,
                    expectedDeviceId: parsed.device_id,
                  },
            )
          : params.qr.endpoints.map((url) => ({
              kind: classifyEndpointUrl(url, parsed.role),
              url,
              spkiSha256: effectivePin,
              expectedDeviceId: parsed.device_id,
            }));

      return { response: parsed, credentials, endpoints };
    } catch (err) {
      lastError = err instanceof Error ? err : new Error(String(err));
      if (
        err instanceof CompanionApiError ||
        err instanceof PairingIdentityError ||
        err instanceof PairingReplacesExistingError
      ) {
        throw err;
      }
    }
  }

  throw lastError ?? new Error('The device did not answer. Check that your phone is on the same Wi-Fi and that the QR code is still on the screen.');
}

/**
 * Routes whose handlers de-duplicate `idempotency_key` server-side. Sending a key elsewhere does
 * nothing, so other routes must never be added here without checking the agent first.
 */
const DEDUPLICATED_POST_ROUTES: readonly RegExp[] = [
  /^\/api\/v1\/storage\/move$/,
  /^\/api\/v1\/storage\/migrate-sd-ntfs$/,
  /^\/api\/v1\/saves\/(?:backup|restore)$/,
  /^\/api\/v1\/bridge\/stage-push$/,
  /^\/api\/v1\/mods\/games\/[^/]+\/install$/,
];

/**
 * A dropped connection does not say whether the agent acted. Repeating is safe for reads and
 * previews, and for de-duplicated jobs when the retry reaches the same agent: a PC bridge keeps its
 * own record of keys, so it cannot recognise a job first sent straight to the handheld.
 */
function canResendAfterDrop(
  params: { method: string; pathAndQuery: string; body?: Record<string, unknown> },
  from: PairedEndpointConfig,
  to: PairedEndpointConfig,
): boolean {
  if (params.method === 'GET' || params.body?.dry_run === true) {
    return true;
  }
  const sameAgent =
    (from.kind === 'pc_bridge') === (to.kind === 'pc_bridge') &&
    from.expectedDeviceId !== undefined &&
    from.expectedDeviceId === to.expectedDeviceId;
  return (
    sameAgent &&
    params.method === 'POST' &&
    typeof params.body?.idempotency_key === 'string' &&
    DEDUPLICATED_POST_ROUTES.some((route) => route.test(params.pathAndQuery))
  );
}

export class CompanionApiClient {
  private readonly ctx: CompanionClientContext;

  constructor(ctx: CompanionClientContext) {
    this.ctx = ctx;
  }

  private formatRoutePath(endpoint: PairedEndpointConfig, pathAndQuery: string): string {
    const normalized = pathAndQuery.startsWith('/') ? pathAndQuery : `/${pathAndQuery}`;
    if (endpoint.kind === 'pc_bridge' && endpoint.handheld_id) {
      return normalized.replace(
        /^\/api\/v1\//,
        `/api/v1/h/${encodeURIComponent(endpoint.handheld_id)}/`,
      );
    }
    return normalized;
  }

  private async requestJson<T>(params: {
    method: 'GET' | 'POST' | 'PUT' | 'DELETE';
    pathAndQuery: string;
    schema: z.ZodType<T, z.ZodTypeDef, unknown>;
    body?: Record<string, unknown>;
    extraHeaders?: Record<string, string>;
    timeoutMs?: number;
  }): Promise<T> {
    if (!this.ctx.credentials) {
      throw new CompanionApiError({
        message: 'Nothing is paired yet. Pair a handheld or computer first.',
        status: 401,
        code: 'AUTH_MISSING',
      });
    }

    const tls = this.ctx.tls ?? AllyTls;
    let endpoint = this.ctx.resolver.getActiveEndpoint();
    if (!endpoint) {
      const resolved = await this.ctx.resolver.resolve(this.ctx.candidates);
      endpoint = resolved.activeEndpoint;
    }
    if (!endpoint) {
      throw new CompanionApiError({
        message: 'Handheld is asleep or unreachable.',
        status: 503,
        code: 'HANDHELD_UNREACHABLE',
      });
    }

    const credentials = this.ctx.credentials;
    const bodyText = params.body ? JSON.stringify(params.body) : undefined;
    const sendVia = (
      target: PairedEndpointConfig,
      signing: ConfirmationSigning,
    ): Promise<PinnedHttpResponse> => {
      const rawPath = this.formatRoutePath(target, params.pathAndQuery);
      const signed = signCanonicalRequest({
        method: params.method,
        rawPathAndQuery: rawPath,
        clientId: credentials.clientId,
        privateKeyHex: credentials.privateKeyHex,
        body: bodyText,
        ...signing,
      });
      return tls.pinnedRequest({
        url: `${target.url.replace(/\/+$/, '')}${rawPath}`,
        method: params.method,
        pinnedSpkiSha256: target.spkiSha256,
        headers: {
          ...(params.extraHeaders ?? {}),
          ...signed.headers,
          ...(bodyText !== undefined ? { 'Content-Type': 'application/json' } : {}),
        },
        bodyText,
        ...(params.timeoutMs !== undefined ? { timeoutMs: params.timeoutMs } : {}),
      });
    };

    const firstEndpoint = endpoint;
    const response = await sendWithConfirmation({
      credentials,
      confirmHeaders: params.extraHeaders,
      send: async (signing) => {
        try {
          return await sendVia(firstEndpoint, signing);
        } catch (networkErr) {
          if (networkErr instanceof TlsPinMismatchError) {
            throw networkErr;
          }
          // Re-resolve either way, so the user's next attempt starts on a working route.
          const failover = await this.ctx.resolver.resolve(this.ctx.candidates, {
            forceFailoverFromCurrent: true,
          });
          const next = failover.activeEndpoint;
          if (next && canResendAfterDrop(params, firstEndpoint, next)) {
            return sendVia(next, signing);
          }
          if (params.method === 'GET' || params.body?.dry_run === true) {
            throw networkErr;
          }
          throw new CompanionApiError({
            message:
              'The connection dropped before the handheld replied, so this action may or may not have run. Refresh and check before trying again.',
            status: 503,
            code: 'HANDHELD_UNREACHABLE',
          });
        }
      },
    });

    if (response.status < 200 || response.status >= 300) {
      let parsedErr: ReturnType<typeof ApiErrorEnvelopeSchema.safeParse> | null = null;
      try {
        parsedErr = ApiErrorEnvelopeSchema.safeParse(JSON.parse(response.bodyText));
      } catch {
        parsedErr = null;
      }
      if (parsedErr?.success) {
        throw new CompanionApiError({
          message:
            parsedErr.data.error.code === 'CONFIRMATION_KEY_REQUIRED'
              ? REPAIR_FOR_APPROVALS_MESSAGE
              : parsedErr.data.error.message,
          status: response.status,
          code: parsedErr.data.error.code,
          recoverable: parsedErr.data.error.recoverable,
          details: parsedErr.data.error.details,
        });
      }
      throw new CompanionApiError({
        message: `That did not work (error ${response.status}). Try again in a moment.`,
        status: response.status,
      });
    }

    return params.schema.parse(JSON.parse(response.bodyText));
  }

  public async fetchOverview(): Promise<OverviewResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoOverview();
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/overview',
      schema: OverviewResponseSchema,
    });
  }

  public async fetchDoctorReport(): Promise<DoctorReport> {
    if (this.ctx.isDemoMode) {
      return createDemoDoctorReport();
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/health/doctor',
      schema: DoctorReportSchema,
    });
  }

  public async fetchGames(): Promise<GameEntry[]> {
    if (this.ctx.isDemoMode) {
      return createDemoGames();
    }
    const res = await this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/storage/games',
      schema: GamesListResponseSchema,
    });
    return res.games;
  }

  public async previewSteamMove(appid: string, destDrive: string): Promise<SteamMovePreview> {
    if (this.ctx.isDemoMode) {
      return createDemoSteamMovePreview(appid, destDrive);
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/storage/move',
      schema: SteamMovePreviewSchema,
      timeoutMs: PREVIEW_TIMEOUT_MS,
      body: {
        appid,
        dest_drive: destDrive,
        dry_run: true,
        idempotency_key: generateNonceHex(16),
      },
    });
  }

  public async executeSteamMove(
    appid: string,
    destDrive: string,
    confirmHeaders: Record<string, string>,
    idempotencyKey?: string,
  ): Promise<JobAcceptedResponse> {
    if (this.ctx.isDemoMode) {
      return { job_id: `demo_move_${appid}`, status: 'running' };
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/storage/move',
      schema: JobAcceptedResponseSchema,
      body: {
        appid,
        dest_drive: destDrive,
        dry_run: false,
        idempotency_key: idempotencyKey ?? generateNonceHex(16),
      },
      extraHeaders: confirmHeaders,
    });
  }

  public async previewSdNtfsMigration(
    drive: string,
    stagingTarget: 'internal_ssd' | 'external_drive' = 'internal_ssd',
    volumeLabel = 'AllySD',
    stagingDrive?: string,
  ): Promise<SdNtfsMigratePreview> {
    if (this.ctx.isDemoMode) {
      return createDemoSdNtfsMigratePreview(stagingTarget, stagingDrive);
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/storage/migrate-sd-ntfs',
      schema: SdNtfsMigratePreviewSchema,
      timeoutMs: PREVIEW_TIMEOUT_MS,
      body: {
        drive,
        staging_target: stagingTarget,
        ...(stagingDrive ? { staging_drive: stagingDrive } : {}),
        volume_label: volumeLabel,
        dry_run: true,
        idempotency_key: generateNonceHex(16),
      },
    });
  }

  public async executeSdNtfsMigration(
    drive: string,
    stagingTarget: 'internal_ssd' | 'external_drive',
    confirmHeaders: Record<string, string>,
    volumeLabel = 'AllySD',
    stagingDrive?: string,
    idempotencyKey?: string,
  ): Promise<JobAcceptedResponse> {
    if (this.ctx.isDemoMode) {
      return { job_id: 'demo_sd_ntfs_migrate', status: 'running' };
    }
    const cleanLetter = drive.replace(/[:\\/]/g, '').trim().toUpperCase();
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/storage/migrate-sd-ntfs',
      schema: JobAcceptedResponseSchema,
      body: {
        drive,
        staging_target: stagingTarget,
        ...(stagingDrive ? { staging_drive: stagingDrive } : {}),
        volume_label: volumeLabel,
        confirm_token: `FORMAT-${cleanLetter}-TO-NTFS`,
        dry_run: false,
        idempotency_key: idempotencyKey ?? generateNonceHex(16),
      },
      extraHeaders: confirmHeaders,
    });
  }

  public async previewOrCleanOrphanedShaderCaches(
    dryRun: boolean,
    confirmHeaders?: Record<string, string>,
  ): Promise<OrphanedCacheCleanupResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoOrphanedCachePreview(dryRun);
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/storage/clean-shader-cache',
      schema: OrphanedCacheCleanupResponseSchema,
      body: {
        dry_run: dryRun,
        idempotency_key: generateNonceHex(16),
      },
      extraHeaders: confirmHeaders,
    });
  }

  public async fetchFileRoots(): Promise<BrowsableRoot[]> {
    if (this.ctx.isDemoMode) {
      return createDemoBrowsableRoots();
    }
    const res = await this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/files/roots',
      schema: z.object({ roots: z.array(BrowsableRootSchema) }),
    });
    return res.roots;
  }

  public async listFiles(root: BrowsableRoot['id'], relPath = ''): Promise<FileEntry[]> {
    if (this.ctx.isDemoMode) {
      return createDemoFiles(root);
    }
    const q = `?root=${encodeURIComponent(root)}&path=${encodeURIComponent(relPath)}`;
    const res = await this.requestJson({
      method: 'GET',
      pathAndQuery: `/api/v1/files/list${q}`,
      schema: FileListResponseSchema,
    });
    return res.entries;
  }

  public async bridgeStagePush(
    stagedRelPath: string,
    destRoot: BrowsableRoot['id'],
    confirmHeaders: Record<string, string>,
  ): Promise<JobAcceptedResponse> {
    if (this.ctx.isDemoMode) {
      return { job_id: 'demo_bridge_push', status: 'running' };
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/bridge/stage-push',
      schema: JobAcceptedResponseSchema,
      body: {
        staged_rel_path: stagedRelPath,
        dest_root: destRoot,
        idempotency_key: generateNonceHex(16),
      },
      extraHeaders: confirmHeaders,
    });
  }

  public async fetchSaveSnapshots(): Promise<SaveSnapshot[]> {
    if (this.ctx.isDemoMode) {
      return createDemoSaveSnapshots();
    }
    const res = await this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/saves/snapshots',
      schema: z.object({ snapshots: z.array(SaveSnapshotSchema) }),
    });
    return res.snapshots;
  }

  public async previewSaveBackup(): Promise<SaveBackupPreview> {
    if (this.ctx.isDemoMode) {
      return createDemoSaveBackupPreview();
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/saves/backup',
      schema: SaveBackupPreviewSchema,
      timeoutMs: PREVIEW_TIMEOUT_MS,
      body: { dry_run: true, idempotency_key: generateNonceHex(16) },
    });
  }

  public async executeSaveBackup(
    extraHeaders?: Record<string, string>,
    idempotencyKey?: string,
  ): Promise<JobAcceptedResponse> {
    if (this.ctx.isDemoMode) {
      return { job_id: 'demo_save_backup', status: 'running' };
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/saves/backup',
      schema: JobAcceptedResponseSchema,
      body: {
        dry_run: false,
        idempotency_key: idempotencyKey ?? generateNonceHex(16),
      },
      extraHeaders,
    });
  }

  public async previewSaveRestore(snapshotId: string): Promise<SaveRestorePreview> {
    if (this.ctx.isDemoMode) {
      return createDemoSaveRestorePreview(snapshotId);
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/saves/restore',
      schema: SaveRestorePreviewSchema,
      timeoutMs: PREVIEW_TIMEOUT_MS,
      body: {
        snapshot_id: snapshotId,
        dry_run: true,
        idempotency_key: generateNonceHex(16),
      },
    });
  }

  public async executeSaveRestore(
    snapshotId: string,
    confirmHeaders: Record<string, string>,
    idempotencyKey?: string,
  ): Promise<JobAcceptedResponse> {
    if (this.ctx.isDemoMode) {
      return { job_id: `demo_restore_${snapshotId}`, status: 'running' };
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/saves/restore',
      schema: JobAcceptedResponseSchema,
      body: {
        snapshot_id: snapshotId,
        dry_run: false,
        idempotency_key: idempotencyKey ?? generateNonceHex(16),
      },
      extraHeaders: confirmHeaders,
    });
  }

  public async fetchModsGames(): Promise<ModsGamesResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoModsGames();
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/mods/games',
      schema: ModsGamesResponseSchema,
    });
  }

  public async setGameExcluded(name: string, exclude: boolean): Promise<void> {
    if (this.ctx.isDemoMode) {
      return;
    }
    await this.requestJson({
      method: 'POST',
      pathAndQuery: exclude ? '/api/v1/mods/exclude' : '/api/v1/mods/unexclude',
      schema: z.object({ ok: z.boolean() }),
      body: { name },
    });
  }

  public async fetchModDetail(gameId: string): Promise<ModDetailResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoModDetail(gameId);
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: `/api/v1/mods/games/${encodeURIComponent(gameId)}`,
      schema: ModDetailResponseSchema,
    });
  }

  public async toggleMod(
    gameId: string,
    modName: string,
    action: 'enable' | 'disable',
    confirmHeaders: Record<string, string>,
  ): Promise<void> {
    if (this.ctx.isDemoMode) {
      return;
    }
    await this.requestJson({
      method: 'POST',
      pathAndQuery: `/api/v1/mods/games/${encodeURIComponent(gameId)}/toggle`,
      schema: z.object({ ok: z.boolean() }),
      body: { mod_name: modName, action },
      extraHeaders: confirmHeaders,
      timeoutMs: MOD_CHANGE_TIMEOUT_MS,
    });
  }

  public async removeMod(
    gameId: string,
    modName: string,
    confirmHeaders: Record<string, string>,
  ): Promise<void> {
    if (this.ctx.isDemoMode) {
      return;
    }
    await this.requestJson({
      method: 'POST',
      pathAndQuery: `/api/v1/mods/games/${encodeURIComponent(gameId)}/remove`,
      schema: z.object({ ok: z.boolean() }),
      body: { mod_name: modName, dry_run: false },
      extraHeaders: confirmHeaders,
      timeoutMs: MOD_CHANGE_TIMEOUT_MS,
    });
  }

  public async previewModInstall(
    gameId: string,
    source: { type: 'upload' | 'catalog'; upload_id?: string; url?: string },
  ): Promise<ModInstallPreview> {
    if (this.ctx.isDemoMode) {
      return createDemoFomodPreview();
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: `/api/v1/mods/games/${encodeURIComponent(gameId)}/install`,
      schema: ModInstallPreviewSchema,
      // The mod is downloaded and checked before the preview can say what it does.
      timeoutMs: MOD_PREVIEW_TIMEOUT_MS,
      body: {
        source,
        dry_run: true,
        idempotency_key: generateNonceHex(16),
      },
    });
  }

  public async executeModInstall(
    gameId: string,
    source: { type: 'upload' | 'catalog'; upload_id?: string; url?: string },
    fomodChoices: Record<string, string[]> | undefined,
    confirmHeaders: Record<string, string>,
    idempotencyKey?: string,
  ): Promise<JobAcceptedResponse> {
    if (this.ctx.isDemoMode) {
      return { job_id: `demo_mod_install_${gameId}`, status: 'running' };
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: `/api/v1/mods/games/${encodeURIComponent(gameId)}/install`,
      schema: JobAcceptedResponseSchema,
      body: {
        source,
        fomod_choices: fomodChoices,
        dry_run: false,
        idempotency_key: idempotencyKey ?? generateNonceHex(16),
      },
      extraHeaders: confirmHeaders,
    });
  }

  public async searchModCatalog(gameId: string, query: string): Promise<ModCatalogResponse> {
    if (this.ctx.isDemoMode) {
      const all = createDemoCatalogItems();
      const q = query.trim().toLowerCase();
      return { items: q ? all.filter((it) => it.name.toLowerCase().includes(q)) : all, unreachable: [] };
    }
    const qs = `?game_id=${encodeURIComponent(gameId)}&q=${encodeURIComponent(query)}&live=1&nexus=1`;
    return this.requestJson({
      method: 'GET',
      pathAndQuery: `/api/v1/mods/catalog${qs}`,
      schema: ModCatalogResponseSchema,
      timeoutMs: MOD_SEARCH_TIMEOUT_MS,
    });
  }

  public async rollbackModBackup(
    backupId: string,
    confirmHeaders: Record<string, string>,
  ): Promise<void> {
    if (this.ctx.isDemoMode) {
      return;
    }
    await this.requestJson({
      method: 'POST',
      pathAndQuery: `/api/v1/mods/backups/${encodeURIComponent(backupId)}/rollback`,
      schema: z.object({ ok: z.boolean() }),
      body: {},
      extraHeaders: confirmHeaders,
      timeoutMs: MOD_CHANGE_TIMEOUT_MS,
    });
  }

  public async fetchPresets(): Promise<PresetsStatusResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoPresets();
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/presets',
      schema: PresetsStatusResponseSchema,
    });
  }

  public async previewPresetApply(presetId: string): Promise<PresetApplyPreview> {
    if (this.ctx.isDemoMode) {
      return createDemoPresetPreview(presetId);
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/presets/apply',
      schema: PresetApplyPreviewSchema,
      body: { preset_id: presetId, dry_run: true },
    });
  }

  public async executePresetApply(
    presetId: string,
    confirmHeaders: Record<string, string>,
  ): Promise<{ ok: boolean; message: string }> {
    if (this.ctx.isDemoMode) {
      return { ok: true, message: `Applied ${presetId} in Preview Mode.` };
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/presets/apply',
      schema: z.object({ ok: z.boolean(), message: z.string() }),
      body: { preset_id: presetId, dry_run: false },
      extraHeaders: confirmHeaders,
    });
  }

  public async previewPowerAction(action: PowerAction): Promise<PowerActionResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoPowerPreview(action, true);
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/power/action',
      schema: PowerActionResponseSchema,
      body: { action, dry_run: true, confirm_disconnect: true },
    });
  }

  public async executePowerAction(
    action: PowerAction,
    confirmHeaders: Record<string, string>,
  ): Promise<PowerActionResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoPowerPreview(action, false);
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/power/action',
      schema: PowerActionResponseSchema,
      body: { action, dry_run: false, confirm_disconnect: true },
      extraHeaders: confirmHeaders,
    });
  }

  public async fetchStreamingStatus(): Promise<StreamingStatusResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoStreamingStatus();
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/streaming',
      schema: StreamingStatusResponseSchema,
    });
  }

  public async launchStreamingApp(appId: AllowlistedStreamingAppId): Promise<void> {
    if (this.ctx.isDemoMode) {
      return;
    }
    await this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/streaming/launch',
      schema: z.object({ ok: z.boolean() }),
      body: { app_id: appId },
    });
  }

  public async fetchPairedDevices(): Promise<PairedClient[]> {
    if (this.ctx.isDemoMode) {
      return createDemoPairedClients();
    }
    const res = await this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/devices',
      schema: DevicesListResponseSchema,
    });
    return res.devices;
  }

  public async revokePairedDevice(
    clientId: string,
    confirmHeaders: Record<string, string>,
  ): Promise<void> {
    if (this.ctx.isDemoMode) {
      return;
    }
    await this.requestJson({
      method: 'DELETE',
      pathAndQuery: `/api/v1/devices/${encodeURIComponent(clientId)}`,
      schema: z.object({ ok: z.boolean() }),
      extraHeaders: confirmHeaders,
    });
  }

  public async shutdownMobileListener(confirmHeaders: Record<string, string>): Promise<void> {
    if (this.ctx.isDemoMode) {
      return;
    }
    await this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/agent/shutdown',
      schema: z.object({ ok: z.boolean() }),
      body: {},
      extraHeaders: confirmHeaders,
    });
  }

  public async fetchJobStatus(jobId: string): Promise<JobStatus> {
    if (this.ctx.isDemoMode) {
      return createDemoCompletedJob(jobId, 'demo', 'Completed in Preview Mode');
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: `/api/v1/jobs/${encodeURIComponent(jobId)}`,
      schema: JobStatusSchema,
    });
  }

  public async fetchCapabilities(): Promise<CapabilitiesResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoCapabilities();
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/capabilities',
      schema: CapabilitiesResponseSchema,
    });
  }

  public async runCapabilitySetup(
    capabilityId: string,
    actionId: string,
    params?: Record<string, unknown>,
    confirmHeaders?: Record<string, string>,
  ): Promise<CapabilitySetupResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoCapabilitySetupResult(capabilityId, actionId);
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/capabilities/setup',
      schema: CapabilitySetupResponseSchema,
      body: {
        capability_id: capabilityId,
        action_id: actionId,
        ...(params ? { params } : {}),
      },
      extraHeaders: confirmHeaders,
    });
  }

  public async fetchBatteryDiagnostics(): Promise<BatteryDiagnosticsResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoBatteryDiagnostics();
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/battery',
      schema: BatteryDiagnosticsResponseSchema,
    });
  }

  public async fetchRescueProcesses(): Promise<RescueProcessesResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoRescueProcesses();
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/rescue/processes',
      schema: RescueProcessesResponseSchema,
    });
  }

  public async closeHungProcess(
    pid: number,
    processName: string,
    confirmHeaders: Record<string, string>,
    force = false,
  ): Promise<RescueCloseResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoRescueCloseResult(pid, processName, force);
    }
    return this.requestJson({
      method: 'POST',
      pathAndQuery: '/api/v1/rescue/close',
      schema: RescueCloseResponseSchema,
      body: {
        pid,
        process_name: processName,
        force,
      },
      extraHeaders: confirmHeaders,
    });
  }

  public async fetchMedia(
    kind: 'all' | 'screenshot' | 'clip' = 'all',
    limit = 60,
  ): Promise<MediaListResponse> {
    const effLimit = Math.max(
      1,
      Math.min(1000, Math.trunc(Number.isFinite(limit) ? limit : 60)),
    );
    if (this.ctx.isDemoMode) {
      return createDemoMediaList(kind, effLimit);
    }
    const qs = `?kind=${encodeURIComponent(kind)}&limit=${encodeURIComponent(String(effLimit))}`;
    return this.requestJson({
      method: 'GET',
      pathAndQuery: `/api/v1/media${qs}`,
      schema: MediaListResponseSchema,
    });
  }

  public async fetchTravelReadiness(): Promise<TravelReadinessResponse> {
    if (this.ctx.isDemoMode) {
      return createDemoTravelReadiness();
    }
    return this.requestJson({
      method: 'GET',
      pathAndQuery: '/api/v1/travel',
      schema: TravelReadinessResponseSchema,
    });
  }
}
