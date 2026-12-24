import React, { useEffect, useRef, useState } from 'react';
import * as DocumentPicker from 'expo-document-picker';
import {
  Linking,
  Pressable,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from 'react-native';
import { EndpointResolver } from '../../api/endpointResolver';
import type {
  ModCatalogItem,
  ModDetailResponse,
  ModInstallPreview,
} from '../../api/schemas';
import { TransferController, uploadFileResumable } from '../../api/transfers';
import { FomodWizardModal } from '../../components/FomodWizardModal';
import { JobCards } from '../../components/JobCards';
import { nextFomodStep } from '../../utils/fomodRules';
import { PreviewConfirmSheet } from '../../components/PreviewConfirmSheet';
import { confirmWithBiometrics } from '../../security/biometrics';
import { generateNonceHex } from '../../security/ed25519Auth';
import { useCompanionStore } from '../../store/companionStore';
import { useThemeColors } from '../../theme/palette';
import { formatLocalTimestamp, formatMiB } from '../../utils/time';

const modUploadResolver = new EndpointResolver();

const MOD_SITE_NAMES: Record<ModCatalogItem['source'], string> = {
  'smapi.io': 'smapi.io',
  github: 'GitHub',
  thunderstore: 'Thunderstore',
  nexus: 'Nexus Mods',
};

/** Other links are pages to read, where the file is downloaded by hand. */
function isDirectDownload(url: string): boolean {
  const low = url.toLowerCase();
  return low.endsWith('.zip') || low.includes('/download/');
}

export default function ModsScreen(): React.ReactElement {
  const colors = useThemeColors();
  const isDemoMode = useCompanionStore((s) => s.isDemoMode);
  const connectionState = useCompanionStore((s) => s.connectionState);
  const requireBiometrics = useCompanionStore((s) => s.requireBiometricsForMutations);
  const activeDeviceId = useCompanionStore((s) => s.activeDeviceId);
  const profiles = useCompanionStore((s) => s.profiles);
  const activeCredentials = useCompanionStore((s) => s.activeCredentials);
  const upsertTransferSnapshot = useCompanionStore((s) => s.upsertTransferSnapshot);
  const getClient = useCompanionStore((s) => s.getClient);
  const probeAndRefreshAll = useCompanionStore((s) => s.probeAndRefreshAll);
  const followStartedJob = useCompanionStore((s) => s.followStartedJob);
  const snapshots = useCompanionStore((s) => s.getActiveSnapshots());

  const modsGames = snapshots.modsGames;
  const activeGames = modsGames?.active ?? [];
  const excludedGames = modsGames?.excluded ?? [];

  const [selectedGameId, setSelectedGameId] = useState<string>(
    activeGames[0]?.game_id ?? '',
  );
  const [detail, setDetail] = useState<ModDetailResponse | null>(
    selectedGameId ? (snapshots.modDetailsByGameId[selectedGameId] ?? null) : null,
  );
  const [showProtectedDrawer, setShowProtectedDrawer] = useState(false);
  const [catalogQuery, setCatalogQuery] = useState('');
  const [catalogResults, setCatalogResults] = useState<ModCatalogItem[]>([]);
  const [catalogNote, setCatalogNote] = useState('');
  const selectedGameRef = useRef('');

  // FOMOD & Install preview state
  const [pendingSource, setPendingSource] = useState<{
    type: 'upload' | 'catalog';
    url?: string;
    upload_id?: string;
  } | null>(null);
  const [installPreview, setInstallPreview] = useState<ModInstallPreview | null>(null);
  const [fomodOpen, setFomodOpen] = useState(false);
  const [fomodChoices, setFomodChoices] = useState<Record<string, string[]> | undefined>(
    undefined,
  );
  const [confirmSheetOpen, setConfirmSheetOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const isAsleep =
    connectionState === 'HANDHELD_ASLEEP' || connectionState === 'NETWORK_UNAVAILABLE';

  useEffect(() => {
    if (activeGames.length === 0) {
      if (selectedGameId !== '') {
        setSelectedGameId('');
      }
      setDetail(null);
      return;
    }
    const stillActive = activeGames.some((g) => g.game_id === selectedGameId);
    if (!stillActive) {
      const nextId = activeGames[0].game_id;
      setSelectedGameId(nextId);
      setDetail(snapshots.modDetailsByGameId[nextId] ?? null);
    }
  }, [activeDeviceId, activeGames, selectedGameId, snapshots.modDetailsByGameId]);

  useEffect(() => {
    if (!selectedGameId) {
      setDetail(null);
      return;
    }
    let mounted = true;
    const loadDetail = async (): Promise<void> => {
      try {
        const fetched = await getClient().fetchModDetail(selectedGameId);
        if (mounted) {
          setDetail(fetched);
        }
      } catch {
        // Retain cached detail
      }
    };
    void loadDetail();
    return () => {
      mounted = false;
    };
  }, [getClient, selectedGameId]);

  // Results belong to one game, so they go when another one is chosen.
  useEffect(() => {
    selectedGameRef.current = selectedGameId;
    setCatalogResults([]);
    setCatalogNote('');
  }, [selectedGameId]);

  const refreshDetail = async (gameId: string): Promise<void> => {
    try {
      const fetched = await getClient().fetchModDetail(gameId);
      if (selectedGameRef.current === gameId) {
        setDetail(fetched);
      }
    } catch {
      // Keep the list that is shown
    }
  };

  const handleToggleMod = async (modName: string, nextEnabled: boolean): Promise<void> => {
    if (!detail) return;
    setNotice(null);
    const bio = await confirmWithBiometrics({
      action: 'mod_toggle',
      promptMessage: `${nextEnabled ? 'Enable' : 'Disable'} mod ${modName}`,
      userPreferenceEnabled: requireBiometrics,
      isPreviewDemoMode: isDemoMode,
      credentials: activeCredentials,
    });
    if (!bio.confirmed) return;

    try {
      await getClient().toggleMod(
        detail.game.game_id,
        modName,
        nextEnabled ? 'enable' : 'disable',
        bio.headers,
      );
      setDetail({
        ...detail,
        mods: detail.mods.map((m) =>
          m.name === modName ? { ...m, enabled: nextEnabled } : m,
        ),
      });
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    }
  };

  const handleRemoveMod = async (modName: string): Promise<void> => {
    if (!detail) return;
    setNotice(null);
    const bio = await confirmWithBiometrics({
      action: 'mod_remove',
      promptMessage: `Back up and remove mod ${modName}`,
      userPreferenceEnabled: requireBiometrics,
      isPreviewDemoMode: isDemoMode,
      credentials: activeCredentials,
    });
    if (!bio.confirmed) return;

    try {
      await getClient().removeMod(detail.game.game_id, modName, bio.headers);
      setDetail({
        ...detail,
        mods: detail.mods.filter((m) => m.name !== modName),
      });
      setNotice(
        `Removed ${modName}. To get it back, use Undo Mod Changes below.`,
      );
      void refreshDetail(detail.game.game_id);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSearchCatalog = async (): Promise<void> => {
    if (!selectedGameId) return;
    const forGame = selectedGameId;
    setCatalogResults([]);
    setCatalogNote('Searching...');
    try {
      const { items, unreachable } = await getClient().searchModCatalog(forGame, catalogQuery);
      if (selectedGameRef.current !== forGame) return;
      setCatalogResults(items);
      if (unreachable.length > 0) {
        setCatalogNote(
          `${unreachable.join(' and ')} did not answer, so some mods may be missing. Try again in a moment.`,
        );
      } else {
        setCatalogNote(items.length === 0 ? 'No mods found. Try a shorter name.' : '');
      }
    } catch (err) {
      if (selectedGameRef.current !== forGame) return;
      setCatalogNote(err instanceof Error ? err.message : String(err));
    }
  };

  const handlePickAndUploadModPackage = async (): Promise<void> => {
    setNotice(null);
    if (isDemoMode) {
      await handleStartInstallFlow({
        type: 'upload',
        upload_id: 'staged_fomod_package',
      });
      return;
    }

    const activeProfile = profiles.find((p) => p.deviceId === activeDeviceId);
    if (!activeProfile || !activeCredentials) {
      setNotice('Pair a handheld or computer first.');
      return;
    }

    const picked = await DocumentPicker.getDocumentAsync({
      type: ['application/zip', 'application/x-zip-compressed', 'application/octet-stream', '*/*'],
      copyToCacheDirectory: true,
      multiple: false,
    });
    if (picked.canceled || !picked.assets?.[0]) {
      return;
    }
    const asset = picked.assets[0];

    const bio = await confirmWithBiometrics({
      action: 'file_upload',
      promptMessage: `Send ${asset.name} to the handheld`,
      userPreferenceEnabled: requireBiometrics,
      credentials: activeCredentials,
    });
    if (!bio.confirmed) return;

    setBusy(true);
    try {
      const controller = new TransferController();
      const stagingRelPath = `mod_uploads/${Date.now().toString(36)}_${generateNonceHex(4)}/${asset.name}`;
      const completed = await uploadFileResumable({
        root: 'inbox',
        relPath: stagingRelPath,
        fileUri: asset.uri,
        totalBytes: asset.size,
        candidates: activeProfile.endpoints,
        resolver: modUploadResolver,
        confirmHeaders: bio.headers,
        credentials: activeCredentials,
        controller,
        onProgress: upsertTransferSnapshot,
      });
      await handleStartInstallFlow({
        type: 'upload',
        upload_id: completed.upload_id,
      });
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleCatalogItemPress = async (item: ModCatalogItem): Promise<void> => {
    setNotice(null);
    const url = item.download_url.trim();
    if (!url.toLowerCase().startsWith('https://')) {
      setNotice('The link for this mod is not secure, so it was not opened.');
      return;
    }
    if (!isDemoMode && !isDirectDownload(url)) {
      await Linking.openURL(url);
      setNotice(`Opened the page for ${item.name}. Download the .zip there, then tap Add a Mod (.zip).`);
      return;
    }
    setBusy(true);
    setCatalogNote(`Downloading ${item.name} to check it. A large mod can take a few minutes.`);
    try {
      await handleStartInstallFlow({ type: 'catalog', url });
    } finally {
      setCatalogNote('');
      setBusy(false);
    }
  };

  const handleStartInstallFlow = async (source: {
    type: 'upload' | 'catalog';
    url?: string;
    upload_id?: string;
  }): Promise<void> => {
    if (!selectedGameId) return;
    const forGame = selectedGameId;
    setNotice(null);
    try {
      const preview = await getClient().previewModInstall(forGame, source);
      // Confirming installs into the chosen game, so a preview for another one must not be shown.
      if (selectedGameRef.current !== forGame) return;
      setPendingSource(source);
      setInstallPreview(preview);
      setFomodChoices(undefined);
      if (preview.has_fomod && nextFomodStep(preview.fomod_steps ?? [], {}, -1, 1) >= 0) {
        setFomodOpen(true);
      } else {
        setConfirmSheetOpen(true);
      }
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmInstall = async (): Promise<void> => {
    if (!installPreview || !pendingSource || !selectedGameId) return;
    setBusy(true);
    try {
      const bio = await confirmWithBiometrics({
        action: 'mod_install',
        promptMessage: `Install ${installPreview.archive_name}`,
        userPreferenceEnabled: requireBiometrics,
        isPreviewDemoMode: isDemoMode,
        credentials: activeCredentials,
      });
      if (!bio.confirmed) {
        setBusy(false);
        return;
      }
      const gameId = selectedGameId;
      const job = await getClient().executeModInstall(
        gameId,
        pendingSource,
        fomodChoices,
        bio.headers,
      );
      setConfirmSheetOpen(false);
      setInstallPreview(null);
      void followStartedJob(
        job.job_id,
        `Installing ${installPreview.archive_name}`,
        'The mod is installed.',
      ).then(() => refreshDetail(gameId));
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleSetGameExcluded = async (
    gameName: string,
    excluded: boolean,
  ): Promise<void> => {
    setNotice(null);
    try {
      await getClient().setGameExcluded(gameName, excluded);
      await probeAndRefreshAll();
      setNotice(
        excluded
          ? `Hid ${gameName}. To bring it back, open Protected & Hidden.`
          : `${gameName} is back in the list.`,
      );
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    }
  };

  const handleRollbackBackup = async (backupId: string): Promise<void> => {
    setNotice(null);
    const bio = await confirmWithBiometrics({
      action: 'mod_rollback',
      promptMessage: 'Undo this mod change',
      userPreferenceEnabled: requireBiometrics,
      isPreviewDemoMode: isDemoMode,
      credentials: activeCredentials,
    });
    if (!bio.confirmed) return;

    try {
      await getClient().rollbackModBackup(backupId, bio.headers);
      setNotice('The change was undone. The files are back as they were.');
      void refreshDetail(selectedGameId);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <ScrollView
      style={[styles.screen, { backgroundColor: colors.background }]}
      contentContainerStyle={styles.content}
      testID="mods-screen"
    >
      <JobCards />

      {notice ? (
        <View
          style={[
            styles.notice,
            { backgroundColor: colors.accentMuted, borderColor: colors.accent },
          ]}
        >
          <Text style={{ color: colors.textPrimary, fontSize: 13 }}>{notice}</Text>
        </View>
      ) : null}

      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
      >
        <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
          Games You Can Mod ({activeGames.length})
        </Text>
        <View style={styles.chipRow}>
          {activeGames.map((game) => {
            const active = game.game_id === selectedGameId;
            return (
              <Pressable
                key={game.game_id}
                onPress={() => setSelectedGameId(game.game_id)}
                testID={`mod-game-chip-${game.game_id}`}
                style={[
                  styles.gameChip,
                  {
                    backgroundColor: active ? colors.accent : colors.surfaceElevated,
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
                  {game.name} · {game.adapter}
                </Text>
              </Pressable>
            );
          })}
        </View>

        <Pressable
          onPress={() => setShowProtectedDrawer((v) => !v)}
          testID="toggle-protected-drawer-button"
          style={[styles.drawerToggle, { borderColor: colors.border }]}
        >
          <Text style={{ color: colors.textSecondary, fontSize: 13, fontWeight: '600' }}>
            {showProtectedDrawer ? '▼' : '▶'} Protected & Hidden Titles ({excludedGames.length})
          </Text>
        </Pressable>

        {showProtectedDrawer ? (
          <View style={styles.excludedList} testID="protected-hidden-drawer">
            {excludedGames.map((item) => (
              <View
                key={item.name}
                style={[styles.excludedRow, { borderColor: colors.border }]}
              >
                <View style={{ flex: 1 }}>
                  <Text style={{ color: colors.textPrimary, fontWeight: '600', fontSize: 13 }}>
                    {item.name}
                  </Text>
                  <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                    {item.anti_cheat_unknown
                      ? "Locked for now: this game's folder could not be checked for anti-cheat."
                      : item.reason === 'anti_cheat_locked'
                      ? 'Locked: online anti-cheat could ban your account for mods.'
                      : 'You hid this game.'}
                  </Text>
                </View>

                {item.can_unexclude ? (
                  <Pressable
                    onPress={() => {
                      void handleSetGameExcluded(item.name, false);
                    }}
                    style={[styles.smallBtn, { borderColor: colors.accent }]}
                  >
                    <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '700' }}>
                      Restore
                    </Text>
                  </Pressable>
                ) : item.anti_cheat_unknown ? (
                  <Pressable
                    onPress={() => {
                      void probeAndRefreshAll();
                    }}
                    style={[styles.smallBtn, { borderColor: colors.accent }]}
                  >
                    <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '700' }}>
                      Try Again
                    </Text>
                  </Pressable>
                ) : (
                  <View
                    style={[
                      styles.lockedBadge,
                      { backgroundColor: colors.dangerBg },
                    ]}
                  >
                    <Text style={{ color: colors.danger, fontSize: 11, fontWeight: '700' }}>
                      Locked
                    </Text>
                  </View>
                )}
              </View>
            ))}
          </View>
        ) : null}
      </View>

      {detail ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
        >
          <View style={styles.headerRow}>
            <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
              {detail.game.name} Mods
            </Text>
            <Pressable
              onPress={() => {
                void handleSetGameExcluded(detail.game.name, true);
              }}
              style={[styles.smallBtn, { borderColor: colors.border }]}
            >
              <Text style={{ color: colors.textSecondary, fontSize: 12 }}>Hide Game</Text>
            </Pressable>
          </View>

          {detail.mods.map((mod) => (
            <View
              key={mod.name}
              style={[styles.modRow, { borderColor: colors.border }]}
              testID={`installed-mod-${mod.name}`}
            >
              <View style={{ flex: 1, gap: 2 }}>
                <Text style={{ color: colors.textPrimary, fontWeight: '700', fontSize: 14 }}>
                  {mod.name} {mod.version ? `v${mod.version}` : ''}
                </Text>
                {mod.has_update && mod.latest_version ? (
                  <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '600' }}>
                    Update available: v{mod.latest_version}
                  </Text>
                ) : (
                  <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                    {mod.enabled ? 'On' : 'Off'}
                  </Text>
                )}
              </View>

              <Switch
                value={mod.enabled}
                disabled={isAsleep}
                onValueChange={(next) => {
                  void handleToggleMod(mod.name, next);
                }}
              />

              <Pressable
                onPress={() => {
                  void handleRemoveMod(mod.name);
                }}
                disabled={isAsleep}
                style={[styles.smallBtn, { borderColor: colors.danger }]}
              >
                <Text style={{ color: colors.danger, fontSize: 12, fontWeight: '600' }}>
                  Remove
                </Text>
              </Pressable>
            </View>
          ))}

          <Pressable
            onPress={() => {
              void handlePickAndUploadModPackage();
            }}
            disabled={isAsleep || busy}
            testID="open-fomod-installer-button"
            style={[
              styles.primaryBtn,
              { backgroundColor: isAsleep ? colors.surfaceElevated : colors.accent },
            ]}
          >
            <Text style={[styles.primaryBtnText, { color: isAsleep ? colors.textSecondary : colors.onAccent }]}>
              Add a Mod (.zip)
            </Text>
          </Pressable>
        </View>
      ) : null}

      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
      >
        <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
          Find Mods
        </Text>
        <View style={styles.searchRow}>
          <TextInput
            value={catalogQuery}
            onChangeText={setCatalogQuery}
            placeholder="Mod name, or leave empty for popular mods"
            placeholderTextColor={colors.textSecondary}
            style={[
              styles.searchInput,
              { color: colors.textPrimary, borderColor: colors.border },
            ]}
          />
          <Pressable
            onPress={() => {
              void handleSearchCatalog();
            }}
            testID="search-mod-catalog-button"
            style={[styles.searchBtn, { backgroundColor: colors.accent }]}
          >
            <Text style={{ color: colors.onAccent, fontWeight: '700', fontSize: 13 }}>
              Search
            </Text>
          </Pressable>
        </View>

        {catalogNote ? (
          <Text
            accessibilityLiveRegion="polite"
            style={{ color: colors.textSecondary, fontSize: 13 }}
          >
            {catalogNote}
          </Text>
        ) : null}

        {catalogResults.map((item) => (
          <View
            key={item.id}
            style={[styles.modRow, { borderColor: colors.border }]}
          >
            <View style={{ flex: 1, gap: 2 }}>
              <Text style={{ color: colors.textPrimary, fontWeight: '700', fontSize: 13 }}>
                {item.name}
              </Text>
              <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                {MOD_SITE_NAMES[item.source]}
                {/\d/.test(item.version) ? ` · ${item.version}` : ''}
              </Text>
              <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                {item.summary}
              </Text>
            </View>
            <Pressable
              onPress={() => {
                void handleCatalogItemPress(item);
              }}
              disabled={isAsleep || busy}
              style={[styles.smallBtn, { borderColor: colors.accent }]}
            >
              <Text style={{ color: colors.accent, fontSize: 12, fontWeight: '700' }}>
                {isDemoMode || isDirectDownload(item.download_url) ? 'Install' : 'Open Page'}
              </Text>
            </Pressable>
          </View>
        ))}
      </View>

      {detail && detail.backups.length > 0 ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
        >
          <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
            Undo Mod Changes
          </Text>
          {detail.backups.map((bak) => (
            <View
              key={bak.backup_id}
              style={[styles.modRow, { borderColor: colors.border }]}
            >
              <View style={{ flex: 1, gap: 2 }}>
                <Text style={{ color: colors.textPrimary, fontWeight: '600', fontSize: 13 }}>
                  {bak.summary}
                </Text>
                <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                  {formatLocalTimestamp(bak.created_at)} · {bak.file_count} files
                </Text>
              </View>
              <Pressable
                onPress={() => {
                  void handleRollbackBackup(bak.backup_id);
                }}
                disabled={isAsleep}
                testID={`rollback-mod-button-${bak.backup_id}`}
                style={[styles.smallBtn, { borderColor: colors.warning }]}
              >
                <Text style={{ color: colors.warning, fontSize: 12, fontWeight: '700' }}>
                  Undo
                </Text>
              </Pressable>
            </View>
          ))}
        </View>
      ) : null}

      {installPreview && installPreview.has_fomod && installPreview.fomod_steps ? (
        <FomodWizardModal
          visible={fomodOpen}
          archiveName={installPreview.archive_name}
          steps={installPreview.fomod_steps}
          onCancel={() => {
            setFomodOpen(false);
            setInstallPreview(null);
          }}
          onComplete={(choices) => {
            setFomodChoices(choices);
            setFomodOpen(false);
            setConfirmSheetOpen(true);
          }}
        />
      ) : null}

      {installPreview && confirmSheetOpen ? (
        <PreviewConfirmSheet
          visible
          title={`Install ${installPreview.archive_name}`}
          details={[
            ...(installPreview.also_adds?.length
              ? [{ label: 'Also Adds', value: installPreview.also_adds.join(', ') }]
              : []),
            ...(installPreview.turned_off?.length
              ? [{ label: 'Needed but Turned Off', value: installPreview.turned_off.join(', ') }]
              : []),
            { label: 'Contains', value: `${installPreview.file_count} files` },
            { label: 'Size', value: formatMiB(installPreview.total_bytes) },
            {
              label: 'Replaces Files',
              value: installPreview.will_overwrite ? 'Yes (backed up first)' : 'No',
            },
          ]}
          rollbackNote="Files it replaces are copied first. Undo Mod Changes puts them back."
          confirmLabel="Install Mod"
          busy={busy}
          onCancel={() => {
            setConfirmSheetOpen(false);
            setInstallPreview(null);
          }}
          onConfirm={() => {
            void handleConfirmInstall();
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
    gap: 12,
  },
  headerRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
  },
  cardTitle: {
    fontSize: 16,
    fontWeight: '700',
  },
  chipRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  gameChip: {
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 999,
    borderWidth: 1,
  },
  drawerToggle: {
    borderTopWidth: 1,
    paddingTop: 10,
  },
  excludedList: {
    gap: 8,
  },
  excludedRow: {
    flexDirection: 'row',
    alignItems: 'center',
    borderTopWidth: 1,
    paddingTop: 8,
    gap: 8,
  },
  lockedBadge: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 999,
  },
  modRow: {
    flexDirection: 'row',
    alignItems: 'center',
    borderTopWidth: 1,
    paddingTop: 10,
    gap: 10,
  },
  smallBtn: {
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 8,
    borderWidth: 1,
  },
  primaryBtn: {
    paddingVertical: 12,
    borderRadius: 12,
    alignItems: 'center',
    marginTop: 4,
  },
  primaryBtnText: {
    fontSize: 14,
    fontWeight: '700',
  },
  searchRow: {
    flexDirection: 'row',
    gap: 8,
  },
  searchInput: {
    flex: 1,
    borderWidth: 1,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 9,
    fontSize: 13,
  },
  searchBtn: {
    paddingHorizontal: 14,
    borderRadius: 10,
    justifyContent: 'center',
    alignItems: 'center',
  },
});
