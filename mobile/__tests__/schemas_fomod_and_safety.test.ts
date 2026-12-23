import * as fs from 'node:fs';
import * as path from 'node:path';
import {
  BatteryDiagnosticsResponseSchema,
  CapabilitiesResponseSchema,
  CapabilitySetupResponseSchema,
  DoctorReportSchema,
  MediaListResponseSchema,
  OrphanedCacheCleanupResponseSchema,
  RescueCloseResponseSchema,
  RescueProcessesResponseSchema,
  SdNtfsMigratePreviewSchema,
  TravelReadinessResponseSchema,
  type FomodStep,
} from '../src/api/schemas';
import {
  createDemoBatteryDiagnostics,
  createDemoCapabilities,
  createDemoCapabilitySetupResult,
  createDemoMediaList,
  createDemoRescueCloseResult,
  createDemoRescueProcesses,
  createDemoTravelReadiness,
} from '../src/api/demoFixtures';
import {
  buildDefaultFomodSelections,
  validateFomodStepSelections,
} from '../src/components/FomodWizardModal';
import {
  confirmWithBiometrics,
  isBiometricAlwaysRequired,
} from '../src/security/biometrics';
import { useCompanionStore } from '../src/store/companionStore';
import { formatLocalTimestamp } from '../src/utils/time';
import { __configureLocalAuthMock } from './mocks/expoLocalAuthMock';

describe('Schemas, FOMOD wizard validation, biometrics, store, and repository PII/safety guardrails', () => {
  it('validates Safe microSD NTFS migration, shader cache cleaner, and read-only Doctor schemas', () => {
    const migratePreview = SdNtfsMigratePreviewSchema.parse({
      dry_run: true,
      drive: 'D:',
      current_filesystem: 'exFAT',
      target_filesystem: 'NTFS',
      detected_file_count: 120,
      detected_used_bytes: 1024 ** 3,
      staging_location: 'C:\\Users\\Player\\AllyCompanion\\SdMigrationStaging',
      staging_free_bytes: 50 * 1024 ** 3,
      buffer_bytes_required: 2 * 1024 ** 3,
      blocking_processes: [],
      requires_admin: true,
      is_admin_available: true,
      workflow_steps: ['Back up files', 'Verify parity', 'Format NTFS', 'Restore'],
      warnings: ['Keep connected to AC power'],
      can_proceed: true,
    });
    expect(migratePreview.target_filesystem).toBe('NTFS');

    const cleaner = OrphanedCacheCleanupResponseSchema.parse({
      dry_run: true,
      total_files: 14,
      total_reclaimable_bytes: 512 * 1024 ** 2,
      items: [
        {
          kind: 'steam_shadercache',
          appid: '1091500',
          path: 'C:\\Program Files (x86)\\Steam\\steamapps\\shadercache\\1091500',
          file_count: 14,
          size_bytes: 512 * 1024 ** 2,
        },
      ],
      skipped_protected_note: 'GPU driver caches untouched',
    });
    expect(cleaner.items[0]?.kind).toBe('steam_shadercache');

    // Doctor schema enforces read_only === true literal
    expect(() =>
      DoctorReportSchema.parse({
        generated_at: new Date().toISOString(),
        read_only: false,
        hardware_summary: {
          model: 'ROG Ally X',
          bios_version: '313',
          gpu_driver_version: '32.0',
          wifi_adapter: 'MT7922',
          os_build: '26100',
        },
        storage_health: [],
        security_checks: [],
        warnings: [],
        audit_log: [],
      }),
    ).toThrow();
  });

  it('validates FOMOD wizard selection rules across SelectExactlyOne, SelectAtLeastOne, SelectAtMostOne, and SelectAll', () => {
    const step: FomodStep = {
      id: 'step1',
      name: 'Core Choices',
      groups: [
        {
          id: 'g_exact',
          name: 'Preset',
          type: 'SelectExactlyOne',
          options: [
            { id: 'o1', name: '1080p', description: 'Balanced', recommended: true },
            { id: 'o2', name: '720p', description: 'Battery' },
          ],
        },
        {
          id: 'g_atleast',
          name: 'Modules',
          type: 'SelectAtLeastOne',
          options: [{ id: 'm1', name: 'UI Icons', description: 'Controller icons' }],
        },
        {
          id: 'g_all',
          name: 'Required Core',
          type: 'SelectAll',
          options: [
            { id: 'r1', name: 'Core A', description: 'Required' },
            { id: 'r2', name: 'Core B', description: 'Required' },
          ],
        },
      ],
    };

    const defaults = buildDefaultFomodSelections([step]);
    expect(defaults.g_exact).toEqual(['o1']);
    expect(defaults.g_atleast).toEqual(['m1']);
    expect(defaults.g_all).toEqual(['r1', 'r2']);
    expect(validateFomodStepSelections(step, defaults)).toBeNull();

    expect(
      validateFomodStepSelections(step, { ...defaults, g_exact: [] }),
    ).toContain('Choose exactly one');
    expect(
      validateFomodStepSelections(step, { ...defaults, g_atleast: [] }),
    ).toContain('Choose at least one');
    expect(
      validateFomodStepSelections(step, { ...defaults, g_all: ['r1'] }),
    ).toContain('All required options');
  });

  it('enforces biometric confirmation header X-Ally-User-Confirmed only when authentication succeeds', async () => {
    expect(isBiometricAlwaysRequired('sd_ntfs_migrate')).toBe(true);
    expect(isBiometricAlwaysRequired('unpair_self')).toBe(true);

    __configureLocalAuthMock({ hasHardware: true, isEnrolled: true, nextSuccess: false });
    const denied = await confirmWithBiometrics({
      action: 'sd_ntfs_migrate',
      promptMessage: 'Confirm microSD NTFS format',
      userPreferenceEnabled: false, // Cannot bypass mandatory actions
    });
    expect(denied.confirmed).toBe(false);
    expect(denied.headers['X-Ally-User-Confirmed']).toBeUndefined();

    __configureLocalAuthMock({ hasHardware: true, isEnrolled: true, nextSuccess: true });
    const approved = await confirmWithBiometrics({
      action: 'sd_ntfs_migrate',
      promptMessage: 'Confirm microSD NTFS format',
    });
    expect(approved.confirmed).toBe(true);
    expect(approved.headers['X-Ally-User-Confirmed']).toBe('true');
  });

  it('loads Preview Mode inventory into companionStore and formats local timestamps cleanly', async () => {
    await useCompanionStore.getState().enterDemoMode();
    const state = useCompanionStore.getState();
    expect(state.isDemoMode).toBe(true);
    expect(state.connectionState).toBe('PREVIEW_DEMO');

    const snaps = state.getActiveSnapshots();
    expect(snaps.overview?.hardware.friendly_name).toContain('ROG Ally X');
    expect(snaps.games?.length).toBeGreaterThanOrEqual(4);
    expect(snaps.doctor?.read_only).toBe(true);

    const formatted = formatLocalTimestamp(Date.now());
    expect(formatted.length).toBeGreaterThan(12);
    useCompanionStore.getState().exitDemoMode();
  });

  it('preserves can_proceed and active_lock on PowerActionResponseSchema and wires ModsScreen unique staging uploads', () => {
    const { PowerActionResponseSchema } = require('../src/api/schemas');
    const lockedParsed = PowerActionResponseSchema.parse({
      dry_run: true,
      action: 'hibernate',
      scheduled_in_ms: 2000,
      disconnect_warning: 'Cannot hibernate while storage.migrate_sd_ntfs is active.',
      can_proceed: false,
      active_lock: {
        operation: 'storage.migrate_sd_ntfs',
        holder: 'desktop_web',
        job_id: '',
        started_at: '2026-12-22T04:00:00-06:00',
      },
    });
    expect(lockedParsed.can_proceed).toBe(false);
    expect(lockedParsed.active_lock).toEqual({
      operation: 'storage.migrate_sd_ntfs',
      holder: 'desktop_web',
      job_id: '',
      started_at: '2026-12-22T04:00:00-06:00',
    });

    const unlockedParsed = PowerActionResponseSchema.parse({
      dry_run: true,
      action: 'sleep',
      scheduled_in_ms: 2000,
      disconnect_warning: 'Putting the handheld to sleep will disconnect Wi-Fi.',
      can_proceed: true,
      active_lock: null,
    });
    expect(unlockedParsed.can_proceed).toBe(true);
    expect(unlockedParsed.active_lock).toBeNull();

    const modsTsx = fs.readFileSync(
      path.resolve(__dirname, '..', 'src', 'app', '(tabs)', 'mods.tsx'),
      'utf8',
    );
    expect(modsTsx).toContain('mod_uploads/');
    expect(modsTsx).toContain('generateNonceHex');

    const controlsTsx = fs.readFileSync(
      path.resolve(__dirname, '..', 'src', 'app', '(tabs)', 'controls.tsx'),
      'utf8',
    );
    expect(controlsTsx).toContain('powerPreview.can_proceed === false');
    expect(controlsTsx).toContain('Unstick Frozen Game');
    expect(controlsTsx).toContain('Travel & Flight Check');
    expect(controlsTsx).toContain('Battery & Sleep');
    expect(controlsTsx).toContain('Needs Attention');
  });

  it('validates Wave A-C capabilities, battery, hung game rescue, media, and travel schemas and biometric rescue confirmation', async () => {
    const caps = CapabilitiesResponseSchema.parse(createDemoCapabilities());
    expect(caps.summary.ready_count).toBeGreaterThanOrEqual(2);

    const setupRes = CapabilitySetupResponseSchema.parse(
      createDemoCapabilitySetupResult('mods', 'enable_mods_workspace'),
    );
    expect(setupRes.capability_id).toBe('mods');

    const batt = BatteryDiagnosticsResponseSchema.parse(createDemoBatteryDiagnostics());
    expect(batt.bag_safety_status).toBe('protected');

    const unhardenedBatt = BatteryDiagnosticsResponseSchema.parse({
      ...createDemoBatteryDiagnostics(),
      bag_safety_status: 'attention',
      bag_safety_explanation:
        'Power button defaults to Modern Standby Sleep and battery wake timers are enabled.',
      power_button_hibernate: false,
      rtcwake_dc_index: 2,
      rtcwake_dc_mode: 'important_only',
      has_windows_update_wake_timer: true,
      wake_timers: [
        {
          owner_type: 'SERVICE',
          owner: '\\Device\\HarddiskVolume3\\Windows\\System32\\svchost.exe (SystemEventsBroker)',
          expires_raw: '03:15:00 on 2026-12-23',
          reason: 'Windows will execute NT TASK\\Microsoft\\Windows\\UpdateOrchestrator\\Schedule Wake To Work',
          is_windows_update: true,
        },
      ],
    });
    expect(unhardenedBatt.bag_safety_status).toBe('attention');
    expect(unhardenedBatt.has_windows_update_wake_timer).toBe(true);

    const rescueProcs = RescueProcessesResponseSchema.parse(createDemoRescueProcesses());
    expect(rescueProcs.processes[0]?.responding).toBe(false);

    const rescueClosed = RescueCloseResponseSchema.parse(
      createDemoRescueCloseResult(14820, 'Cyberpunk2077.exe', true),
    );
    expect(rescueClosed.closed).toBe(true);

    const media = MediaListResponseSchema.parse(createDemoMediaList('screenshot', 12));
    expect(media.screenshot_count).toBe(1);
    expect(media.limit).toBe(12);

    const travel = TravelReadinessResponseSchema.parse(createDemoTravelReadiness());
    expect(travel.checks.length).toBe(6);

    __configureLocalAuthMock({ hasHardware: true, isEnrolled: true, nextSuccess: true });
    const bioRescue = await confirmWithBiometrics({
      action: 'rescue_close',
      promptMessage: 'Close hung application',
      userPreferenceEnabled: true,
    });
    expect(bioRescue.confirmed).toBe(true);
    expect(bioRescue.headers['X-Ally-User-Confirmed']).toBe('true');
  });

  it('contains zero banned copy phrases and zero driver/BIOS/VRAM mutation endpoints across all mobile files', () => {
    const mobileRoot = path.resolve(__dirname, '..');
    const skipDirs = new Set(['node_modules', '.expo', 'dist', 'coverage', '.git']);

    const bannedPhrases: string[] = [
      ['non', 'technical'].join('-'),
      ['non', 'technical'].join(''),
      ['not', 'knowledgeable', 'about', 'tech'].join(' '),
      ['for', 'beginners'].join(' '),
      ['lay', 'people'].join(''),
      ['lay', 'person'].join(''),
    ];

    const walk = (dir: string): string[] => {
      const results: string[] = [];
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        if (skipDirs.has(entry.name)) continue;
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          results.push(...walk(full));
        } else if (entry.isFile()) {
          results.push(full);
        }
      }
      return results;
    };

    const allFiles = walk(mobileRoot);
    expect(allFiles.length).toBeGreaterThan(25);

    for (const filePath of allFiles) {
      const content = fs.readFileSync(filePath, 'utf8');
      const rel = path.relative(mobileRoot, filePath);

      if (!filePath.endsWith('package-lock.json')) {
        const lower = content.toLowerCase();
        for (const phrase of bannedPhrases) {
          if (lower.includes(phrase)) {
            throw new Error(`Banned copy phrase "${phrase}" found in ${rel}`);
          }
        }
        // Verify zero driver/BIOS/VRAM mutation endpoints exist anywhere
        expect(lower).not.toContain(['', 'api', 'v1', 'bios', ''].join('/'));
        expect(lower).not.toContain(['', 'api', 'v1', 'drivers', 'install'].join('/'));
        expect(lower).not.toContain(['', 'api', 'v1', 'vram', ''].join('/'));
      }
    }
  });
});
