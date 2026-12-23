import type {
  BatteryDiagnosticsResponse,
  BrowsableRoot,
  CapabilitiesResponse,
  CapabilitySetupResponse,
  DoctorReport,
  FileEntry,
  GameEntry,
  JobStatus,
  MediaItem,
  MediaListResponse,
  ModCatalogItem,
  ModDetailResponse,
  ModInstallPreview,
  ModsGamesResponse,
  OrphanedCacheCleanupResponse,
  OverviewResponse,
  PairedClient,
  PowerAction,
  PowerActionResponse,
  PresetApplyPreview,
  PresetsStatusResponse,
  RescueCloseResponse,
  RescueProcessesResponse,
  SaveBackupPreview,
  SaveRestorePreview,
  SaveSnapshot,
  SdNtfsMigratePreview,
  SteamMovePreview,
  StreamingStatusResponse,
  TravelReadinessResponse,
} from './schemas';

const GIB = 1024 ** 3;
const MIB = 1024 ** 2;

export function createDemoOverview(): OverviewResponse {
  const nowIso = new Date().toISOString();
  return {
    api_version: 1,
    generated_at: nowIso,
    device_id: 'demo-handheld-rc72la',
    hardware: {
      friendly_name: 'ASUS ROG Ally X (RC72LA)',
      model_code: 'RC72LA',
      manufacturer: 'ASUSTeK COMPUTER INC.',
      cpu: 'AMD Ryzen Z1 Extreme (8C / 16T)',
      ram_total_bytes: 24 * GIB,
      os_caption: 'Microsoft Windows 11 Home',
      os_build: '26100.2605',
      has_sd_thermal_advisory: false,
    },
    environment: {
      steam_path: 'C:\\Program Files (x86)\\Steam',
      steam_libraries: ['C:\\Program Files (x86)\\Steam', 'D:\\SteamLibrary'],
      xbox_roots: ['C:\\XboxGames'],
      emulation_root: 'D:\\Emulation',
      backup_root: 'D:\\AllyCompanion',
      volumes: [
        {
          drive: 'C:',
          label: 'OS',
          filesystem: 'NTFS',
          total_bytes: 1906 * GIB,
          free_bytes: 312 * GIB,
          is_removable: false,
        },
        {
          drive: 'D:',
          label: 'AllySD',
          filesystem: 'exFAT',
          total_bytes: 476 * GIB,
          free_bytes: 298 * GIB,
          is_removable: true,
        },
      ],
    },
    system: {
      battery_percent: 84,
      on_ac_power: false,
      antivirus_enabled: true,
      realtime_protection_enabled: true,
      fast_startup_enabled: false,
      all_schemes_hibernate: true,
      sshd_running: true,
      paired_phones_count: 1,
    },
    warnings: [
      'The memory card (D:) uses exFAT. Steam games and emulators work on it. Xbox games stay on C: unless you convert the card to NTFS.',
    ],
    active_lock: null,
    endpoint_info: {
      mode: 'handheld_direct',
      agent_listener_mode: 'on_demand',
    },
  };
}

export function createDemoGames(): GameEntry[] {
  return [
    {
      id: '413150',
      store: 'steam',
      name: 'Stardew Valley',
      drive: 'C:',
      filesystem: 'NTFS',
      install_path: 'C:\\Program Files (x86)\\Steam\\steamapps\\common\\Stardew Valley',
      size_bytes: Math.round(0.68 * GIB),
      can_move_to_sd: true,
      adapter: 'SMAPI',
    },
    {
      id: '1145360',
      store: 'steam',
      name: 'Hades',
      drive: 'C:',
      filesystem: 'NTFS',
      install_path: 'C:\\Program Files (x86)\\Steam\\steamapps\\common\\Hades',
      size_bytes: Math.round(11.4 * GIB),
      can_move_to_sd: true,
    },
    {
      id: '367520',
      store: 'steam',
      name: 'Hollow Knight',
      drive: 'D:',
      filesystem: 'exFAT',
      install_path: 'D:\\SteamLibrary\\steamapps\\common\\Hollow Knight',
      size_bytes: Math.round(7.45 * GIB),
      can_move_to_sd: true,
      adapter: 'Lumafly',
    },
    {
      id: 'xbox-forza-horizon-5',
      store: 'xbox',
      name: 'Forza Horizon 5',
      drive: 'C:',
      filesystem: 'NTFS',
      install_path: 'C:\\XboxGames\\Forza Horizon 5',
      size_bytes: Math.round(138.2 * GIB),
      can_move_to_sd: false,
      lock_reason: 'Use the Xbox app on the handheld to move this game.',
    },
  ];
}

export function createDemoSteamMovePreview(appid: string, destDrive: string): SteamMovePreview {
  const games = createDemoGames();
  const game = games.find((g) => g.id === appid) ?? games[0];
  const destFs = destDrive.toUpperCase().startsWith('D') ? 'exFAT' : 'NTFS';
  const toRoot = destDrive.toUpperCase().startsWith('D')
    ? 'D:\\SteamLibrary\\steamapps\\common'
    : 'C:\\Program Files (x86)\\Steam\\steamapps\\common';
  return {
    dry_run: true,
    appid: game.id,
    game_name: game.name,
    from_path: game.install_path,
    to_path: `${toRoot}\\${game.name}`,
    dest_drive: destDrive,
    dest_filesystem: destFs,
    size_bytes: game.size_bytes,
    free_bytes_after_move: 298 * GIB - game.size_bytes,
    buffer_bytes_required: 2 * GIB,
    steam_running: false,
    blocking_processes: [],
    safety_steps: [
      'Checks that Steam is closed',
      'Checks that there is enough free space',
      'Copies the game',
      'Compares every file with the original',
      'Tells Steam where the game is now, then removes the original',
    ],
    advisories: [],
    can_proceed: true,
  };
}

export function createDemoSdNtfsMigratePreview(
  stagingTarget: 'internal_ssd' | 'external_drive' = 'internal_ssd',
  stagingDrive = 'C:',
): SdNtfsMigratePreview {
  const usedBytes = Math.round(42.6 * GIB);
  const driveLetter = stagingDrive.replace(/[:\\/]/g, '').trim().toUpperCase() || 'C';
  const stagingPath =
    stagingTarget === 'external_drive' || driveLetter !== 'C'
      ? `${driveLetter}:\\AllyCompanion\\sd_staging`
      : 'C:\\Users\\Player\\AllyCompanion\\SdMigrationStaging';
  return {
    dry_run: true,
    drive: 'D:',
    current_filesystem: 'exFAT',
    target_filesystem: 'NTFS',
    detected_file_count: 4812,
    detected_used_bytes: usedBytes,
    staging_location: stagingPath,
    staging_free_bytes: 312 * GIB,
    buffer_bytes_required: 2 * GIB,
    blocking_processes: [],
    requires_admin: true,
    is_admin_available: true,
    workflow_steps: [
      `Copies your files from the card to ${stagingPath}`,
      'Compares every copy with the card',
      'Erases D: and formats it as NTFS',
      'Copies your files back, compares them again, and then removes the backup',
    ],
    warnings: [
      'Step 3 erases the card. Your files are safe in the backup from step 1.',
      'Keep the handheld plugged in until it is done.',
    ],
    can_proceed: true,
  };
}

export function createDemoOrphanedCachePreview(dryRun: boolean): OrphanedCacheCleanupResponse {
  const items = [
    {
      kind: 'steam_shadercache' as const,
      appid: '1091500',
      path: 'C:\\Program Files (x86)\\Steam\\steamapps\\shadercache\\1091500',
      file_count: 318,
      size_bytes: Math.round(1.42 * GIB),
    },
    {
      kind: 'steam_shadercache' as const,
      appid: '1245620',
      path: 'C:\\Program Files (x86)\\Steam\\steamapps\\shadercache\\1245620',
      file_count: 204,
      size_bytes: Math.round(890 * MIB),
    },
    {
      kind: 'expired_staging' as const,
      path: 'D:\\AllyCompanion\\.ally_staging\\upload_expired_48h',
      file_count: 2,
      size_bytes: Math.round(256 * MIB),
    },
  ];
  const totalBytes = items.reduce((acc, it) => acc + it.size_bytes, 0);
  const totalFiles = items.reduce((acc, it) => acc + it.file_count, 0);
  return {
    dry_run: dryRun,
    total_files: dryRun ? totalFiles : 0,
    total_reclaimable_bytes: dryRun ? totalBytes : 0,
    items: dryRun ? items : [],
    skipped_protected_note:
      'Only leftovers from games you have uninstalled. Installed games and your own files are not touched.',
    cleaned_count: dryRun ? undefined : items.length,
  };
}

export function createDemoBrowsableRoots(): BrowsableRoot[] {
  return [
    {
      id: 'inbox',
      label: 'Handheld Inbox',
      windows_path: 'D:\\AllyCompanion\\Inbox',
      free_bytes: 298 * GIB,
      writable: true,
    },
    {
      id: 'emulation_roms',
      label: 'Emulation ROMs',
      windows_path: 'D:\\Emulation\\roms',
      free_bytes: 298 * GIB,
      writable: true,
    },
    {
      id: 'screenshots',
      label: 'Screenshots',
      windows_path: 'C:\\Users\\Player\\Pictures\\Screenshots',
      free_bytes: 312 * GIB,
      writable: true,
    },
    {
      id: 'downloads',
      label: 'Downloads',
      windows_path: 'C:\\Users\\Player\\Downloads',
      free_bytes: 312 * GIB,
      writable: true,
    },
    {
      id: 'save_backups',
      label: 'Save Archives',
      windows_path: 'D:\\AllyCompanion\\Saves',
      free_bytes: 298 * GIB,
      writable: false,
    },
  ];
}

export function createDemoFiles(root: BrowsableRoot['id']): FileEntry[] {
  const nowIso = new Date().toISOString();
  if (root === 'screenshots') {
    return [
      {
        name: 'Capture_2026_12_20_194500.png',
        rel_path: 'Capture_2026_12_20_194500.png',
        is_dir: false,
        size_bytes: Math.round(3.4 * MIB),
        modified_at: nowIso,
      },
    ];
  }
  return [
    {
      name: 'TexturePack_v2.zip',
      rel_path: 'TexturePack_v2.zip',
      is_dir: false,
      size_bytes: Math.round(48.5 * MIB),
      modified_at: nowIso,
    },
    {
      name: 'HomebrewDemo.chd',
      rel_path: 'HomebrewDemo.chd',
      is_dir: false,
      size_bytes: Math.round(220 * MIB),
      modified_at: nowIso,
    },
  ];
}

export function createDemoSaveSnapshots(): SaveSnapshot[] {
  const now = Date.now();
  return [
    {
      snapshot_id: 'snap_20261221_1830',
      created_at: new Date(now - 3600_000 * 4).toISOString(),
      engine: 'ludusavi',
      game_count: 18,
      size_bytes: Math.round(142.6 * MIB),
      archive_rel_path: 'snap_20261221_1830.zip',
      sha256: 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    },
    {
      snapshot_id: 'snap_20261218_2115',
      created_at: new Date(now - 3600_000 * 72).toISOString(),
      engine: 'ludusavi',
      game_count: 17,
      size_bytes: Math.round(138.2 * MIB),
      archive_rel_path: 'snap_20261218_2115.zip',
      sha256: '9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08',
    },
  ];
}

export function createDemoSaveBackupPreview(): SaveBackupPreview {
  return {
    dry_run: true,
    engine: 'ludusavi',
    target_dir: 'D:\\AllyCompanion\\Saves',
    detected_games: ['Stardew Valley', 'Hades', 'Hollow Knight', 'Celeste', 'Balatro'],
    left_out_games: [],
    total_files: 264,
    estimated_bytes: Math.round(144.8 * MIB),
  };
}

export function createDemoSaveRestorePreview(snapshotId: string): SaveRestorePreview {
  return {
    dry_run: true,
    snapshot_id: snapshotId,
    snapshot_created_at: new Date(Date.now() - 3600_000 * 4).toISOString(),
    games_to_restore: ['Stardew Valley', 'Hades', 'Hollow Knight'],
    total_bytes: Math.round(142.6 * MIB),
    will_create_pre_restore_snapshot: true,
    running_game_conflicts: [],
    can_proceed: true,
  };
}

export function createDemoModsGames(): ModsGamesResponse {
  return {
    active: [
      {
        game_id: 'stardew-valley',
        name: 'Stardew Valley',
        adapter: 'SMAPI',
        mod_dir: 'C:\\Program Files (x86)\\Steam\\steamapps\\common\\Stardew Valley\\Mods',
        enabled_count: 4,
        disabled_count: 1,
      },
      {
        game_id: 'hollow-knight',
        name: 'Hollow Knight',
        adapter: 'Lumafly',
        mod_dir: 'D:\\SteamLibrary\\steamapps\\common\\Hollow Knight\\hollow_knight_Data\\Managed\\Mods',
        enabled_count: 2,
        disabled_count: 0,
      },
    ],
    excluded: [
      {
        name: 'Apex Legends',
        reason: 'anti_cheat_locked',
        can_unexclude: false,
      },
      {
        name: 'Elden Ring',
        reason: 'anti_cheat_locked',
        can_unexclude: false,
      },
      {
        name: 'Terraria',
        reason: 'user_hidden',
        can_unexclude: true,
      },
    ],
    total_scanned: 14,
  };
}

export function createDemoModDetail(gameId: string): ModDetailResponse {
  const summary =
    createDemoModsGames().active.find((g) => g.game_id === gameId) ??
    createDemoModsGames().active[0];
  return {
    game: summary,
    mod_dir: summary.mod_dir,
    mods: [
      {
        name: 'ContentPatcher',
        enabled: true,
        is_dir: true,
        version: '2.4.0',
        has_update: true,
        latest_version: '2.5.1',
      },
      {
        name: 'UIInfoSuite2',
        enabled: true,
        is_dir: true,
        version: '2.3.7',
        has_update: false,
      },
      {
        name: 'LookupAnything',
        enabled: true,
        is_dir: true,
        version: '1.46.0',
        has_update: false,
      },
      {
        name: 'GenericModConfigMenu',
        enabled: true,
        is_dir: true,
        version: '1.14.0',
        has_update: false,
      },
      {
        name: 'SeasonalOutfits',
        enabled: false,
        is_dir: true,
        version: '1.2.0',
        has_update: false,
      },
    ],
    backups: [
      {
        backup_id: '20261220_1710_install_ContentPatcher',
        created_at: new Date(Date.now() - 3600_000 * 24).toISOString(),
        action: 'install',
        file_count: 18,
        summary: 'Files kept before updating Content Patcher',
      },
    ],
  };
}

export function createDemoFomodPreview(archiveName = 'VisualOverhaul_FOMOD.zip'): ModInstallPreview {
  return {
    dry_run: true,
    archive_name: archiveName,
    has_fomod: true,
    file_count: 42,
    total_bytes: Math.round(36.4 * MIB),
    will_overwrite: true,
    rollback_backup_guaranteed: true,
    fomod_steps: [
      {
        id: 'step-quality',
        name: 'Texture Resolution & Handheld Preset',
        groups: [
          {
            id: 'group-preset',
            name: 'Resolution Target',
            type: 'SelectExactlyOne',
            options: [
              {
                id: 'opt-1080p-handheld',
                name: '1080p Handheld Balanced (Recommended)',
                description: 'Crisp textures tuned for 1080p displays with minimal VRAM overhead.',
                recommended: true,
              },
              {
                id: 'opt-720p-battery',
                name: '720p Battery Saver',
                description: 'Lightweight mipmaps optimized for 15W battery play.',
              },
            ],
          },
          {
            id: 'group-addons',
            name: 'Optional Visual Add-Ons',
            type: 'SelectAny',
            options: [
              {
                id: 'opt-high-contrast-ui',
                name: 'High-Contrast Controller Prompts',
                description: 'Larger ABXY button icons legible on 7-inch screens.',
                recommended: true,
              },
              {
                id: 'opt-weather-particles',
                name: 'Soft Rain & Snow Particles',
                description: 'Subtle ambient weather overlays.',
              },
            ],
          },
        ],
      },
    ],
  };
}

export function createDemoCatalogItems(): ModCatalogItem[] {
  return [
    {
      id: 'Pathoschild.ContentPatcher',
      name: 'Content Patcher',
      version: '2.5.1',
      source: 'smapi.io',
      summary: 'Loads data and image packs without replacing core game XNB files.',
      download_url: 'https://github.com/Pathoschild/StardewMods/releases/download/2.5.1/ContentPatcher.zip',
    },
    {
      id: 'Annosz.UIInfoSuite2',
      name: 'UI Info Suite 2',
      version: '2.3.7',
      source: 'github',
      summary: 'Displays calendar, luck, crop timers, and range overlays in-game.',
      download_url: 'https://github.com/Annosz/UIInfoSuite2/releases/download/v2.3.7/UIInfoSuite2.zip',
    },
  ];
}

export function createDemoPresets(): PresetsStatusResponse {
  return {
    is_admin: true,
    has_backup: true,
    scheme_count: 4,
    presets: [
      {
        id: 'hibernate_on_power_button',
        title: 'Power Button Hibernates',
        summary:
          'The power button saves what you were doing and turns the handheld fully off, so it uses no battery in a bag.',
        default_description:
          'Restore Saved Power Settings puts back the power button action saved for each power plan.',
        requires_admin: false,
        currently_applied: true,
      },
      {
        id: 'bag_safe_wake_guard',
        title: 'Stop It Waking in a Bag',
        summary:
          'Stops Windows from waking the handheld for updates while it is not plugged in.',
        default_description:
          'Restore Saved Power Settings puts back the battery wake timer setting saved for each power plan.',
        requires_admin: false,
        currently_applied: true,
      },
      {
        id: 'disable_fast_startup',
        title: 'Turn Off Fast Startup',
        summary:
          'Shutting down turns the handheld fully off. Starting it takes a little longer.',
        default_description: 'Restore Saved Power Settings puts back the Fast Startup setting saved before this change.',
        requires_admin: true,
        currently_applied: true,
      },
    ],
  };
}

export function createDemoPresetPreview(presetId: string): PresetApplyPreview {
  if (presetId === 'restore_windows_defaults') {
    return {
      dry_run: true,
      preset_id: 'restore_windows_defaults',
      title: 'Restore Saved Power Settings',
      changes_summary: [
        'Puts back what the power button did before',
        'Puts back the Fast Startup setting',
      ],
      rollback_note: 'This undoes every power setting Ally Companion changed.',
      requires_admin: true,
      can_proceed: true,
    };
  }
  if (presetId === 'bag_safe_wake_guard') {
    return {
      dry_run: true,
      preset_id: 'bag_safe_wake_guard',
      title: 'Stop It Waking in a Bag',
      changes_summary: [
        'Saves the settings you have now',
        'Stops Windows from waking the handheld on battery',
      ],
      rollback_note: 'Reversible anytime in one tap via Restore Saved Power Settings.',
      requires_admin: false,
      can_proceed: true,
    };
  }
  return {
    dry_run: true,
    preset_id: presetId,
    title:
      presetId === 'hibernate_on_power_button'
        ? 'Power Button Hibernates'
        : 'Turn Off Fast Startup',
    changes_summary:
      presetId === 'hibernate_on_power_button'
        ? [
            'Saves the settings you have now',
            'Makes the power button hibernate',
          ]
        : [
            'Saves the setting you have now',
            'Turns off Fast Startup',
          ],
    rollback_note: 'Reversible anytime in one tap via Restore Saved Power Settings.',
    requires_admin: presetId === 'disable_fast_startup',
    can_proceed: true,
  };
}

export function createDemoPowerPreview(action: PowerAction, dryRun: boolean): PowerActionResponse {
  return {
    dry_run: dryRun,
    action,
    scheduled_in_ms: dryRun ? 0 : 2000,
    disconnect_warning:
      'The phone cannot reach the handheld again until you press its power button.',
  };
}

export function createDemoStreamingStatus(): StreamingStatusResponse {
  return {
    apps: [
      {
        app_id: 'moonlight',
        label: 'Moonlight PC Streaming',
        category: 'pc_streaming',
        installed: true,
        detail: 'Installed',
      },
      {
        app_id: 'chiaki_ng',
        label: 'chiaki-ng Console Remote Play',
        category: 'console_remote',
        installed: true,
        detail: 'Installed',
      },
      {
        app_id: 'xbox_app',
        label: 'Xbox App & Cloud Gaming',
        category: 'console_remote',
        installed: true,
        detail: 'Windows Xbox App detected',
      },
      {
        app_id: 'es_de',
        label: 'ES-DE Frontend (EmuDeck)',
        category: 'emulation',
        installed: true,
        detail: 'D:\\Emulation library linked',
      },
      {
        app_id: 'steam_bigpicture',
        label: 'Steam Big Picture Mode',
        category: 'launcher',
        installed: true,
        detail: 'Steam made for a controller',
      },
    ],
    gamepad_mode_reminder: 'If the controls do nothing in these apps, set Control Mode to Gamepad in Armoury Crate.',
  };
}

export function createDemoDoctorReport(): DoctorReport {
  const now = Date.now();
  return {
    generated_at: new Date(now).toISOString(),
    read_only: true,
    hardware_summary: {
      model: 'ASUS ROG Ally X (RC72LA)',
      bios_version: 'RC72LA.313',
      gpu_driver_version: '32.0.12011.7001',
      wifi_adapter: 'MediaTek Wi-Fi 6E MT7922 160MHz',
      os_build: 'Windows 11 Home 26100.2605',
    },
    storage_health: [
      {
        drive: 'C:',
        filesystem: 'NTFS',
        free_percent: 16.4,
        status: 'healthy',
        note: '312.00 GiB free on internal NVMe SSD',
      },
      {
        drive: 'D:',
        filesystem: 'exFAT',
        free_percent: 62.6,
        status: 'healthy',
        note: '298.00 GiB free on removable microSD',
      },
    ],
    security_checks: [
      {
        id: 'defender_realtime',
        label: 'Windows Security',
        passed: true,
        detail: 'Antivirus and real-time protection are active',
      },
      {
        id: 'private_firewall_scope',
        label: 'Home Network Only',
        passed: true,
        detail: 'Phones cannot connect on public Wi-Fi',
      },
      {
        id: 'spki_tls_pin',
        label: 'Secure Connection',
        passed: true,
        detail: 'Only phones you paired can connect',
      },
    ],
    warnings: [],
    audit_log: [
      {
        timestamp: new Date(now - 900_000).toISOString(),
        initiator: 'Mobile (Preview Phone)',
        action: 'saves.backup.preview',
        outcome: 'preview',
        summary: 'Checked the saves of 18 games (144.8 MiB)',
      },
      {
        timestamp: new Date(now - 7200_000).toISOString(),
        initiator: 'Ally Companion',
        action: 'presets.hibernate_on_power_button',
        outcome: 'ok',
        summary: 'Made the power button hibernate',
      },
    ],
  };
}

export function createDemoPairedClients(): PairedClient[] {
  const now = Date.now();
  return [
    {
      client_id: 'demo-client-self',
      client_name: 'This Phone (Preview)',
      platform: 'ios',
      paired_at: new Date(now - 86_400_000).toISOString(),
      last_seen_at: new Date(now).toISOString(),
      is_self: true,
    },
  ];
}

export function createDemoCompletedJob(jobId: string, type: string, summary: string): JobStatus {
  return {
    job_id: jobId,
    type,
    status: 'completed',
    progress_pct: 100,
    stage: 'Completed',
    message: summary,
  };
}

export function createDemoCapabilities(): CapabilitiesResponse {
  const nowIso = new Date().toISOString();
  const ordered = [
    {
      id: 'saves',
      title: 'Automated Save Backups',
      tool_label: 'Ludusavi',
      optional: true,
      state: 'ready' as const,
      auto_detected: true,
      enabled_by_preference: false,
      hidden: false,
      overview: 'Versioned PC and emulator save snapshots stored in your handheld Save Vault.',
      prerequisites: [
        {
          id: 'ludusavi_binary',
          label: 'Ludusavi CLI binary',
          ok: true,
          optional: false,
          detail: 'Detected Ludusavi on handheld.',
        },
      ],
      actions: [
        {
          id: 'install_ludusavi',
          label: 'Install Ludusavi & Initialize Save Vault',
          description: 'Installs mtkennerly.ludusavi via winget and initializes the Save Vault.',
          primary: true,
          params_schema: [],
        },
      ],
      walkthrough_steps: ['Run a save preview or snapshot before installing mods or traveling.'],
    },
    {
      id: 'mods',
      title: 'Game Modding & Optional Nexus Integration',
      tool_label: 'SMAPI / BepInEx / RED4ext / FOMOD',
      optional: true,
      state: 'ready' as const,
      auto_detected: true,
      enabled_by_preference: true,
      hidden: false,
      overview: 'Manage loaders, FOMOD archives, and rollback backups while anti-cheat games stay locked.',
      prerequisites: [
        {
          id: 'moddable_games',
          label: 'Moddable single-player or co-op games',
          ok: true,
          optional: false,
          detail: '2 moddable games discovered.',
        },
      ],
      actions: [
        {
          id: 'enable_mods_workspace',
          label: 'Enable Mods Workspace',
          description: 'Unlocks the multi-game mod workspace.',
          primary: true,
          params_schema: [],
        },
      ],
      walkthrough_steps: ['Pick a discovered title in the Mods tab to manage archives.'],
    },
  ];
  const capabilities = Object.fromEntries(ordered.map((item) => [item.id, item]));
  return {
    ok: true,
    checked_at: nowIso,
    capabilities,
    ordered,
    summary: {
      ready_count: ordered.length,
      needs_setup_count: 0,
      hidden_count: 0,
      auto_detected_count: ordered.length,
    },
  };
}

export function createDemoCapabilitySetupResult(
  capabilityId: string,
  actionId: string,
): CapabilitySetupResponse {
  const demoCaps = createDemoCapabilities();
  const base =
    demoCaps.capabilities[capabilityId] ??
    demoCaps.ordered[0];
  return {
    ok: true,
    capability_id: capabilityId,
    action_id: actionId,
    message: `Simulated ${actionId} for ${capabilityId} in Preview Mode.`,
    next_step: 'Pair a live handheld to apply setup actions.',
    updated_capability: base,
  };
}

export function createDemoBatteryDiagnostics(): BatteryDiagnosticsResponse {
  return {
    ok: true,
    collected_at: new Date().toISOString(),
    design_capacity_mwh: 80000,
    full_charge_capacity_mwh: 78400,
    health_pct: 98.0,
    wear_pct: 2.0,
    cycle_count: 24,
    estimated_charge_remaining: 84,
    battery_status_label: 'On battery',
    on_ac: false,
    battery_care_80_likely: false,
    calibration_note: '',
    bag_safety_status: 'protected',
    bag_safety_explanation:
      'The power button turns it fully off, and nothing can wake it on battery.',
    power_button_hibernate: true,
    rtcwake_dc_index: 0,
    rtcwake_dc_mode: 'disabled',
    wake_timers: [],
    has_windows_update_wake_timer: false,
    last_wake: {
      wake_history_count: 0,
      wake_source_count: 0,
      source_type: '',
      summary: 'Windows has no record of it waking by itself.',
    },
  };
}

export function createDemoRescueProcesses(): RescueProcessesResponse {
  return {
    ok: true,
    collected_at: new Date().toISOString(),
    processes: [
      {
        pid: 14820,
        process_name: 'Cyberpunk2077.exe',
        process_stem: 'cyberpunk2077',
        window_title: 'Cyberpunk 2077',
        responding: false,
        memory_mb: 6420.5,
        session_id: 1,
        is_known_game_or_launcher: true,
        exe_path: 'C:\\Program Files (x86)\\Steam\\steamapps\\common\\Cyberpunk 2077\\bin\\x64\\Cyberpunk2077.exe',
      },
    ],
    counts: {
      total: 1,
      unresponsive: 1,
      known_games_or_launchers: 1,
    },
  };
}

export function createDemoRescueCloseResult(
  pid: number,
  processName: string,
  force: boolean,
): RescueCloseResponse {
  return {
    ok: true,
    closed: true,
    already_exited: false,
    forced: force,
    graceful_attempted: !force,
    method: force ? 'forced' : 'graceful',
    pid,
    process_name: processName,
    completed_at: new Date().toISOString(),
  };
}

export function createDemoMediaList(
  kind: 'all' | 'screenshot' | 'clip' = 'all',
  limit = 60,
): MediaListResponse {
  const effLimit = Math.max(
    1,
    Math.min(1000, Math.trunc(Number.isFinite(limit) ? limit : 60)),
  );
  const allItems: MediaItem[] = [
    {
      media_id: 'med_0123456789abcdef0123',
      source: 'steam',
      source_label: 'Steam Screenshots',
      game_name: 'Stardew Valley',
      appid: '413150',
      title: 'Stardew Valley',
      filename: '20261221193000_1.png',
      kind: 'screenshot',
      extension: '.png',
      mime_type: 'image/png',
      size_bytes: Math.round(3.26 * MIB),
      captured_at: new Date().toISOString(),
    },
  ];
  const filtered = kind === 'all' ? allItems : allItems.filter((it) => it.kind === kind);
  const items = filtered.slice(0, effLimit);
  return {
    ok: true,
    kind,
    limit: effLimit,
    total_count: items.length,
    total_bytes: items.reduce((acc, it) => acc + it.size_bytes, 0),
    screenshot_count: items.filter((it) => it.kind === 'screenshot').length,
    clip_count: items.filter((it) => it.kind === 'clip').length,
    items,
  };
}

export function createDemoTravelReadiness(): TravelReadinessResponse {
  return {
    ok: true,
    overall_status: 'ready',
    score_passed: 6,
    score_total: 6,
    checked_at: new Date().toISOString(),
    checks: [
      {
        id: 'battery_charge',
        title: 'Battery',
        status: 'ready',
        detail: 'The battery is at 84%.',
        quick_fix_action: null,
      },
      {
        id: 'bag_safe_sleep_guard',
        title: 'Staying Asleep in a Bag',
        status: 'ready',
        detail: 'The power button turns it fully off, and nothing can wake it on battery.',
        quick_fix_action: null,
      },
      {
        id: 'storage_headroom',
        title: 'Free Space',
        status: 'ready',
        detail: 'C: has 312 GiB free. The memory card (D:) has 298 GiB free.',
        quick_fix_action: null,
      },
      {
        id: 'steam_offline_token',
        title: 'Steam Without Internet',
        status: 'ready',
        detail: 'Steam remembers your sign-in.',
        quick_fix_action: null,
      },
      {
        id: 'save_backup_freshness',
        title: 'Save Backup',
        status: 'ready',
        detail: 'Your last backup was today.',
        quick_fix_action: null,
      },
      {
        id: 'background_drain_guard',
        title: 'Running in the Background',
        status: 'ready',
        detail: 'No downloads or remote desktop are running.',
        quick_fix_action: null,
      },
    ],
  };
}
