import React, { useEffect, useState } from 'react';
import * as DocumentPicker from 'expo-document-picker';
import * as FileSystem from 'expo-file-system';
import * as Sharing from 'expo-sharing';
import { useLocalSearchParams } from 'expo-router';
import {
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import type {
  BrowsableRoot,
  FileEntry,
  GameEntry,
  OrphanedCacheCleanupResponse,
  SdNtfsMigratePreview,
  SteamMovePreview,
} from '../../api/schemas';
import {
  TransferController,
  buildSafeFileUri,
  downloadFileResumable,
  uploadFileResumable,
} from '../../api/transfers';
import { EndpointResolver } from '../../api/endpointResolver';
import { JobCards } from '../../components/JobCards';
import { PreviewConfirmSheet } from '../../components/PreviewConfirmSheet';
import { TransferProgressCard } from '../../components/TransferProgressCard';
import { confirmWithBiometrics } from '../../security/biometrics';
import { useCompanionStore } from '../../store/companionStore';
import { useThemeColors } from '../../theme/palette';
import { formatGiB, formatMiB } from '../../utils/time';

type StorageSubTab = 'games' | 'transfer' | 'maintenance';
type GameFilter = 'all' | 'steam' | 'xbox' | 'c_drive' | 'd_drive';

const transferResolver = new EndpointResolver();

export default function StorageScreen(): React.ReactElement {
  const colors = useThemeColors();
  const params = useLocalSearchParams<{ subtab?: string }>();

  const isDemoMode = useCompanionStore((s) => s.isDemoMode);
  const connectionState = useCompanionStore((s) => s.connectionState);
  const requireBiometrics = useCompanionStore((s) => s.requireBiometricsForMutations);
  const activeDeviceId = useCompanionStore((s) => s.activeDeviceId);
  const profiles = useCompanionStore((s) => s.profiles);
  const activeCredentials = useCompanionStore((s) => s.activeCredentials);
  const transfers = useCompanionStore((s) => s.transfers);
  const upsertTransferSnapshot = useCompanionStore((s) => s.upsertTransferSnapshot);
  const getClient = useCompanionStore((s) => s.getClient);
  const followStartedJob = useCompanionStore((s) => s.followStartedJob);
  const snapshots = useCompanionStore((s) => s.getActiveSnapshots());

  const [subTab, setSubTab] = useState<StorageSubTab>(
    params.subtab === 'transfer'
      ? 'transfer'
      : params.subtab === 'maintenance'
        ? 'maintenance'
        : 'games',
  );
  const [filter, setFilter] = useState<GameFilter>('all');
  const [searchQuery, setSearchQuery] = useState('');

  // Steam Move preview state
  const [movePreview, setMovePreview] = useState<SteamMovePreview | null>(null);
  const [busyAction, setBusyAction] = useState(false);
  const [statusNotice, setStatusNotice] = useState<string | null>(null);

  // File Transfer browser state
  const roots = snapshots.fileRoots ?? [];
  const [selectedRoot, setSelectedRoot] = useState<BrowsableRoot['id']>('inbox');
  const [entries, setEntries] = useState<FileEntry[]>([]);
  const [controllers] = useState<Record<string, TransferController>>({});

  // microSD exFAT -> NTFS Auto-Backup Formatter & Shader Cache Cleaner state
  const [sdStagingDrive, setSdStagingDrive] = useState<string>('C:');
  const externalStagingVolumes = (snapshots.overview?.environment.volumes ?? []).filter((v) => {
    const letUp = v.drive.replace(/[:\\/]/g, '').trim().toUpperCase();
    return letUp !== 'C' && letUp !== 'D';
  });
  const [sdMigratePreview, setSdMigratePreview] = useState<SdNtfsMigratePreview | null>(
    null,
  );
  const [shaderCachePreview, setShaderCachePreview] =
    useState<OrphanedCacheCleanupResponse | null>(null);

  const isAsleep =
    connectionState === 'HANDHELD_ASLEEP' || connectionState === 'NETWORK_UNAVAILABLE';

  useEffect(() => {
    setMovePreview(null);
    setSdMigratePreview(null);
    setShaderCachePreview(null);
    setStatusNotice(null);
    setEntries([]);
  }, [activeDeviceId, isDemoMode]);

  useEffect(() => {
    if (subTab !== 'transfer') {
      return;
    }
    let mounted = true;
    const loadDir = async (): Promise<void> => {
      try {
        const list = await getClient().listFiles(selectedRoot, '');
        if (mounted) {
          setEntries(list);
        }
      } catch {
        // Keep previous directory list when offline
      }
    };
    void loadDir();
    return () => {
      mounted = false;
    };
  }, [activeDeviceId, getClient, isDemoMode, selectedRoot, subTab]);

  const filteredGames = (snapshots.games ?? []).filter((g) => {
    if (filter === 'steam' && g.store !== 'steam') return false;
    if (filter === 'xbox' && g.store !== 'xbox') return false;
    if (filter === 'c_drive' && !g.drive.toUpperCase().startsWith('C')) return false;
    if (filter === 'd_drive' && !g.drive.toUpperCase().startsWith('D')) return false;
    if (searchQuery.trim()) {
      return g.name.toLowerCase().includes(searchQuery.trim().toLowerCase());
    }
    return true;
  });

  const handleOpenMovePreview = async (game: GameEntry): Promise<void> => {
    setStatusNotice(null);
    const destDrive = game.drive.toUpperCase().startsWith('C') ? 'D:' : 'C:';
    try {
      const preview = await getClient().previewSteamMove(game.id, destDrive);
      setMovePreview(preview);
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmSteamMove = async (): Promise<void> => {
    if (!movePreview) return;
    setBusyAction(true);
    try {
      const bio = await confirmWithBiometrics({
        action: 'steam_move',
        promptMessage: `Move ${movePreview.game_name} to ${movePreview.dest_drive}`,
        userPreferenceEnabled: requireBiometrics,
        isPreviewDemoMode: isDemoMode,
        credentials: activeCredentials,
      });
      if (!bio.confirmed) {
        setBusyAction(false);
        return;
      }
      const job = await getClient().executeSteamMove(
        movePreview.appid,
        movePreview.dest_drive,
        bio.headers,
      );
      setMovePreview(null);
      void followStartedJob(
        job.job_id,
        `Moving ${movePreview.game_name} to ${movePreview.dest_drive}`,
        'The game is moved, and every file was checked.',
      );
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(false);
    }
  };

  const handlePickAndSendFile = async (): Promise<void> => {
    setStatusNotice(null);
    const picked = await DocumentPicker.getDocumentAsync({
      copyToCacheDirectory: true,
      multiple: false,
    });
    if (picked.canceled || !picked.assets?.[0]) {
      return;
    }
    const asset = picked.assets[0];

    if (isDemoMode) {
      const demoId = `demo_up_${Date.now()}`;
      const size = asset.size ?? 8 * 1024 * 1024;
      upsertTransferSnapshot({
        transferId: demoId,
        direction: 'upload',
        fileName: asset.name,
        totalBytes: size,
        transferredBytes: size,
        completedChunks: 2,
        totalChunks: 2,
        speedBytesPerSec: 24 * 1024 * 1024,
        routeKind: 'demo',
        status: 'completed',
        sha256Verified: true,
      });
      setStatusNotice(`Sent ${asset.name}. This is Preview Mode, so nothing was really sent.`);
      return;
    }

    const activeProfile = profiles.find((p) => p.deviceId === activeDeviceId);
    if (!activeProfile || !activeCredentials) {
      setStatusNotice('Pair a handheld or computer first.');
      return;
    }

    const bio = await confirmWithBiometrics({
      action: 'file_upload',
      promptMessage: `Send ${asset.name} to the handheld`,
      userPreferenceEnabled: requireBiometrics,
      credentials: activeCredentials,
    });
    if (!bio.confirmed) return;

    try {
      const controller = new TransferController();
      await uploadFileResumable({
        root: selectedRoot,
        relPath: asset.name,
        fileUri: asset.uri,
        totalBytes: asset.size,
        confirmHeaders: bio.headers,
        candidates: activeProfile.endpoints,
        resolver: transferResolver,
        credentials: activeCredentials,
        controller,
        onProgress: (snap) => {
          controllers[snap.transferId] = controller;
          upsertTransferSnapshot(snap);
        },
      });
      setStatusNotice(`Sent ${asset.name}. The copy was checked and matches.`);
      const refreshed = await getClient().listFiles(selectedRoot, '');
      setEntries(refreshed);
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : String(err));
    }
  };

  const handleDownloadEntry = async (entry: FileEntry): Promise<void> => {
    if (entry.is_dir) return;
    if (isDemoMode) {
      setStatusNotice(`Downloaded ${entry.name}. This is Preview Mode, so nothing was really downloaded.`);
      return;
    }
    const activeProfile = profiles.find((p) => p.deviceId === activeDeviceId);
    if (!activeProfile || !activeCredentials) return;

    try {
      const destUri = buildSafeFileUri(FileSystem.cacheDirectory ?? '', entry.name);
      await downloadFileResumable({
        root: selectedRoot,
        relPath: entry.rel_path,
        expectedTotalBytes: entry.size_bytes,
        expectedSha256Hex: entry.sha256,
        destinationUri: destUri,
        candidates: activeProfile.endpoints,
        resolver: transferResolver,
        credentials: activeCredentials,
        onProgress: upsertTransferSnapshot,
      });
      if (await Sharing.isAvailableAsync()) {
        await Sharing.shareAsync(destUri);
      }
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : String(err));
    }
  };

  const handlePreviewSdNtfsMigration = async (): Promise<void> => {
    setStatusNotice(null);
    const stgTarget = sdStagingDrive.toUpperCase().startsWith('C')
      ? 'internal_ssd'
      : 'external_drive';
    try {
      const preview = await getClient().previewSdNtfsMigration(
        'D:',
        stgTarget,
        'AllySD',
        sdStagingDrive,
      );
      setSdMigratePreview(preview);
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmSdNtfsMigration = async (): Promise<void> => {
    if (!sdMigratePreview) return;
    setBusyAction(true);
    const stgTarget = sdStagingDrive.toUpperCase().startsWith('C')
      ? 'internal_ssd'
      : 'external_drive';
    try {
      const bio = await confirmWithBiometrics({
        action: 'sd_ntfs_migrate',
        promptMessage: `Back up D:, erase it, and put your files back`,
        userPreferenceEnabled: requireBiometrics,
        isPreviewDemoMode: isDemoMode,
        credentials: activeCredentials,
      });
      if (!bio.confirmed) {
        setBusyAction(false);
        return;
      }
      const job = await getClient().executeSdNtfsMigration(
        sdMigratePreview.drive,
        stgTarget,
        bio.headers,
        'AllySD',
        sdStagingDrive,
      );
      setSdMigratePreview(null);
      setStatusNotice(
        'Keep the handheld plugged in and leave the card in until this is done.',
      );
      void followStartedJob(
        job.job_id,
        `Converting ${sdMigratePreview.drive} to NTFS`,
        'The card is converted, and your files are back on it.',
      );
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(false);
    }
  };

  const handlePreviewShaderCleanup = async (): Promise<void> => {
    setStatusNotice(null);
    try {
      const preview = await getClient().previewOrCleanOrphanedShaderCaches(true);
      setShaderCachePreview(preview);
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmShaderCleanup = async (): Promise<void> => {
    setBusyAction(true);
    try {
      const bio = await confirmWithBiometrics({
        action: 'shader_cache_clean',
        promptMessage: 'Delete leftover files',
        userPreferenceEnabled: requireBiometrics,
        isPreviewDemoMode: isDemoMode,
        credentials: activeCredentials,
      });
      if (!bio.confirmed) {
        setBusyAction(false);
        return;
      }
      const result = await getClient().previewOrCleanOrphanedShaderCaches(
        false,
        bio.headers,
      );
      setShaderCachePreview(null);
      setStatusNotice(
        `Deleted ${result.cleaned_count ?? 0} leftover folder(s). Installed games were not touched.`,
      );
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(false);
    }
  };

  return (
    <ScrollView
      style={[styles.screen, { backgroundColor: colors.background }]}
      contentContainerStyle={styles.content}
      testID="storage-screen"
    >
      <View style={styles.subTabsRow}>
        {(
          [
            ['games', 'Games'],
            ['transfer', 'File Transfer'],
            ['maintenance', 'Card & Cleanup'],
          ] as const
        ).map(([key, label]) => {
          const active = subTab === key;
          return (
            <Pressable
              key={key}
              onPress={() => setSubTab(key)}
              testID={`storage-subtab-${key}`}
              style={[
                styles.subTabBtn,
                {
                  backgroundColor: active ? colors.accent : colors.surface,
                  borderColor: active ? colors.accent : colors.border,
                },
              ]}
            >
              <Text
                style={{
                  color: active ? colors.onAccent : colors.textPrimary,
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

      <JobCards />

      {statusNotice ? (
        <View
          style={[
            styles.noticeCard,
            { backgroundColor: colors.accentMuted, borderColor: colors.accent },
          ]}
        >
          <Text style={{ color: colors.textPrimary, fontSize: 13 }}>{statusNotice}</Text>
        </View>
      ) : null}

      {subTab === 'games' ? (
        <>
          <TextInput
            value={searchQuery}
            onChangeText={setSearchQuery}
            placeholder="Filter installed games..."
            placeholderTextColor={colors.textSecondary}
            testID="games-search-input"
            style={[
              styles.searchInput,
              {
                backgroundColor: colors.surface,
                color: colors.textPrimary,
                borderColor: colors.border,
              },
            ]}
          />

          <View style={styles.filterRow}>
            {(
              [
                ['all', 'All'],
                ['steam', 'Steam'],
                ['xbox', 'Xbox'],
                ['c_drive', 'On C:'],
                ['d_drive', 'On D:'],
              ] as const
            ).map(([key, label]) => {
              const active = filter === key;
              return (
                <Pressable
                  key={key}
                  onPress={() => setFilter(key)}
                  style={[
                    styles.filterChip,
                    {
                      backgroundColor: active ? colors.accentMuted : colors.surface,
                      borderColor: active ? colors.accent : colors.border,
                    },
                  ]}
                >
                  <Text
                    style={{
                      color: active ? colors.accent : colors.textSecondary,
                      fontSize: 12,
                      fontWeight: '600',
                    }}
                  >
                    {label}
                  </Text>
                </Pressable>
              );
            })}
          </View>

          {filteredGames.map((game) => {
            const targetDrive = game.drive.toUpperCase().startsWith('C') ? 'D:' : 'C:';
            return (
              <View
                key={`${game.store}_${game.id}`}
                style={[
                  styles.card,
                  { backgroundColor: colors.surface, borderColor: colors.border },
                ]}
                testID={`game-card-${game.id}`}
              >
                <View style={styles.gameHeader}>
                  <Text style={[styles.gameTitle, { color: colors.textPrimary }]}>
                    {game.name}
                  </Text>
                  <Text style={[styles.sizeLabel, { color: colors.textSecondary }]}>
                    {formatGiB(game.size_bytes)}
                  </Text>
                </View>

                <Text style={[styles.gameMeta, { color: colors.textSecondary }]}>
                  {game.store.toUpperCase()} · {game.drive} ({game.filesystem})
                </Text>

                {!game.can_move_to_sd ? (
                  <View
                    style={[
                      styles.lockPill,
                      { backgroundColor: colors.surfaceElevated, borderColor: colors.border },
                    ]}
                  >
                    <Text style={[styles.lockText, { color: colors.textSecondary }]}>
                      {game.store === 'xbox'
                        ? game.lock_reason || 'Use the Xbox app on the handheld to move this game.'
                        : game.lock_reason || "Use this game's own store app on the handheld to move it."}
                    </Text>
                  </View>
                ) : (
                  <Pressable
                    onPress={() => {
                      void handleOpenMovePreview(game);
                    }}
                    disabled={isAsleep}
                    testID={`move-game-button-${game.id}`}
                    style={[
                      styles.actionBtn,
                      {
                        backgroundColor: isAsleep ? colors.surfaceElevated : colors.accent,
                      },
                    ]}
                  >
                    <Text style={[styles.actionBtnText, { color: isAsleep ? colors.textSecondary : colors.onAccent }]}>
                      {isAsleep ? 'Wake Handheld to Move' : `Move to ${targetDrive}`}
                    </Text>
                  </Pressable>
                )}
              </View>
            );
          })}
        </>
      ) : null}

      {subTab === 'transfer' ? (
        <>
          <View
            style={[
              styles.card,
              { backgroundColor: colors.surface, borderColor: colors.border },
            ]}
          >
            <Text style={[styles.gameTitle, { color: colors.textPrimary }]}>
              Folders on the Handheld
            </Text>
            <View style={styles.filterRow}>
              {roots.map((r) => {
                const active = r.id === selectedRoot;
                return (
                  <Pressable
                    key={r.id}
                    onPress={() => setSelectedRoot(r.id)}
                    style={[
                      styles.filterChip,
                      {
                        backgroundColor: active ? colors.accentMuted : colors.surfaceElevated,
                        borderColor: active ? colors.accent : colors.border,
                      },
                    ]}
                  >
                    <Text
                      style={{
                        color: active ? colors.accent : colors.textPrimary,
                        fontSize: 12,
                        fontWeight: '600',
                      }}
                    >
                      {r.label}
                    </Text>
                  </Pressable>
                );
              })}
            </View>

            <Pressable
              onPress={() => {
                void handlePickAndSendFile();
              }}
              disabled={isAsleep}
              testID="send-files-button"
              style={[
                styles.actionBtn,
                { backgroundColor: isAsleep ? colors.surfaceElevated : colors.accent },
              ]}
            >
              <Text style={[styles.actionBtnText, { color: isAsleep ? colors.textSecondary : colors.onAccent }]}>
                {isAsleep ? 'Wake Handheld to Send Files' : 'Send File from Phone'}
              </Text>
            </Pressable>
          </View>

          {Object.values(transfers).map((tr) => (
            <TransferProgressCard
              key={tr.transferId}
              transfer={tr}
              onPause={() => controllers[tr.transferId]?.pause()}
              onResume={() => controllers[tr.transferId]?.resume()}
              onCancel={() => controllers[tr.transferId]?.cancel()}
            />
          ))}

          <View
            style={[
              styles.card,
              { backgroundColor: colors.surface, borderColor: colors.border },
            ]}
          >
            <Text style={[styles.gameTitle, { color: colors.textPrimary }]}>
              Files in {roots.find((r) => r.id === selectedRoot)?.label ?? selectedRoot}
            </Text>
            {entries.map((entry) => (
              <Pressable
                key={entry.rel_path}
                onPress={() => {
                  void handleDownloadEntry(entry);
                }}
                style={[styles.fileRow, { borderColor: colors.border }]}
              >
                <View style={{ flex: 1 }}>
                  <Text style={{ color: colors.textPrimary, fontWeight: '600', fontSize: 13 }}>
                    {entry.name}
                  </Text>
                  <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                    {formatMiB(entry.size_bytes)}
                  </Text>
                </View>
                <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '700' }}>
                  Download
                </Text>
              </Pressable>
            ))}
          </View>
        </>
      ) : null}

      {subTab === 'maintenance' ? (
        <>
          <View
            style={[
              styles.card,
              { backgroundColor: colors.surface, borderColor: colors.border },
            ]}
            testID="sd-ntfs-migrator-card"
          >
            <Text style={[styles.gameTitle, { color: colors.textPrimary }]}>
              Convert a Memory Card to NTFS
            </Text>
            <Text style={[styles.gameMeta, { color: colors.textSecondary }]}>
              Backs up everything on D: and checks the backup, erases and reformats the card, then puts your files back and checks them.
            </Text>

            <View style={styles.filterRow}>
              <Pressable
                onPress={() => setSdStagingDrive('C:')}
                style={[
                  styles.filterChip,
                  {
                    backgroundColor:
                      sdStagingDrive === 'C:'
                        ? colors.accentMuted
                        : colors.surfaceElevated,
                    borderColor:
                      sdStagingDrive === 'C:' ? colors.accent : colors.border,
                  },
                ]}
              >
                <Text style={{ color: colors.textPrimary, fontSize: 12, fontWeight: '600' }}>
                  Keep the backup on C:
                </Text>
              </Pressable>

              {externalStagingVolumes.map((vol) => {
                const normDrive = `${vol.drive.replace(/[:\\/]/g, '').trim().toUpperCase()}:`;
                const selected = sdStagingDrive === normDrive;
                return (
                  <Pressable
                    key={normDrive}
                    onPress={() => setSdStagingDrive(normDrive)}
                    style={[
                      styles.filterChip,
                      {
                        backgroundColor: selected
                          ? colors.accentMuted
                          : colors.surfaceElevated,
                        borderColor: selected ? colors.accent : colors.border,
                      },
                    ]}
                  >
                    <Text style={{ color: colors.textPrimary, fontSize: 12, fontWeight: '600' }}>
                      Keep the backup on {normDrive}
                    </Text>
                  </Pressable>
                );
              })}
            </View>

            <Pressable
              onPress={() => {
                void handlePreviewSdNtfsMigration();
              }}
              disabled={isAsleep}
              testID="preview-sd-ntfs-button"
              style={[
                styles.actionBtn,
                { backgroundColor: isAsleep ? colors.surfaceElevated : colors.accent },
              ]}
            >
              <Text style={[styles.actionBtnText, { color: isAsleep ? colors.textSecondary : colors.onAccent }]}>
                Check the Card
              </Text>
            </Pressable>
          </View>

          <View
            style={[
              styles.card,
              { backgroundColor: colors.surface, borderColor: colors.border },
            ]}
            testID="orphaned-shader-cleaner-card"
          >
            <Text style={[styles.gameTitle, { color: colors.textPrimary }]}>
              Free Up Space
            </Text>
            <Text style={[styles.gameMeta, { color: colors.textSecondary }]}>
              Finds leftover graphics files from uninstalled Steam games. Installed games are not touched.
            </Text>

            <Pressable
              onPress={() => {
                void handlePreviewShaderCleanup();
              }}
              disabled={isAsleep}
              testID="preview-shader-cleaner-button"
              style={[
                styles.actionBtn,
                { backgroundColor: isAsleep ? colors.surfaceElevated : colors.accent },
              ]}
            >
              <Text style={[styles.actionBtnText, { color: isAsleep ? colors.textSecondary : colors.onAccent }]}>
                Look for Leftovers
              </Text>
            </Pressable>
          </View>
        </>
      ) : null}

      {movePreview ? (
        <PreviewConfirmSheet
          visible
          title={`Move ${movePreview.game_name} to ${movePreview.dest_drive}`}
          subtitle="The original is removed only after the copy checks out."
          details={[
            { label: 'From', value: movePreview.from_path },
            { label: 'To', value: movePreview.to_path },
            { label: 'Size', value: formatGiB(movePreview.size_bytes) },
            {
              label: 'Free Space Afterwards',
              value: formatGiB(movePreview.free_bytes_after_move),
            },
          ]}
          checklistSteps={movePreview.safety_steps}
          warnings={movePreview.advisories}
          blockingReason={
            movePreview.steam_running
              ? 'Close Steam on the handheld, then try again.'
              : !movePreview.can_proceed
                ? `There is not enough free space on ${movePreview.dest_drive}.`
                : null
          }
          rollbackNote="If anything goes wrong, the game stays where it is."
          confirmLabel="Move Game"
          busy={busyAction}
          onCancel={() => setMovePreview(null)}
          onConfirm={() => {
            void handleConfirmSteamMove();
          }}
        />
      ) : null}

      {sdMigratePreview ? (
        <PreviewConfirmSheet
          visible
          title={`Convert ${sdMigratePreview.drive} from ${sdMigratePreview.current_filesystem} to NTFS`}
          subtitle="This erases the card after backing it up, then puts your files back."
          details={[
            {
              label: 'On the Card',
              value: `${sdMigratePreview.detected_file_count} files (${formatGiB(sdMigratePreview.detected_used_bytes)})`,
            },
            { label: 'Backup Folder', value: sdMigratePreview.staging_location },
            {
              label: 'Free Space for the Backup',
              value: formatGiB(sdMigratePreview.staging_free_bytes),
            },
          ]}
          checklistSteps={sdMigratePreview.workflow_steps}
          warnings={sdMigratePreview.warnings}
          blockingReason={
            sdMigratePreview.blocking_processes.length > 0
              ? `Close these on the handheld first: ${sdMigratePreview.blocking_processes.join(', ')}`
              : !sdMigratePreview.is_admin_available
                ? 'Erasing a card needs administrator permission, which Ally Companion does not have on this handheld.'
                : !sdMigratePreview.can_proceed
                  ? 'There is not enough free space for the backup. Choose another drive or free up some space.'
                  : null
          }
          rollbackNote="The card is not erased unless the backup of every file has been checked."
          confirmLabel="Back Up, Erase & Restore"
          destructive
          busy={busyAction}
          onCancel={() => setSdMigratePreview(null)}
          onConfirm={() => {
            void handleConfirmSdNtfsMigration();
          }}
        />
      ) : null}

      {shaderCachePreview ? (
        <PreviewConfirmSheet
          visible
          title="Delete Leftovers"
          subtitle={shaderCachePreview.skipped_protected_note}
          details={[
            {
              label: 'Leftover Folders',
              value: `${shaderCachePreview.items.length} (${shaderCachePreview.total_files} files)`,
            },
            {
              label: 'Space You Get Back',
              value: formatGiB(shaderCachePreview.total_reclaimable_bytes),
            },
          ]}
          checklistTitle="Folders"
          checklistSteps={shaderCachePreview.items.map(
            (it) => `${it.path} (${formatMiB(it.size_bytes)})`,
          )}
          requiresBiometricBadge={false}
          confirmLabel="Delete Leftovers"
          busy={busyAction}
          onCancel={() => setShaderCachePreview(null)}
          onConfirm={() => {
            void handleConfirmShaderCleanup();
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
  subTabsRow: {
    flexDirection: 'row',
    gap: 8,
  },
  subTabBtn: {
    flex: 1,
    paddingVertical: 10,
    borderRadius: 12,
    borderWidth: 1,
    alignItems: 'center',
  },
  noticeCard: {
    borderWidth: 1,
    borderRadius: 12,
    padding: 12,
  },
  searchInput: {
    borderWidth: 1,
    borderRadius: 12,
    paddingHorizontal: 14,
    paddingVertical: 10,
    fontSize: 14,
  },
  filterRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  filterChip: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 999,
    borderWidth: 1,
  },
  card: {
    borderWidth: 1,
    borderRadius: 16,
    padding: 15,
    gap: 10,
  },
  gameHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    gap: 8,
  },
  gameTitle: {
    flex: 1,
    fontSize: 16,
    fontWeight: '700',
  },
  sizeLabel: {
    fontSize: 13,
    fontWeight: '600',
  },
  gameMeta: {
    fontSize: 13,
    lineHeight: 18,
  },
  lockPill: {
    borderWidth: 1,
    borderRadius: 10,
    padding: 10,
  },
  lockText: {
    fontSize: 12,
  },
  actionBtn: {
    paddingVertical: 11,
    borderRadius: 11,
    alignItems: 'center',
  },
  actionBtnText: {
    fontSize: 13,
    fontWeight: '700',
  },
  fileRow: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingVertical: 10,
    borderTopWidth: 1,
    gap: 10,
  },
});
