import React, { useState } from 'react';
import * as FileSystem from 'expo-file-system';
import * as Sharing from 'expo-sharing';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { EndpointResolver } from '../../api/endpointResolver';
import type {
  SaveBackupPreview,
  SaveRestorePreview,
  SaveSnapshot,
} from '../../api/schemas';
import { buildSafeFileUri, downloadFileResumable } from '../../api/transfers';
import { JobCards } from '../../components/JobCards';
import { PreviewConfirmSheet } from '../../components/PreviewConfirmSheet';
import { confirmWithBiometrics } from '../../security/biometrics';
import { useCompanionStore } from '../../store/companionStore';
import { useThemeColors } from '../../theme/palette';
import { saveTitle } from '../../utils/names';
import { formatLocalTimestamp, formatMiB } from '../../utils/time';

const saveDownloadResolver = new EndpointResolver();

export default function SavesScreen(): React.ReactElement {
  const colors = useThemeColors();
  const isDemoMode = useCompanionStore((s) => s.isDemoMode);
  const connectionState = useCompanionStore((s) => s.connectionState);
  const requireBiometrics = useCompanionStore((s) => s.requireBiometricsForMutations);
  const profiles = useCompanionStore((s) => s.profiles);
  const activeDeviceId = useCompanionStore((s) => s.activeDeviceId);
  const activeCredentials = useCompanionStore((s) => s.activeCredentials);
  const upsertTransferSnapshot = useCompanionStore((s) => s.upsertTransferSnapshot);
  const getClient = useCompanionStore((s) => s.getClient);
  const followStartedJob = useCompanionStore((s) => s.followStartedJob);
  const snapshots = useCompanionStore((s) => s.getActiveSnapshots());

  const [backupPreview, setBackupPreview] = useState<SaveBackupPreview | null>(null);
  const [restorePreview, setRestorePreview] = useState<SaveRestorePreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [looking, setLooking] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const isAsleep =
    connectionState === 'HANDHELD_ASLEEP' || connectionState === 'NETWORK_UNAVAILABLE';
  const list = snapshots.saveSnapshots ?? [];

  const handleOpenBackupPreview = async (): Promise<void> => {
    setMessage('Looking through your saves. This can take a minute.');
    setLooking(true);
    try {
      const preview = await getClient().previewSaveBackup();
      setMessage(null);
      setBackupPreview(preview);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : String(err));
    } finally {
      setLooking(false);
    }
  };

  const handleConfirmBackup = async (): Promise<void> => {
    setBusy(true);
    try {
      const job = await getClient().executeSaveBackup();
      setBackupPreview(null);
      void followStartedJob(job.job_id, 'Backing up your saves', 'Your saves are backed up.');
    } catch (err) {
      setMessage(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleOpenRestorePreview = async (snap: SaveSnapshot): Promise<void> => {
    setMessage(null);
    try {
      const preview = await getClient().previewSaveRestore(snap.snapshot_id);
      setRestorePreview(preview);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmRestore = async (): Promise<void> => {
    if (!restorePreview) return;
    setBusy(true);
    try {
      const bio = await confirmWithBiometrics({
        action: 'save_restore',
        promptMessage: `Restore the saves from ${formatLocalTimestamp(restorePreview.snapshot_created_at)}`,
        userPreferenceEnabled: requireBiometrics,
        isPreviewDemoMode: isDemoMode,
        credentials: activeCredentials,
      });
      if (!bio.confirmed) {
        setBusy(false);
        return;
      }
      const job = await getClient().executeSaveRestore(
        restorePreview.snapshot_id,
        bio.headers,
      );
      setRestorePreview(null);
      void followStartedJob(
        job.job_id,
        'Restoring your saves',
        'Your saves are restored. The ones you had before are kept as their own backup in the list.',
      );
    } catch (err) {
      setMessage(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleDownloadSnapshot = async (snap: SaveSnapshot): Promise<void> => {
    setMessage(null);
    if (isDemoMode) {
      setMessage(
        `Downloaded the backup from ${formatLocalTimestamp(snap.created_at)}. This is Preview Mode, so nothing was really downloaded.`,
      );
      return;
    }
    const activeProfile = profiles.find((p) => p.deviceId === activeDeviceId);
    if (!activeProfile || !activeCredentials) return;

    try {
      const destUri = buildSafeFileUri(FileSystem.cacheDirectory ?? '', snap.archive_rel_path);
      await downloadFileResumable({
        root: 'save_backups',
        relPath: snap.archive_rel_path,
        expectedTotalBytes: snap.sha256 ? snap.size_bytes : undefined,
        expectedSha256Hex: snap.sha256 || undefined,
        destinationUri: destUri,
        candidates: activeProfile.endpoints,
        resolver: saveDownloadResolver,
        credentials: activeCredentials,
        onProgress: upsertTransferSnapshot,
      });
      if (await Sharing.isAvailableAsync()) {
        await Sharing.shareAsync(destUri);
      }
    } catch (err) {
      setMessage(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <ScrollView
      style={[styles.screen, { backgroundColor: colors.background }]}
      contentContainerStyle={styles.content}
      testID="saves-screen"
    >
      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
      >
        <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
          Back Up Your Saves
        </Text>
        <Text style={[styles.body, { color: colors.textSecondary }]}>
          Backups are kept on the handheld, in{' '}
          {snapshots.overview?.environment.backup_root ?? 'D:\\AllyCompanion'}\\Saves
        </Text>

        <Pressable
          onPress={() => {
            void handleOpenBackupPreview();
          }}
          disabled={isAsleep || looking}
          testID="preview-save-backup-button"
          style={[
            styles.primaryBtn,
            { backgroundColor: isAsleep || looking ? colors.surfaceElevated : colors.accent },
          ]}
        >
          <Text style={[styles.primaryBtnText, { color: isAsleep || looking ? colors.textSecondary : colors.onAccent }]}>
            {isAsleep ? 'Wake Handheld to Back Up Saves' : looking ? 'Looking...' : 'Back Up Saves'}
          </Text>
        </Pressable>
      </View>

      <JobCards />

      {message ? (
        <View
          style={[
            styles.notice,
            { backgroundColor: colors.accentMuted, borderColor: colors.accent },
          ]}
        >
          <Text style={{ color: colors.textPrimary, fontSize: 13 }}>{message}</Text>
        </View>
      ) : null}

      <Text style={[styles.sectionHeading, { color: colors.textPrimary }]}>
        Your Backups ({list.length})
      </Text>

      {list.map((snap) => (
        <View
          key={snap.snapshot_id}
          style={[
            styles.card,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
          testID={`snapshot-card-${snap.snapshot_id}`}
        >
          <Text style={[styles.snapTitle, { color: colors.textPrimary }]}>
            {formatLocalTimestamp(snap.created_at)}
          </Text>
          <Text style={[styles.body, { color: colors.textSecondary }]}>
            {snap.game_count} games · {formatMiB(snap.size_bytes)}
          </Text>

          <View style={styles.rowBtns}>
            <Pressable
              onPress={() => {
                void handleDownloadSnapshot(snap);
              }}
              disabled={isAsleep}
              style={[
                styles.secondaryBtn,
                { borderColor: colors.accent, opacity: isAsleep ? 0.5 : 1 },
              ]}
            >
              <Text style={{ color: colors.accent, fontWeight: '700', fontSize: 13 }}>
                Download .zip
              </Text>
            </Pressable>

            <Pressable
              onPress={() => {
                void handleOpenRestorePreview(snap);
              }}
              disabled={isAsleep}
              style={[
                styles.secondaryBtn,
                { borderColor: colors.warning, opacity: isAsleep ? 0.5 : 1 },
              ]}
            >
              <Text style={{ color: colors.warning, fontWeight: '700', fontSize: 13 }}>
                Restore
              </Text>
            </Pressable>
          </View>
        </View>
      ))}

      {backupPreview ? (
        <PreviewConfirmSheet
          visible
          title="Back Up Your Saves"
          details={[
            { label: 'Goes To', value: backupPreview.target_dir },
            { label: 'Games Found', value: `${backupPreview.detected_games.length}` },
            ...(backupPreview.left_out_games.length > 0
              ? [
                  {
                    label: 'Left Out',
                    value: `${backupPreview.left_out_games.length}, because you unticked them on the Saves page in Ally Companion`,
                  },
                ]
              : []),
            { label: 'Files', value: String(backupPreview.total_files) },
            { label: 'Size', value: formatMiB(backupPreview.estimated_bytes) },
          ]}
          checklistTitle="Games"
          checklistSteps={backupPreview.detected_games.map(saveTitle)}
          blockingReason={
            backupPreview.detected_games.length > 0
              ? null
              : backupPreview.left_out_games.length > 0
                ? 'Every game is unticked. Tick games on the Saves page in Ally Companion on your computer or handheld.'
                : 'No saves were found.'
          }
          requiresBiometricBadge={false}
          confirmLabel="Back Up Now"
          busy={busy}
          onCancel={() => setBackupPreview(null)}
          onConfirm={() => {
            void handleConfirmBackup();
          }}
        />
      ) : null}

      {restorePreview ? (
        <PreviewConfirmSheet
          visible
          title="Restore These Saves"
          subtitle="Your current saves are copied first, so you can go back."
          details={[
            {
              label: 'Backed Up',
              value: formatLocalTimestamp(restorePreview.snapshot_created_at),
            },
            {
              label: 'Games',
              value: restorePreview.games_to_restore.map(saveTitle).join(', '),
            },
            { label: 'Size', value: formatMiB(restorePreview.total_bytes) },
          ]}
          blockingReason={
            restorePreview.running_game_conflicts.length > 0
              ? `Close these games first: ${restorePreview.running_game_conflicts.join(', ')}`
              : null
          }
          rollbackNote="The saves you have now are kept as their own backup in this list."
          confirmLabel="Restore Saves"
          destructive
          busy={busy}
          onCancel={() => setRestorePreview(null)}
          onConfirm={() => {
            void handleConfirmRestore();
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
    gap: 12,
  },
  card: {
    borderWidth: 1,
    borderRadius: 16,
    padding: 16,
    gap: 10,
  },
  cardTitle: {
    fontSize: 17,
    fontWeight: '700',
  },
  snapTitle: {
    fontSize: 15,
    fontWeight: '700',
  },
  body: {
    fontSize: 13,
    lineHeight: 18,
  },
  sectionHeading: {
    fontSize: 15,
    fontWeight: '700',
    paddingTop: 4,
  },
  primaryBtn: {
    paddingVertical: 12,
    borderRadius: 12,
    alignItems: 'center',
  },
  primaryBtnText: {
    fontSize: 14,
    fontWeight: '700',
  },
  rowBtns: {
    flexDirection: 'row',
    gap: 10,
    paddingTop: 2,
  },
  secondaryBtn: {
    flex: 1,
    paddingVertical: 10,
    borderRadius: 10,
    borderWidth: 1,
    alignItems: 'center',
  },
  notice: {
    borderWidth: 1,
    borderRadius: 12,
    padding: 12,
  },
});
