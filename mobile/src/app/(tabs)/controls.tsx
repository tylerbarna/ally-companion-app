import React, { useEffect, useState } from 'react';
import * as FileSystem from 'expo-file-system';
import * as Sharing from 'expo-sharing';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import type {
  AllowlistedStreamingAppId,
  BatteryDiagnosticsResponse,
  PowerAction,
  PowerActionResponse,
  PresetApplyPreview,
  RescueProcessEntry,
  RescueProcessesResponse,
  TravelReadinessResponse,
} from '../../api/schemas';
import { PreviewConfirmSheet } from '../../components/PreviewConfirmSheet';
import { confirmWithBiometrics } from '../../security/biometrics';
import { useCompanionStore } from '../../store/companionStore';
import { useThemeColors } from '../../theme/palette';
import { formatLocalTimestamp } from '../../utils/time';

const POWER_LABELS: Record<PowerAction, string> = {
  hibernate: 'Hibernate',
  sleep: 'Sleep',
  restart: 'Restart',
};

export default function ControlsAndDiagnosticsScreen(): React.ReactElement {
  const colors = useThemeColors();
  const isDemoMode = useCompanionStore((s) => s.isDemoMode);
  const activeDeviceId = useCompanionStore((s) => s.activeDeviceId);
  const activeCredentials = useCompanionStore((s) => s.activeCredentials);
  const connectionState = useCompanionStore((s) => s.connectionState);
  const requireBiometrics = useCompanionStore((s) => s.requireBiometricsForMutations);
  const getClient = useCompanionStore((s) => s.getClient);
  const markAsleep = useCompanionStore((s) => s.markHandheldAsleepAfterPowerAction);
  const probeAndRefreshAll = useCompanionStore((s) => s.probeAndRefreshAll);
  const snapshots = useCompanionStore((s) => s.getActiveSnapshots());

  const presetsData = snapshots.presets;
  const streamingData = snapshots.streaming;
  const doctor = snapshots.doctor;

  const [powerPreview, setPowerPreview] = useState<PowerActionResponse | null>(null);
  const [presetPreview, setPresetPreview] = useState<PresetApplyPreview | null>(null);
  const [batteryDiag, setBatteryDiag] = useState<BatteryDiagnosticsResponse | null>(null);
  const [rescueData, setRescueData] = useState<RescueProcessesResponse | null>(null);
  const [rescueConfirmTarget, setRescueConfirmTarget] = useState<{
    entry: RescueProcessEntry;
    force: boolean;
  } | null>(null);
  const [travelReport, setTravelReport] = useState<TravelReadinessResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  useEffect(() => {
    setPowerPreview(null);
    setPresetPreview(null);
    setBatteryDiag(null);
    setRescueData(null);
    setRescueConfirmTarget(null);
    setTravelReport(null);
    setStatusMsg(null);
  }, [activeDeviceId, isDemoMode]);

  const isAsleep =
    connectionState === 'HANDHELD_ASLEEP' || connectionState === 'NETWORK_UNAVAILABLE';

  const handleOpenPowerPreview = async (action: PowerAction): Promise<void> => {
    setStatusMsg(null);
    try {
      const preview = await getClient().previewPowerAction(action);
      setPowerPreview(preview);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmPowerAction = async (): Promise<void> => {
    if (!powerPreview) return;
    setBusy(true);
    try {
      const bio = await confirmWithBiometrics({
        action: 'power_action',
        promptMessage: `${POWER_LABELS[powerPreview.action]} on the handheld`,
        userPreferenceEnabled: requireBiometrics,
        isPreviewDemoMode: isDemoMode,
        credentials: activeCredentials,
      });
      if (!bio.confirmed) {
        setBusy(false);
        return;
      }
      const res = await getClient().executePowerAction(
        powerPreview.action,
        bio.headers,
      );
      setPowerPreview(null);
      markAsleep();
      setStatusMsg(
        res.action === 'restart'
          ? 'The handheld is restarting. It can take a minute to come back.'
          : 'Done. To use the handheld again, press its power button.',
      );
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleOpenPresetPreview = async (presetId: string): Promise<void> => {
    setStatusMsg(null);
    try {
      const preview = await getClient().previewPresetApply(presetId);
      setPresetPreview(preview);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmPreset = async (): Promise<void> => {
    if (!presetPreview) return;
    setBusy(true);
    try {
      const bio = await confirmWithBiometrics({
        action: 'preset_apply',
        promptMessage: presetPreview.title,
        userPreferenceEnabled: requireBiometrics,
        isPreviewDemoMode: isDemoMode,
        credentials: activeCredentials,
      });
      if (!bio.confirmed) {
        setBusy(false);
        return;
      }
      const res = await getClient().executePresetApply(
        presetPreview.preset_id,
        bio.headers,
      );
      setPresetPreview(null);
      setStatusMsg(res.message);
      await probeAndRefreshAll();
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleLaunchStreamingApp = async (
    appId: AllowlistedStreamingAppId,
    label: string,
  ): Promise<void> => {
    setStatusMsg(null);
    try {
      await getClient().launchStreamingApp(appId);
      setStatusMsg(`Opened ${label} on the handheld.`);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err));
    }
  };

  const handleLoadBatteryDiagnostics = async (): Promise<void> => {
    setStatusMsg(null);
    try {
      const diag = await getClient().fetchBatteryDiagnostics();
      setBatteryDiag(diag);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err));
    }
  };

  const handleScanRescueProcesses = async (): Promise<void> => {
    setStatusMsg(null);
    try {
      const res = await getClient().fetchRescueProcesses();
      setRescueData(res);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmCloseHungProcess = async (): Promise<void> => {
    if (!rescueConfirmTarget) return;
    setBusy(true);
    try {
      const { entry, force } = rescueConfirmTarget;
      const bio = await confirmWithBiometrics({
        action: 'rescue_close',
        promptMessage: `Close ${entry.window_title || entry.process_name}`,
        userPreferenceEnabled: requireBiometrics,
        isPreviewDemoMode: isDemoMode,
        credentials: activeCredentials,
      });
      if (!bio.confirmed) {
        setBusy(false);
        return;
      }
      const res = await getClient().closeHungProcess(
        entry.pid,
        entry.process_name,
        bio.headers,
        force,
      );
      setRescueConfirmTarget(null);
      setStatusMsg(`Closed ${entry.window_title || res.process_name}.`);
      const refreshed = await getClient().fetchRescueProcesses();
      setRescueData(refreshed);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleRunTravelCheck = async (): Promise<void> => {
    setStatusMsg(null);
    try {
      const report = await getClient().fetchTravelReadiness();
      setTravelReport(report);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err));
    }
  };

  const handleExportSanitizedDiagnostics = async (): Promise<void> => {
    if (!doctor) return;
    const payload = JSON.stringify(
      {
        exported_at_local: formatLocalTimestamp(Date.now()),
        sanitized: true,
        read_only_doctor: doctor,
      },
      null,
      2,
    );
    if (isDemoMode) {
      setStatusMsg('This is Preview Mode, so there is nothing to share.');
      return;
    }
    try {
      const outPath = `${FileSystem.cacheDirectory ?? ''}ally_companion_doctor_sanitized.json`;
      await FileSystem.writeAsStringAsync(outPath, payload, {
        encoding: FileSystem.EncodingType.UTF8,
      });
      if (await Sharing.isAvailableAsync()) {
        await Sharing.shareAsync(outPath, {
          mimeType: 'application/json',
          dialogTitle: 'Share Diagnostics',
        });
      }
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <ScrollView
      style={[styles.screen, { backgroundColor: colors.background }]}
      contentContainerStyle={styles.content}
      testID="controls-screen"
    >
      {statusMsg ? (
        <View
          style={[
            styles.notice,
            { backgroundColor: colors.accentMuted, borderColor: colors.accent },
          ]}
        >
          <Text style={{ color: colors.textPrimary, fontSize: 13 }}>{statusMsg}</Text>
        </View>
      ) : null}

      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
      >
        <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
          Power
        </Text>
        <Text style={[styles.body, { color: colors.textSecondary }]}>
          Hibernate saves what you were doing and uses no battery in a bag. You need to press the power button to start it again.</Text>

        <View style={styles.rowBtns}>
          {(
            [
              ['hibernate', 'Hibernate'],
              ['sleep', 'Sleep'],
              ['restart', 'Restart'],
            ] as const
          ).map(([act, label]) => {
            const hasActiveLock = Boolean(snapshots.overview?.active_lock);
            const powerDisabled = isAsleep || hasActiveLock;
            return (
              <Pressable
                key={act}
                onPress={() => {
                  void handleOpenPowerPreview(act);
                }}
                disabled={powerDisabled}
                testID={`power-action-${act}`}
                style={[
                  styles.powerBtn,
                  {
                    backgroundColor: powerDisabled
                      ? colors.surfaceElevated
                      : act === 'hibernate'
                        ? colors.accent
                        : colors.surfaceElevated,
                    borderColor: colors.border,
                  },
                ]}
              >
                <Text
                  style={{
                    color: act === 'hibernate' && !powerDisabled ? colors.onAccent : powerDisabled ? colors.textSecondary : colors.textPrimary,
                    fontSize: 13,
                    fontWeight: '700',
                  }}
                >
                  {label}
                </Text>
              </Pressable>
            );
          })}
        </View>
      </View>

      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
        testID="rescue-hung-game-card"
      >
        <View style={styles.doctorHeader}>
          <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
            Unstick Frozen Game
          </Text>
          <Pressable
            onPress={() => {
              void handleScanRescueProcesses();
            }}
            disabled={isAsleep}
            testID="scan-rescue-processes-button"
            style={[styles.smallBtn, { borderColor: colors.accent }]}
          >
            <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '700' }}>
              Find Games
            </Text>
          </Pressable>
        </View>
        <Text style={[styles.body, { color: colors.textSecondary }]}>
          Choose the game that is stuck. Windows itself cannot be closed from here.
        </Text>

        {rescueData ? (
          rescueData.processes.length > 0 ? (
            rescueData.processes.map((proc) => (
              <View
                key={`${proc.pid}_${proc.process_stem}`}
                style={[styles.itemRow, { borderColor: colors.border }]}
                testID={`rescue-process-row-${proc.pid}`}
              >
                <View style={{ flex: 1, gap: 2 }}>
                  <Text style={{ color: colors.textPrimary, fontWeight: '700', fontSize: 13 }}>
                    {proc.window_title || proc.process_name}
                  </Text>
                  <Text
                    style={{
                      color: proc.responding ? colors.textSecondary : colors.danger,
                      fontSize: 12,
                      fontWeight: proc.responding ? '500' : '700',
                    }}
                  >
                    {proc.responding ? 'Running' : 'Not responding'} · {Math.round(proc.memory_mb)} MiB of memory
                  </Text>
                </View>
                <Pressable
                  onPress={() => setRescueConfirmTarget({ entry: proc, force: !proc.responding })}
                  disabled={isAsleep}
                  testID={`rescue-close-button-${proc.pid}`}
                  style={[styles.smallBtn, { borderColor: colors.danger }]}
                >
                  <Text style={{ color: colors.danger, fontSize: 12, fontWeight: '700' }}>
                    {proc.responding ? 'Close' : 'Force Close'}
                  </Text>
                </Pressable>
              </View>
            ))
          ) : (
            <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
              No games are running.
            </Text>
          )
        ) : null}
      </View>

      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
        testID="travel-readiness-card"
      >
        <View style={styles.doctorHeader}>
          <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
            Travel & Flight Check
          </Text>
          <Pressable
            onPress={() => {
              void handleRunTravelCheck();
            }}
            disabled={isAsleep}
            testID="run-travel-check-button"
            style={[styles.smallBtn, { borderColor: colors.accent }]}
          >
            <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '700' }}>
              Run Check
            </Text>
          </Pressable>
        </View>
        <Text style={[styles.body, { color: colors.textSecondary }]}>
          Checks the battery, sleep settings, free space, Steam offline login, latest save backup, and background activity. It changes nothing.
        </Text>

        {travelReport ? (
          <View style={{ gap: 8 }}>
            <Text style={{ color: colors.textPrimary, fontWeight: '700', fontSize: 13 }}>
              {travelReport.score_passed} of {travelReport.score_total} ready · Checked{' '}
              {formatLocalTimestamp(travelReport.checked_at)}
            </Text>
            {travelReport.checks.map((chk) => {
              const statusColor =
                chk.status === 'ready'
                  ? colors.success
                  : chk.status === 'advisory'
                    ? colors.warning
                    : colors.danger;
              const statusIcon = chk.status === 'ready' ? '✓ ' : chk.status === 'advisory' ? '! ' : '✕ ';
              return (
                <View key={chk.id} style={styles.checkRow}>
                  <Text style={{ color: statusColor, fontWeight: '700', fontSize: 13 }}>
                    {statusIcon}
                    {chk.title}
                  </Text>
                  <Text style={{ color: colors.textSecondary, fontSize: 12 }}>{chk.detail}</Text>
                </View>
              );
            })}
          </View>
        ) : null}
      </View>

      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
        testID="battery-health-wake-card"
      >
        <View style={styles.doctorHeader}>
          <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
            Battery & Sleep
          </Text>
          <Pressable
            onPress={() => {
              void handleLoadBatteryDiagnostics();
            }}
            disabled={isAsleep}
            testID="inspect-battery-diagnostics-button"
            style={[styles.smallBtn, { borderColor: colors.accent }]}
          >
            <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '700' }}>
              Check
            </Text>
          </Pressable>
        </View>
        <Text style={[styles.body, { color: colors.textSecondary }]}>
          How well the battery is holding up, and whether Windows can wake the handheld in a bag.
        </Text>

        {batteryDiag ? (
          <View
            style={[
              styles.kvBox,
              { backgroundColor: colors.surfaceElevated, borderColor: colors.border },
            ]}
          >
            <Text style={[styles.kvText, { color: colors.textPrimary }]}>
              Charge: {batteryDiag.estimated_charge_remaining ?? '--'}% ({batteryDiag.battery_status_label})
            </Text>
            <Text style={[styles.kvText, { color: colors.textPrimary }]}>
              Battery Health: {batteryDiag.health_pct != null ? `${batteryDiag.health_pct}%` : 'Unavailable'}
              {batteryDiag.full_charge_capacity_mwh != null && batteryDiag.design_capacity_mwh != null
                ? ` (${Math.round(batteryDiag.full_charge_capacity_mwh / 1000)} / ${Math.round(
                    batteryDiag.design_capacity_mwh / 1000,
                  )} Wh)`
                : ''}
            </Text>
            <Text style={[styles.kvText, { color: colors.textPrimary }]}>
              In a bag:{' '}
              {batteryDiag.bag_safety_status === 'protected'
                ? 'Stays asleep'
                : batteryDiag.bag_safety_status === 'wake_timers_active'
                  ? 'Windows may wake it'
                  : batteryDiag.bag_safety_status === 'modern_standby_risk'
                    ? 'Sleep may use battery'
                    : 'Needs Attention'}
            </Text>
            <Text style={[styles.kvText, { color: colors.textSecondary }]}>
              {batteryDiag.bag_safety_explanation}
            </Text>
            <Text style={[styles.kvText, { color: colors.textSecondary }]}>
              Last woke: {batteryDiag.last_wake.summary} · {formatLocalTimestamp(batteryDiag.collected_at)}
            </Text>
          </View>
        ) : null}

        <Pressable
          onPress={() => {
            void handleOpenPresetPreview('bag_safe_wake_guard');
          }}
          disabled={isAsleep}
          testID="preview-bag-safe-wake-guard-button"
          style={[styles.smallBtn, { borderColor: colors.accent, alignSelf: 'flex-start' }]}
        >
          <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '700' }}>
            Stop It Waking in a Bag
          </Text>
        </Pressable>
      </View>

      {presetsData ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
        >
          <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
            Power Settings
          </Text>
          {presetsData.presets.length === 0 ? (
            <Text style={{ color: colors.textSecondary, fontSize: 13 }}>
              These settings could not be read. Pull down on the Overview page to try again.
            </Text>
          ) : null}
          {presetsData.presets.map((preset) => (
            <View
              key={preset.id}
              style={[styles.itemRow, { borderColor: colors.border }]}
              testID={`preset-card-${preset.id}`}
            >
              <View style={{ flex: 1, gap: 3 }}>
                <Text style={{ color: colors.textPrimary, fontWeight: '700', fontSize: 14 }}>
                  {preset.title}
                </Text>
                <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                  {preset.summary}
                </Text>
                <Text
                  style={{
                    color: preset.currently_applied ? colors.success : colors.textSecondary,
                    fontSize: 12,
                    fontWeight: '600',
                  }}
                >
                  {preset.currently_applied ? 'On' : 'Off'}
                  {preset.requires_admin ? ' · Needs administrator permission' : ''}
                </Text>
              </View>

              <Pressable
                onPress={() => {
                  void handleOpenPresetPreview(preset.id);
                }}
                disabled={isAsleep}
                style={[styles.smallBtn, { borderColor: colors.accent }]}
              >
                <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '700' }}>
                  Change
                </Text>
              </Pressable>
            </View>
          ))}
        </View>
      ) : null}

      {streamingData ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
        >
          <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
            Open an App on the Handheld
          </Text>
          <View
            style={[
              styles.reminderPill,
              { backgroundColor: colors.surfaceElevated, borderColor: colors.border },
            ]}
          >
            <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
              {streamingData.gamepad_mode_reminder}
            </Text>
          </View>

          {streamingData.apps.map((app) => (
            <View
              key={app.app_id}
              style={[styles.itemRow, { borderColor: colors.border }]}
            >
              <View style={{ flex: 1 }}>
                <Text style={{ color: colors.textPrimary, fontWeight: '700', fontSize: 13 }}>
                  {app.label}
                </Text>
                <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                  {app.detail}
                </Text>
              </View>
              {app.installed ? (
                <Pressable
                  onPress={() => {
                    void handleLaunchStreamingApp(app.app_id, app.label);
                  }}
                  disabled={isAsleep}
                  style={[styles.smallBtn, { borderColor: colors.accent }]}
                >
                  <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '700' }}>
                    Open
                  </Text>
                </Pressable>
              ) : (
                <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                  Not installed
                </Text>
              )}
            </View>
          ))}
        </View>
      ) : null}

      {doctor ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
          testID="doctor-diagnostics-card"
        >
          <View style={styles.doctorHeader}>
            <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
              Hardware and Windows
            </Text>
            <Text style={[styles.readOnlyBadge, { color: colors.accent }]}>
              View only
            </Text>
          </View>
          <Text style={[styles.body, { color: colors.textSecondary }]}>
            For information only. Nothing here changes your handheld.
          </Text>

          <View
            style={[
              styles.kvBox,
              { backgroundColor: colors.surfaceElevated, borderColor: colors.border },
            ]}
          >
            <Text style={[styles.kvText, { color: colors.textPrimary }]}>
              Model: {doctor.hardware_summary.model}
            </Text>
            <Text style={[styles.kvText, { color: colors.textPrimary }]}>
              BIOS: {doctor.hardware_summary.bios_version}
            </Text>
            <Text style={[styles.kvText, { color: colors.textPrimary }]}>
              Graphics Driver: {doctor.hardware_summary.gpu_driver_version}
            </Text>
            <Text style={[styles.kvText, { color: colors.textPrimary }]}>
              Wi-Fi Adapter: {doctor.hardware_summary.wifi_adapter}
            </Text>
            <Text style={[styles.kvText, { color: colors.textPrimary }]}>
              Windows: {doctor.hardware_summary.os_build}
            </Text>
          </View>

          {doctor.security_checks.map((chk) => (
            <View key={chk.id} style={styles.checkRow}>
              <Text
                style={{
                  color: chk.passed ? colors.success : colors.danger,
                  fontWeight: '700',
                  fontSize: 13,
                }}
              >
                {chk.passed ? '✓ ' : '✕ '}
                {chk.label}
              </Text>
              <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                {chk.detail}
              </Text>
            </View>
          ))}

          <Text style={[styles.subHeading, { color: colors.textPrimary }]}>
            Recent Activity
          </Text>
          {doctor.audit_log.map((entry, idx) => (
            <View
              key={`${idx}_${entry.timestamp}`}
              style={[styles.auditRow, { borderColor: colors.border }]}
            >
              <Text style={{ color: colors.textPrimary, fontWeight: '600', fontSize: 12 }}>
                {entry.action} · {entry.initiator}
              </Text>
              <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                {entry.summary}
              </Text>
              <Text style={{ color: colors.textSecondary, fontSize: 11 }}>
                {formatLocalTimestamp(entry.timestamp)}
              </Text>
            </View>
          ))}

          <Pressable
            onPress={() => {
              void handleExportSanitizedDiagnostics();
            }}
            testID="export-sanitized-diagnostics-button"
            style={[styles.exportBtn, { backgroundColor: colors.accent }]}
          >
            <Text style={{ color: colors.onAccent, fontWeight: '700', fontSize: 13 }}>
              Share Diagnostics
            </Text>
          </Pressable>
        </View>
      ) : null}

      {powerPreview ? (
        <PreviewConfirmSheet
          visible
          title={`${POWER_LABELS[powerPreview.action]}?`}
          subtitle={powerPreview.disconnect_warning}
          blockingReason={
            powerPreview.can_proceed === false
              ? powerPreview.active_lock
                ? 'The handheld is busy with another task. Try again when it is done.'
                : powerPreview.disconnect_warning
              : null
          }
          confirmLabel={POWER_LABELS[powerPreview.action]}
          destructive={powerPreview.action === 'restart'}
          busy={busy}
          onCancel={() => setPowerPreview(null)}
          onConfirm={() => {
            void handleConfirmPowerAction();
          }}
        />
      ) : null}

      {presetPreview ? (
        <PreviewConfirmSheet
          visible
          title={presetPreview.title}
          checklistSteps={presetPreview.changes_summary}
          rollbackNote={presetPreview.rollback_note}
          blockingReason={
            !presetPreview.can_proceed
              ? 'This setting needs administrator permission, which Ally Companion does not have on this handheld.'
              : null
          }
          confirmLabel="Change Setting"
          busy={busy}
          onCancel={() => setPresetPreview(null)}
          onConfirm={() => {
            void handleConfirmPreset();
          }}
        />
      ) : null}

      {rescueConfirmTarget ? (
        <PreviewConfirmSheet
          visible
          title={`Close ${rescueConfirmTarget.entry.window_title || rescueConfirmTarget.entry.process_name}`}
          subtitle="Anything you have not saved in this game may be lost."
          details={[
            {
              label: 'Program',
              value: rescueConfirmTarget.entry.process_name,
            },
            {
              label: 'How',
              value: rescueConfirmTarget.force
                ? 'Stops it at once, because it is not responding'
                : 'Asks it to close, and stops it if it does not',
            },
          ]}
          confirmLabel={rescueConfirmTarget.force ? 'Force Close' : 'Close'}
          destructive
          busy={busy}
          onCancel={() => setRescueConfirmTarget(null)}
          onConfirm={() => {
            void handleConfirmCloseHungProcess();
          }}
        />
      ) : null}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  content: {
    padding: 16,
    gap: 14,
  },
  notice: {
    borderWidth: 1,
    borderRadius: 12,
    padding: 12,
  },
  card: {
    borderWidth: 1,
    borderRadius: 16,
    padding: 16,
    gap: 10,
  },
  cardTitle: {
    fontSize: 16,
    fontWeight: '700',
  },
  subHeading: {
    fontSize: 14,
    fontWeight: '700',
    paddingTop: 4,
  },
  body: {
    fontSize: 13,
    lineHeight: 18,
  },
  rowBtns: {
    flexDirection: 'row',
    gap: 8,
    paddingTop: 4,
  },
  powerBtn: {
    flex: 1,
    paddingVertical: 11,
    borderRadius: 11,
    borderWidth: 1,
    alignItems: 'center',
  },
  itemRow: {
    flexDirection: 'row',
    alignItems: 'center',
    borderTopWidth: 1,
    paddingTop: 10,
    gap: 10,
  },
  smallBtn: {
    paddingHorizontal: 12,
    paddingVertical: 7,
    borderRadius: 8,
    borderWidth: 1,
  },
  reminderPill: {
    borderWidth: 1,
    borderRadius: 10,
    padding: 10,
  },
  doctorHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
  },
  readOnlyBadge: {
    fontSize: 12,
    fontWeight: '700',
  },
  kvBox: {
    borderWidth: 1,
    borderRadius: 12,
    padding: 12,
    gap: 4,
  },
  kvText: {
    fontSize: 12,
  },
  checkRow: {
    gap: 2,
  },
  auditRow: {
    borderTopWidth: 1,
    paddingTop: 8,
    gap: 2,
  },
  exportBtn: {
    paddingVertical: 12,
    borderRadius: 12,
    alignItems: 'center',
    marginTop: 4,
  },
});
