import { z } from 'zod';

export const CanonicalErrorCodeSchema = z.enum([
  'AUTH_MISSING',
  'AUTH_INVALID_SIGNATURE',
  'AUTH_TIMESTAMP_SKEW',
  'AUTH_REPLAY_DETECTED',
  'AUTH_REVOKED',
  'PAIRING_EXPIRED',
  'PAIRING_INVALID',
  'PAIRING_LOCKED',
  'RATE_LIMITED',
  'CONFIRMATION_REQUIRED',
  'CONFIRMATION_KEY_REQUIRED',
  'CONFLICT_LOCKED',
  'SAFETY_VIOLATION',
  'STEAM_RUNNING',
  'EXFAT_UNSUPPORTED',
  'INSUFFICIENT_SPACE',
  'ANTI_CHEAT_LOCKED',
  'ADMIN_REQUIRED',
  'HANDHELD_UNREACHABLE',
  'TRANSFER_CHECKSUM_MISMATCH',
  'TRANSFER_NOT_FOUND',
  'JOB_NOT_FOUND',
]);

export type CanonicalErrorCode = z.infer<typeof CanonicalErrorCodeSchema>;

export const ApiErrorEnvelopeSchema = z.object({
  error: z.object({
    code: CanonicalErrorCodeSchema,
    message: z.string(),
    recoverable: z.boolean(),
    details: z.record(z.unknown()).optional(),
  }),
});

export type ApiErrorEnvelope = z.infer<typeof ApiErrorEnvelopeSchema>;

export const DeviceRoleSchema = z.enum(['handheld', 'bridge']);
export type DeviceRole = z.infer<typeof DeviceRoleSchema>;

export const PingResponseSchema = z.object({
  protocol_version: z.literal(1),
  device_id: z.string().min(1),
  device_name: z.string().min(1),
  role: DeviceRoleSchema,
  pair_active: z.boolean(),
  server_time_ms: z.number().int().nonnegative(),
  handheld_reachable: z.boolean().optional(),
});
export type PingResponse = z.infer<typeof PingResponseSchema>;

export const EndpointCandidateSchema = z.object({
  kind: z.enum(['direct_lan', 'direct_tailscale', 'pc_bridge']),
  url: z.string().url().startsWith('https://'),
  handheld_id: z.string().optional(),
});
export type EndpointCandidate = z.infer<typeof EndpointCandidateSchema>;

export const PairCompleteRequestSchema = z.object({
  pairing_token: z.string().min(8),
  client_name: z.string().min(1).max(64),
  platform: z.enum(['ios', 'android', 'mobile']),
  ed25519_pubkey_b64: z.string().min(32),
  confirm_public_key: z.string().min(32),
});
export type PairCompleteRequest = z.infer<typeof PairCompleteRequestSchema>;

export const PairCompleteResponseSchema = z.object({
  client_id: z.string().min(1),
  device_id: z.string().min(1),
  device_name: z.string().min(1),
  role: DeviceRoleSchema,
  spki_sha256: z.string().min(32).optional(),
  endpoints: z.array(
    z.union([
      EndpointCandidateSchema,
      z
        .string()
        .url()
        .startsWith('https://'),
    ]),
  ),
});
export type PairCompleteResponse = z.infer<typeof PairCompleteResponseSchema>;

export const PairedClientSchema = z.object({
  client_id: z.string().min(1),
  client_name: z.string().min(1),
  platform: z
    .string()
    .transform((val): 'ios' | 'android' | 'mobile' => {
      const low = val.trim().toLowerCase();
      if (low === 'ios' || low === 'ipados' || low === 'iphone' || low === 'ipad') {
        return 'ios';
      }
      if (low === 'android') {
        return 'android';
      }
      return 'mobile';
    }),
  paired_at: z.string(),
  last_seen_at: z.string(),
  is_self: z.boolean().optional(),
});
export type PairedClient = z.infer<typeof PairedClientSchema>;

export const DevicesListResponseSchema = z.object({
  devices: z.array(PairedClientSchema),
});

export const VolumeInfoSchema = z.object({
  drive: z.string(),
  label: z.string(),
  filesystem: z.string(),
  total_bytes: z.number().nonnegative(),
  free_bytes: z.number().nonnegative(),
  is_removable: z.boolean().optional(),
});
export type VolumeInfo = z.infer<typeof VolumeInfoSchema>;

export const ActiveOperationLockSchema = z.object({
  holder: z.string(),
  job_id: z.string(),
  operation: z.string(),
  started_at: z.string(),
});
export type ActiveOperationLock = z.infer<typeof ActiveOperationLockSchema>;

export const OverviewResponseSchema = z.object({
  api_version: z.literal(1),
  generated_at: z.string(),
  device_id: z.string(),
  hardware: z.object({
    friendly_name: z.string(),
    model_code: z.string(),
    manufacturer: z.string(),
    cpu: z.string(),
    ram_total_bytes: z.number().nonnegative(),
    os_caption: z.string(),
    os_build: z.string(),
    has_sd_thermal_advisory: z.boolean(),
  }),
  environment: z.object({
    steam_path: z.string(),
    steam_libraries: z.array(z.string()),
    xbox_roots: z.array(z.string()),
    emulation_root: z.string(),
    backup_root: z.string(),
    volumes: z.array(VolumeInfoSchema),
  }),
  system: z.object({
    battery_percent: z.number().min(0).max(100),
    on_ac_power: z.boolean(),
    antivirus_enabled: z.boolean(),
    realtime_protection_enabled: z.boolean(),
    fast_startup_enabled: z.boolean(),
    all_schemes_hibernate: z.boolean(),
    sshd_running: z.boolean(),
    paired_phones_count: z.number().int().nonnegative(),
  }),
  warnings: z.array(z.string()),
  active_lock: ActiveOperationLockSchema.nullable(),
  handheld_profile: z.record(z.unknown()).nullish(),
  capabilities: z.record(z.unknown()).nullish(),
  endpoint_info: z.object({
    mode: z.enum(['handheld_direct', 'pc_bridge']),
    agent_listener_mode: z.enum(['on_demand', 'ac_or_signin']),
  }),
});
export type OverviewResponse = z.infer<typeof OverviewResponseSchema>;

export const AuditLogEntrySchema = z.object({
  timestamp: z.string(),
  initiator: z.string(),
  action: z.string(),
  outcome: z.enum(['ok', 'preview', 'blocked', 'failed']),
  summary: z.string(),
});
export type AuditLogEntry = z.infer<typeof AuditLogEntrySchema>;

/**
 * Read-only Doctor diagnostic report.
 * Strictly read-only inspection: exposes zero driver, BIOS, or VRAM mutation fields.
 */
export const DoctorReportSchema = z.object({
  generated_at: z.string(),
  read_only: z.literal(true),
  hardware_summary: z.object({
    model: z.string(),
    bios_version: z.string(),
    gpu_driver_version: z.string(),
    wifi_adapter: z.string(),
    os_build: z.string(),
  }),
  storage_health: z.array(
    z.object({
      drive: z.string(),
      filesystem: z.string(),
      free_percent: z.number(),
      status: z.enum(['healthy', 'low_space', 'advisory']),
      note: z.string().optional(),
    }),
  ),
  security_checks: z.array(
    z.object({
      id: z.string(),
      label: z.string(),
      passed: z.boolean(),
      detail: z.string(),
    }),
  ),
  warnings: z.array(z.string()),
  audit_log: z.array(AuditLogEntrySchema),
});
export type DoctorReport = z.infer<typeof DoctorReportSchema>;

export const GameEntrySchema = z.object({
  id: z.string(),
  store: z.enum(['steam', 'steam_archived', 'xbox', 'epic', 'gog', 'custom']),
  name: z.string(),
  drive: z.string(),
  filesystem: z.string(),
  install_path: z.string(),
  size_bytes: z.number().nonnegative(),
  can_move_to_sd: z.boolean(),
  lock_reason: z.string().optional(),
  adapter: z.string().optional(),
});
export type GameEntry = z.infer<typeof GameEntrySchema>;

export const GamesListResponseSchema = z.object({
  games: z.array(GameEntrySchema),
});

export const SteamMovePreviewSchema = z.object({
  dry_run: z.literal(true),
  appid: z.string(),
  game_name: z.string(),
  from_path: z.string(),
  to_path: z.string(),
  dest_drive: z.string(),
  dest_filesystem: z.string(),
  size_bytes: z.number().nonnegative(),
  free_bytes_after_move: z.number(),
  buffer_bytes_required: z.number().nonnegative(),
  steam_running: z.boolean(),
  blocking_processes: z.array(z.string()),
  safety_steps: z.array(z.string()),
  advisories: z.array(z.string()),
  can_proceed: z.boolean(),
});
export type SteamMovePreview = z.infer<typeof SteamMovePreviewSchema>;

export const SdNtfsMigrateRequestSchema = z.object({
  drive: z.string().regex(/^[D-Z]:?$/i),
  staging_target: z.enum(['internal_ssd', 'external_drive']).default('internal_ssd'),
  staging_drive: z.string().regex(/^[C-Z]:?$/i).optional(),
  volume_label: z.string().min(1).max(32).default('AllySD'),
  confirm_token: z.string().optional(),
  dry_run: z.boolean(),
  idempotency_key: z.string().min(8),
});
export type SdNtfsMigrateRequest = z.infer<typeof SdNtfsMigrateRequestSchema>;

export const SdNtfsMigratePreviewSchema = z.object({
  dry_run: z.literal(true),
  drive: z.string(),
  current_filesystem: z.string(),
  target_filesystem: z.literal('NTFS'),
  detected_file_count: z.number().int().nonnegative(),
  detected_used_bytes: z.number().nonnegative(),
  staging_location: z.string(),
  staging_free_bytes: z.number().nonnegative(),
  buffer_bytes_required: z.number().nonnegative(),
  blocking_processes: z.array(z.string()),
  requires_admin: z.boolean(),
  is_admin_available: z.boolean(),
  workflow_steps: z.array(z.string()),
  warnings: z.array(z.string()),
  can_proceed: z.boolean(),
});
export type SdNtfsMigratePreview = z.infer<typeof SdNtfsMigratePreviewSchema>;

export const OrphanedCacheItemSchema = z.object({
  kind: z.enum(['steam_shadercache', 'expired_staging']),
  appid: z.string().optional(),
  path: z.string(),
  file_count: z.number().int().nonnegative(),
  size_bytes: z.number().nonnegative(),
});
export type OrphanedCacheItem = z.infer<typeof OrphanedCacheItemSchema>;

export const OrphanedCacheCleanupResponseSchema = z.object({
  dry_run: z.boolean(),
  total_files: z.number().int().nonnegative(),
  total_reclaimable_bytes: z.number().nonnegative(),
  items: z.array(OrphanedCacheItemSchema),
  skipped_protected_note: z.string(),
  cleaned_count: z.number().int().nonnegative().optional(),
});
export type OrphanedCacheCleanupResponse = z.infer<typeof OrphanedCacheCleanupResponseSchema>;

export const JobLifecycleStatusSchema = z.enum([
  'queued',
  'running',
  'completed',
  'failed',
  'cancelled',
]);
export type JobLifecycleStatus = z.infer<typeof JobLifecycleStatusSchema>;

export const JobStatusSchema = z.object({
  job_id: z.string().min(1),
  type: z.string(),
  status: JobLifecycleStatusSchema,
  progress_pct: z.number().min(0).max(100),
  stage: z.string(),
  message: z.string(),
  result: z.record(z.unknown()).nullish(),
  error: z.string().nullish(),
});
export type JobStatus = z.infer<typeof JobStatusSchema>;

export const JobAcceptedResponseSchema = z.object({
  job_id: z.string().min(1),
  status: JobLifecycleStatusSchema,
  deduplicated: z.boolean().optional(),
  job: z.record(z.unknown()).optional(),
});
export type JobAcceptedResponse = z.infer<typeof JobAcceptedResponseSchema>;

export const BrowsableRootSchema = z.object({
  id: z.enum(['inbox', 'emulation_roms', 'screenshots', 'downloads', 'save_backups']),
  label: z.string(),
  windows_path: z.string(),
  free_bytes: z.preprocess((v) => (v === null || v === undefined ? 0 : v), z.number().nonnegative()),
  writable: z.boolean(),
});
export type BrowsableRoot = z.infer<typeof BrowsableRootSchema>;

export const FileEntrySchema = z.object({
  name: z.string(),
  rel_path: z.string(),
  is_dir: z.boolean(),
  size_bytes: z.number().nonnegative(),
  modified_at: z.string(),
  sha256: z.string().optional(),
});
export type FileEntry = z.infer<typeof FileEntrySchema>;

export const FileListResponseSchema = z.object({
  root: z.string(),
  current_path: z.string(),
  entries: z.array(FileEntrySchema),
});

export const UploadInitRequestSchema = z.object({
  root: z.enum(['inbox', 'emulation_roms', 'screenshots', 'downloads', 'save_backups']),
  rel_path: z.string().min(1),
  total_bytes: z.number().int().nonnegative(),
  sha256: z.string().regex(/^[0-9a-f]{64}$/i),
  chunk_size: z.number().int().positive(),
  overwrite: z.boolean(),
  idempotency_key: z.string().min(8),
});
export type UploadInitRequest = z.infer<typeof UploadInitRequestSchema>;

export const UploadInitResponseSchema = z.object({
  upload_id: z.string().min(1),
  chunk_size: z.number().int().positive(),
  total_chunks: z.number().int().nonnegative(),
  received_chunks: z.array(z.number().int().nonnegative()),
});
export type UploadInitResponse = z.infer<typeof UploadInitResponseSchema>;

export const UploadStatusResponseSchema = z.object({
  upload_id: z.string().min(1),
  total_bytes: z.number().int().nonnegative(),
  chunk_size: z.number().int().positive(),
  total_chunks: z.number().int().nonnegative(),
  received_chunks: z.array(z.number().int().nonnegative()),
});
export type UploadStatusResponse = z.infer<typeof UploadStatusResponseSchema>;

export const ChunkPutResponseSchema = z.object({
  index: z.number().int().nonnegative(),
  received: z.literal(true),
});

export const UploadCompleteResponseSchema = z.object({
  ok: z.literal(true),
  upload_id: z.string().optional(),
  path: z.string(),
  sha256: z.string().regex(/^[0-9a-f]{64}$/i),
  bytes: z.number().int().nonnegative(),
});
export type UploadCompleteResponse = z.infer<typeof UploadCompleteResponseSchema>;

export const SaveSnapshotSchema = z.object({
  snapshot_id: z.string(),
  created_at: z.string(),
  engine: z.enum(['ludusavi', 'native_folders', 'emudeck_zip', 'zip_archive', 'pre_restore']),
  game_count: z.number().int().nonnegative(),
  size_bytes: z.number().nonnegative(),
  archive_rel_path: z.string(),
  sha256: z.string(),
});
export type SaveSnapshot = z.infer<typeof SaveSnapshotSchema>;

export const SaveBackupPreviewSchema = z.object({
  dry_run: z.literal(true),
  engine: z.enum(['ludusavi', 'native_folders']),
  target_dir: z.string(),
  detected_games: z.array(z.string()),
  /** Unticked on the Saves page of the computer or handheld. An older app there does not send it. */
  left_out_games: z.array(z.string()).default([]),
  total_files: z.number().int().nonnegative(),
  estimated_bytes: z.number().nonnegative(),
});
export type SaveBackupPreview = z.infer<typeof SaveBackupPreviewSchema>;

export const SaveRestorePreviewSchema = z.object({
  dry_run: z.literal(true),
  snapshot_id: z.string(),
  snapshot_created_at: z.string(),
  games_to_restore: z.array(z.string()),
  total_bytes: z.number().nonnegative(),
  will_create_pre_restore_snapshot: z.literal(true),
  running_game_conflicts: z.array(z.string()),
  can_proceed: z.boolean(),
});
export type SaveRestorePreview = z.infer<typeof SaveRestorePreviewSchema>;

export const ModAdapterBadgeSchema = z.enum([
  'SMAPI',
  'RED4ext',
  'Lovely',
  'Everest',
  'Lumafly',
  'BG3',
  'BepInEx',
  'Generic',
]);

export const ModGameSummarySchema = z.object({
  game_id: z.string(),
  name: z.string(),
  adapter: ModAdapterBadgeSchema,
  mod_dir: z.string(),
  enabled_count: z.number().int().nonnegative(),
  disabled_count: z.number().int().nonnegative(),
});
export type ModGameSummary = z.infer<typeof ModGameSummarySchema>;

export const ExcludedGameEntrySchema = z.object({
  name: z.string(),
  reason: z.enum(['anti_cheat_locked', 'user_hidden']),
  can_unexclude: z.boolean(),
  // True when the folder could not be looked through. Apps before 1.3.4 do not send it.
  anti_cheat_unknown: z.boolean().optional(),
});
export type ExcludedGameEntry = z.infer<typeof ExcludedGameEntrySchema>;

export const ModsGamesResponseSchema = z.object({
  active: z.array(ModGameSummarySchema),
  excluded: z.array(ExcludedGameEntrySchema),
  total_scanned: z.number().int().nonnegative(),
});
export type ModsGamesResponse = z.infer<typeof ModsGamesResponseSchema>;

export const InstalledModEntrySchema = z.object({
  name: z.string(),
  enabled: z.boolean(),
  is_dir: z.boolean(),
  version: z.string().optional(),
  has_update: z.boolean().optional(),
  latest_version: z.string().optional(),
});
export type InstalledModEntry = z.infer<typeof InstalledModEntrySchema>;

export const ModBackupEntrySchema = z.object({
  backup_id: z.string(),
  created_at: z.string(),
  action: z.string(),
  file_count: z.number().int().nonnegative(),
  summary: z.string(),
});
export type ModBackupEntry = z.infer<typeof ModBackupEntrySchema>;

export const ModDetailResponseSchema = z.object({
  game: ModGameSummarySchema,
  mod_dir: z.string(),
  mods: z.array(InstalledModEntrySchema),
  backups: z.array(ModBackupEntrySchema),
});
export type ModDetailResponse = z.infer<typeof ModDetailResponseSchema>;

/** true, false, ["flag", name, value], or ["and" | "or", rule, ...]. */
export type FomodRule = boolean | (string | FomodRule)[];
export const FomodRuleSchema: z.ZodType<FomodRule> = z.lazy(() =>
  z.union([z.boolean(), z.array(z.union([z.string(), FomodRuleSchema]))]),
);

export const FomodPluginOptionSchema = z.object({
  id: z.string(),
  name: z.string(),
  description: z.string(),
  recommended: z.boolean().optional(),
  type_descriptor: z.string().optional(),
  type_rules: z.array(z.object({ when: FomodRuleSchema, type: z.string() })).optional(),
  condition_flags: z.array(z.object({ name: z.string(), value: z.string() })).optional(),
});
export type FomodPluginOption = z.infer<typeof FomodPluginOptionSchema>;

export const FomodGroupTypeSchema = z.enum([
  'SelectExactlyOne',
  'SelectAny',
  'SelectAtMostOne',
  'SelectAtLeastOne',
  'SelectAll',
]);
export type FomodGroupType = z.infer<typeof FomodGroupTypeSchema>;

export const FomodGroupSchema = z.object({
  id: z.string(),
  name: z.string(),
  type: FomodGroupTypeSchema,
  options: z.array(FomodPluginOptionSchema),
});
export type FomodGroup = z.infer<typeof FomodGroupSchema>;

export const FomodStepSchema = z.object({
  id: z.string(),
  name: z.string(),
  groups: z.array(FomodGroupSchema),
  /** When this step is asked. Always, if left out. */
  visible: FomodRuleSchema.optional(),
});
export type FomodStep = z.infer<typeof FomodStepSchema>;

export const ModInstallPreviewSchema = z.object({
  dry_run: z.literal(true),
  archive_name: z.string(),
  has_fomod: z.boolean(),
  fomod_steps: z.array(FomodStepSchema).optional(),
  file_count: z.number().int().nonnegative(),
  total_bytes: z.number().nonnegative(),
  will_overwrite: z.boolean(),
  rollback_backup_guaranteed: z.literal(true),
  /** Other mods this one needs, added before it. */
  also_adds: z.array(z.string()).optional(),
  /** Needed mods that are on the handheld but turned off. */
  turned_off: z.array(z.string()).optional(),
});
export type ModInstallPreview = z.infer<typeof ModInstallPreviewSchema>;

export const ModCatalogItemSchema = z.object({
  id: z.string(),
  name: z.string(),
  version: z.string(),
  source: z.enum(['smapi.io', 'github', 'thunderstore', 'nexus']),
  summary: z.string(),
  download_url: z.string().url(),
});
export type ModCatalogItem = z.infer<typeof ModCatalogItemSchema>;

export const ModCatalogResponseSchema = z.object({
  items: z.array(ModCatalogItemSchema),
  /** Sites that did not answer, so mods may be missing. */
  unreachable: z.array(z.string()).default([]),
});
export type ModCatalogResponse = z.infer<typeof ModCatalogResponseSchema>;

export const PresetDefinitionSchema = z.object({
  id: z.enum(['hibernate_on_power_button', 'bag_safe_wake_guard', 'disable_fast_startup']),
  title: z.string(),
  summary: z.string(),
  default_description: z.string(),
  requires_admin: z.boolean(),
  currently_applied: z.boolean(),
});
export type PresetDefinition = z.infer<typeof PresetDefinitionSchema>;

export const PresetsStatusResponseSchema = z.object({
  is_admin: z.boolean(),
  has_backup: z.boolean(),
  scheme_count: z.number().int().nonnegative(),
  presets: z.array(PresetDefinitionSchema),
});
export type PresetsStatusResponse = z.infer<typeof PresetsStatusResponseSchema>;

export const PresetApplyPreviewSchema = z.object({
  dry_run: z.literal(true),
  preset_id: z.string(),
  title: z.string(),
  changes_summary: z.array(z.string()),
  rollback_note: z.string(),
  requires_admin: z.boolean(),
  can_proceed: z.boolean(),
});
export type PresetApplyPreview = z.infer<typeof PresetApplyPreviewSchema>;

export const PowerActionSchema = z.enum(['hibernate', 'sleep', 'restart']);
export type PowerAction = z.infer<typeof PowerActionSchema>;

export const PowerActionResponseSchema = z.object({
  dry_run: z.boolean(),
  action: PowerActionSchema,
  scheduled_in_ms: z.number().int().nonnegative(),
  disconnect_warning: z.string(),
  can_proceed: z.boolean().optional(),
  active_lock: ActiveOperationLockSchema.nullable().optional(),
});
export type PowerActionResponse = z.infer<typeof PowerActionResponseSchema>;

export const AllowlistedStreamingAppIdSchema = z.enum([
  'moonlight',
  'chiaki_ng',
  'es_de',
  'xbox_app',
  'greenlight',
  'steam_bigpicture',
]);
export type AllowlistedStreamingAppId = z.infer<typeof AllowlistedStreamingAppIdSchema>;

export const StreamingAppStatusSchema = z.object({
  app_id: AllowlistedStreamingAppIdSchema,
  label: z.string(),
  category: z.enum(['pc_streaming', 'console_remote', 'emulation', 'launcher']),
  installed: z.boolean(),
  detail: z.string(),
});
export type StreamingAppStatus = z.infer<typeof StreamingAppStatusSchema>;

export const StreamingStatusResponseSchema = z.object({
  apps: z.array(StreamingAppStatusSchema),
  gamepad_mode_reminder: z.string(),
});
export type StreamingStatusResponse = z.infer<typeof StreamingStatusResponseSchema>;

export const CapabilityStateSchema = z.enum(['ready', 'needs_setup', 'hidden']);
export type CapabilityState = z.infer<typeof CapabilityStateSchema>;

export const CapabilityPrerequisiteSchema = z.object({
  id: z.string(),
  label: z.string(),
  ok: z.boolean(),
  optional: z.boolean(),
  detail: z.string(),
});
export type CapabilityPrerequisite = z.infer<typeof CapabilityPrerequisiteSchema>;

export const CapabilityActionSpecSchema = z.object({
  id: z.string(),
  label: z.string(),
  description: z.string(),
  primary: z.boolean(),
  params_schema: z.array(z.string()),
});
export type CapabilityActionSpec = z.infer<typeof CapabilityActionSpecSchema>;

export const CapabilityItemSchema = z.object({
  id: z.string(),
  title: z.string(),
  tool_label: z.string(),
  optional: z.boolean(),
  state: CapabilityStateSchema,
  auto_detected: z.boolean(),
  enabled_by_preference: z.boolean(),
  hidden: z.boolean(),
  overview: z.string(),
  prerequisites: z.array(CapabilityPrerequisiteSchema),
  actions: z.array(CapabilityActionSpecSchema),
  walkthrough_steps: z.array(z.string()),
  details: z.record(z.unknown()).optional(),
  sub_capabilities: z.record(z.unknown()).optional(),
});
export type CapabilityItem = z.infer<typeof CapabilityItemSchema>;

export const CapabilitiesResponseSchema = z.object({
  ok: z.boolean(),
  checked_at: z.string(),
  capabilities: z.record(CapabilityItemSchema),
  ordered: z.array(CapabilityItemSchema),
  summary: z.object({
    ready_count: z.number().int().nonnegative(),
    needs_setup_count: z.number().int().nonnegative(),
    hidden_count: z.number().int().nonnegative(),
    auto_detected_count: z.number().int().nonnegative(),
  }),
});
export type CapabilitiesResponse = z.infer<typeof CapabilitiesResponseSchema>;

export const CapabilitySetupResponseSchema = z.object({
  ok: z.boolean(),
  capability_id: z.string(),
  action_id: z.string(),
  message: z.string(),
  next_step: z.string(),
  updated_capability: CapabilityItemSchema,
});
export type CapabilitySetupResponse = z.infer<typeof CapabilitySetupResponseSchema>;

export const WakeTimerEntrySchema = z.object({
  owner_type: z.string(),
  owner: z.string(),
  expires_raw: z.string(),
  reason: z.string(),
  is_windows_update: z.boolean(),
});
export type WakeTimerEntry = z.infer<typeof WakeTimerEntrySchema>;

export const BatteryDiagnosticsResponseSchema = z.object({
  ok: z.boolean(),
  collected_at: z.string(),
  design_capacity_mwh: z.number().nullable(),
  full_charge_capacity_mwh: z.number().nullable(),
  health_pct: z.number().nullable(),
  wear_pct: z.number().nullable(),
  cycle_count: z.number().nullable(),
  estimated_charge_remaining: z.number().nullable(),
  battery_status_label: z.string(),
  on_ac: z.boolean().nullable(),
  battery_care_80_likely: z.boolean(),
  calibration_note: z.string(),
  bag_safety_status: z.enum(['protected', 'attention', 'wake_timers_active', 'modern_standby_risk']),
  bag_safety_explanation: z.string(),
  power_button_hibernate: z.boolean(),
  rtcwake_dc_index: z.number().nullable(),
  rtcwake_dc_mode: z.string(),
  wake_timers: z.array(WakeTimerEntrySchema),
  has_windows_update_wake_timer: z.boolean(),
  last_wake: z.object({
    wake_history_count: z.number().int().nonnegative(),
    wake_source_count: z.number().int().nonnegative(),
    source_type: z.string(),
    summary: z.string(),
  }),
});
export type BatteryDiagnosticsResponse = z.infer<typeof BatteryDiagnosticsResponseSchema>;

export const RescueProcessEntrySchema = z.object({
  pid: z.number().int().positive(),
  process_name: z.string(),
  process_stem: z.string(),
  window_title: z.string(),
  responding: z.boolean(),
  memory_mb: z.number().nonnegative(),
  session_id: z.number().int().positive(),
  is_known_game_or_launcher: z.boolean(),
  exe_path: z.string().optional(),
});
export type RescueProcessEntry = z.infer<typeof RescueProcessEntrySchema>;

export const RescueProcessesResponseSchema = z.object({
  ok: z.boolean(),
  collected_at: z.string(),
  processes: z.array(RescueProcessEntrySchema),
  counts: z.object({
    total: z.number().int().nonnegative(),
    unresponsive: z.number().int().nonnegative(),
    known_games_or_launchers: z.number().int().nonnegative(),
  }),
});
export type RescueProcessesResponse = z.infer<typeof RescueProcessesResponseSchema>;

export const RescueCloseResponseSchema = z.object({
  ok: z.boolean(),
  closed: z.boolean(),
  already_exited: z.boolean().optional(),
  forced: z.boolean(),
  graceful_attempted: z.boolean().optional(),
  method: z.string(),
  pid: z.number().int().positive(),
  process_name: z.string(),
  completed_at: z.string().optional(),
});
export type RescueCloseResponse = z.infer<typeof RescueCloseResponseSchema>;

export const MediaItemSchema = z.object({
  media_id: z.string(),
  source: z.string(),
  source_label: z.string(),
  game_name: z.string(),
  appid: z.string(),
  title: z.string(),
  filename: z.string(),
  kind: z.enum(['screenshot', 'clip']),
  extension: z.string(),
  mime_type: z.string(),
  size_bytes: z.number().int().nonnegative(),
  captured_at: z.string(),
});
export type MediaItem = z.infer<typeof MediaItemSchema>;

export const MediaListResponseSchema = z.object({
  ok: z.boolean(),
  kind: z.enum(['all', 'screenshot', 'clip']),
  limit: z.number().int().positive(),
  total_count: z.number().int().nonnegative(),
  total_bytes: z.number().int().nonnegative(),
  screenshot_count: z.number().int().nonnegative(),
  clip_count: z.number().int().nonnegative(),
  items: z.array(MediaItemSchema),
});
export type MediaListResponse = z.infer<typeof MediaListResponseSchema>;

export const TravelCheckItemSchema = z.object({
  id: z.string(),
  title: z.string(),
  status: z.enum(['ready', 'advisory', 'action_needed']),
  detail: z.string(),
  quick_fix_action: z.string().nullable(),
});
export type TravelCheckItem = z.infer<typeof TravelCheckItemSchema>;

export const TravelReadinessResponseSchema = z.object({
  ok: z.boolean(),
  overall_status: z.enum(['ready', 'advisory', 'action_needed']),
  score_passed: z.number().int().nonnegative(),
  score_total: z.number().int().positive(),
  checks: z.array(TravelCheckItemSchema),
  checked_at: z.string(),
});
export type TravelReadinessResponse = z.infer<typeof TravelReadinessResponseSchema>;

export const WsEventSchema = z.discriminatedUnion('event', [
  z.object({
    event: z.literal('job.progress'),
    job_id: z.string(),
    progress_pct: z.number().min(0).max(100),
    stage: z.string(),
    message: z.string(),
  }),
  z.object({
    event: z.literal('job.completed'),
    job_id: z.string(),
    message: z.string(),
  }),
  z.object({
    event: z.literal('job.failed'),
    job_id: z.string(),
    error: z.string(),
  }),
  z.object({
    event: z.literal('lock.changed'),
    active_lock: ActiveOperationLockSchema.nullable(),
  }),
  z.object({
    event: z.literal('system.heartbeat'),
    battery_percent: z.number().min(0).max(100),
    on_ac_power: z.boolean(),
  }),
]);
export type WsEvent = z.infer<typeof WsEventSchema>;
