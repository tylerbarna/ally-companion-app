import React, { useState } from 'react';
import { useRouter } from 'expo-router';
import {
  Pressable,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  View,
} from 'react-native';
import type { PresetApplyPreview } from '../api/schemas';
import { LookCard } from '../components/LookCard';
import { PreviewConfirmSheet } from '../components/PreviewConfirmSheet';
import { 
  changeConfirmPromptPreference,
  confirmWithBiometrics,
  describeConfirmKeyProtection,
} from '../security/biometrics';
import { useCompanionStore } from '../store/companionStore';
import { useThemeColors } from '../theme/palette';
import { formatLocalTimestamp } from '../utils/time';

export default function SettingsScreen(): React.ReactElement {
  const colors = useThemeColors();
  const router = useRouter();

  const isDemoMode = useCompanionStore((s) => s.isDemoMode);
  const profiles = useCompanionStore((s) => s.profiles);
  const activeDeviceId = useCompanionStore((s) => s.activeDeviceId);
  const activeCredentials = useCompanionStore((s) => s.activeCredentials);
  const latencyMs = useCompanionStore((s) => s.latencyMs);
  const requireBiometrics = useCompanionStore((s) => s.requireBiometricsForMutations);
  const setRequireBiometrics = useCompanionStore((s) => s.setRequireBiometrics);
  const exitDemoMode = useCompanionStore((s) => s.exitDemoMode);
  const removeDeviceProfile = useCompanionStore((s) => s.removeDeviceProfile);
  const probeAndRefreshAll = useCompanionStore((s) => s.probeAndRefreshAll);
  const getClient = useCompanionStore((s) => s.getClient);
  const snapshots = useCompanionStore((s) => s.getActiveSnapshots());

  const [restorePreview, setRestorePreview] = useState<PresetApplyPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const activeProfile = profiles.find((p) => p.deviceId === activeDeviceId);
  const pairedClients = snapshots.pairedClients ?? [];

  const handlePreviewRestoreDefaults = async (): Promise<void> => {
    setNotice(null);
    try {
      const preview = await getClient().previewPresetApply('restore_windows_defaults');
      setRestorePreview(preview);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmRestoreDefaults = async (): Promise<void> => {
    if (!restorePreview) return;
    setBusy(true);
    try {
      const bio = await confirmWithBiometrics({
        action: 'restore_windows_defaults',
        promptMessage: 'Put the power settings back as they were',
        userPreferenceEnabled: true,
        isPreviewDemoMode: isDemoMode,
        credentials: activeCredentials,
      });
      if (!bio.confirmed) {
        setBusy(false);
        return;
      }
      const res = await getClient().executePresetApply(
        'restore_windows_defaults',
        bio.headers,
      );
      setRestorePreview(null);
      setNotice(res.message);
      await probeAndRefreshAll();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleUnpairThisPhone = async (): Promise<void> => {
    if (isDemoMode) {
      exitDemoMode();
      router.replace('/onboarding');
      return;
    }
    if (!activeDeviceId) return;

    const bio = await confirmWithBiometrics({
      action: 'unpair_self',
      promptMessage: 'Unpair this phone',
      userPreferenceEnabled: true,
      isPreviewDemoMode: false,
      credentials: activeCredentials,
    });
    if (!bio.confirmed) return;

    try {
      await getClient().revokePairedDevice('self', bio.headers);
    } catch {
      // Proceed with local hardware Keychain wipe even if handheld is currently asleep
    }
    await removeDeviceProfile(activeDeviceId);
    router.replace('/onboarding');
  };

  const handleDisableMobileListener = async (): Promise<void> => {
    const bio = await confirmWithBiometrics({
      action: 'disable_mobile_agent',
      promptMessage: 'Turn off phone access',
      userPreferenceEnabled: true,
      isPreviewDemoMode: isDemoMode,
      credentials: activeCredentials,
    });
    if (!bio.confirmed) return;

    try {
      await getClient().shutdownMobileListener(bio.headers);
      setNotice(
        'Phone access is off. To also remove its firewall rule and the list of paired phones, run Undo-Handheld-Mobile.ps1 on the handheld.',
      );
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <ScrollView
      style={[styles.screen, { backgroundColor: colors.background }]}
      contentContainerStyle={styles.content}
      testID="settings-screen"
    >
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
          Your Handheld
        </Text>
        {isDemoMode ? (
          <Text style={[styles.body, { color: colors.textSecondary }]}>
            This is Preview Mode with sample data. Pair your handheld to use the real app.
          </Text>
        ) : activeProfile ? (
          <>
            <Text style={{ color: colors.textPrimary, fontWeight: '700', fontSize: 15 }}>
              {activeProfile.deviceName} ({activeProfile.role})
            </Text>
            {activeProfile.endpoints.map((ep) => (
              <Text
                key={ep.url}
                style={{ color: colors.textSecondary, fontSize: 12 }}
              >
                • {ep.kind}: {ep.url}
              </Text>
            ))}
            {latencyMs !== null ? (
              <Text style={{ color: colors.success, fontSize: 12, fontWeight: '600' }}>
                Response time: {latencyMs} ms
              </Text>
            ) : null}
          </>
        ) : (
          <Text style={[styles.body, { color: colors.textSecondary }]}>
            Nothing paired yet.
          </Text>
        )}

        <Pressable
          onPress={() => router.push('/onboarding/pair')}
          testID="pair-another-device-button"
          style={[styles.secondaryBtn, { borderColor: colors.accent }]}
        >
          <Text style={{ color: colors.accent, fontWeight: '700', fontSize: 13 }}>
            Pair a Handheld or Computer
          </Text>
        </Pressable>
      </View>

      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
      >
        <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
          Paired Phones ({pairedClients.length})
        </Text>
        {pairedClients.map((client) => (
          <View
            key={client.client_id}
            style={[styles.rowItem, { borderColor: colors.border }]}
          >
            <View style={{ flex: 1, gap: 2 }}>
              <Text style={{ color: colors.textPrimary, fontWeight: '700', fontSize: 13 }}>
                {client.client_name} ({client.platform.toUpperCase()})
                {client.is_self ? ' · This Phone' : ''}
              </Text>
              <Text style={{ color: colors.textSecondary, fontSize: 12 }}>
                Last seen: {formatLocalTimestamp(client.last_seen_at)}
              </Text>
            </View>
            {!client.is_self ? (
              <Text style={{ color: colors.textSecondary, fontSize: 12, flexShrink: 1 }}>
                Remove from the PC or handheld
              </Text>
            ) : null}
          </View>
        ))}

        <Pressable
          onPress={() => {
            void handleUnpairThisPhone();
          }}
          testID="unpair-this-phone-button"
          style={[styles.dangerBtn, { backgroundColor: colors.danger }]}
        >
          <Text style={[styles.dangerBtnText, { color: colors.onDanger }]}>
            {isDemoMode ? 'Exit Preview Mode' : 'Unpair This Phone'}
          </Text>
        </Pressable>
      </View>

      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
      >
        <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
          Confirmation Prompts
        </Text>
        <View style={styles.switchRow}>
          <View style={{ flex: 1, gap: 3 }}>
            <Text style={{ color: colors.textPrimary, fontWeight: '600', fontSize: 14 }}>
              Ask Before Storage & Mod Changes
            </Text>
            <Text style={[styles.body, { color: colors.textSecondary }]}>
              Unpairing, microSD formatting, save restore, Restore Saved Power Settings, and power actions always ask.
            </Text>
            <Text
              style={[styles.body, { color: colors.textSecondary }]}
              testID="confirm-key-protection-note"
            >
              {describeConfirmKeyProtection(activeCredentials)}
            </Text>
          </View>
          <Switch
            value={requireBiometrics}
            onValueChange={(next) => {
              void changeConfirmPromptPreference(next, setRequireBiometrics);
            }}
          />
        </View>
      </View>

      <LookCard />

      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
      >
        <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
          Undo & Turn Off
        </Text>
        <Text style={[styles.body, { color: colors.textSecondary }]}>
          Put the power settings back as they were, or stop phones from connecting.
        </Text>

        <Pressable
          onPress={() => {
            void handlePreviewRestoreDefaults();
          }}
          testID="restore-windows-defaults-button"
          style={[styles.secondaryBtn, { borderColor: colors.warning }]}
        >
          <Text style={{ color: colors.warning, fontWeight: '700', fontSize: 13 }}>
            Restore Saved Power Settings
          </Text>
        </Pressable>

        <Pressable
          onPress={() => {
            void handleDisableMobileListener();
          }}
          testID="emergency-disable-mobile-button"
          style={[styles.secondaryBtn, { borderColor: colors.danger }]}
        >
          <Text style={{ color: colors.danger, fontWeight: '700', fontSize: 13 }}>
            Turn Off Phone Access
          </Text>
        </Pressable>

        <Text style={[styles.undoHint, { color: colors.textSecondary }]}>
          Full local uninstall scripts on your handheld: Setup\Undo-Handheld-Mobile.ps1 removes mobile firewall rules and certificates; Setup\Undo-Handheld-Remote.ps1 disables OpenSSH.
        </Text>
      </View>

      {restorePreview ? (
        <PreviewConfirmSheet
          visible
          title={restorePreview.title}
          details={[
            {
              label: 'Settings From',
              value: 'Saved before Ally Companion changed anything',
            },
          ]}
          checklistSteps={restorePreview.changes_summary}
          rollbackNote={restorePreview.rollback_note}
          confirmLabel="Restore Saved Power Settings"
          destructive
          busy={busy}
          onCancel={() => setRestorePreview(null)}
          onConfirm={() => {
            void handleConfirmRestoreDefaults();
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
  cardTitle: {
    fontSize: 16,
    fontWeight: '700',
  },
  body: {
    fontSize: 13,
    lineHeight: 18,
  },
  rowItem: {
    flexDirection: 'row',
    alignItems: 'center',
    borderTopWidth: 1,
    paddingTop: 10,
    gap: 10,
  },
  secondaryBtn: {
    paddingVertical: 12,
    borderRadius: 12,
    borderWidth: 1,
    alignItems: 'center',
  },
  dangerBtn: {
    paddingVertical: 13,
    borderRadius: 12,
    alignItems: 'center',
  },
  dangerBtnText: {
    fontSize: 13,
    fontWeight: '700',
  },
  switchRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
  },
  undoHint: {
    fontSize: 12,
    lineHeight: 17,
  },
});
