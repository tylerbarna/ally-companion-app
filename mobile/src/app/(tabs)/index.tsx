import React, { useEffect } from 'react';
import { useRootNavigationState, useRouter } from 'expo-router';
import {
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { ConnectionPill } from '../../components/ConnectionPill';
import { JobCards } from '../../components/JobCards';
import { SafetyBanner } from '../../components/SafetyBanner';
import { useCompanionStore } from '../../store/companionStore';
import { useThemeColors } from '../../theme/palette';
import { formatGiB, formatLocalTimestamp } from '../../utils/time';

export default function OverviewScreen(): React.ReactElement {
  const colors = useThemeColors();
  const router = useRouter();
  // Changing screens before the navigator has started is an error that leaves the app blank.
  const navigationReady = Boolean(useRootNavigationState()?.key);

  const isDemoMode = useCompanionStore((s) => s.isDemoMode);
  const profiles = useCompanionStore((s) => s.profiles);
  const activeDeviceId = useCompanionStore((s) => s.activeDeviceId);
  const connectionState = useCompanionStore((s) => s.connectionState);
  const latencyMs = useCompanionStore((s) => s.latencyMs);
  const pinMismatchWarning = useCompanionStore((s) => s.pinMismatchWarning);
  const isRefreshing = useCompanionStore((s) => s.isRefreshing);
  const selectDevice = useCompanionStore((s) => s.selectDevice);
  const probeAndRefreshAll = useCompanionStore((s) => s.probeAndRefreshAll);
  const snapshots = useCompanionStore((s) => s.getActiveSnapshots());
  const nothingPaired = !isDemoMode && profiles.length === 0;

  useEffect(() => {
    if (!navigationReady) {
      return;
    }
    if (nothingPaired) {
      router.replace('/onboarding');
      return;
    }
    if (!snapshots.overview) {
      void probeAndRefreshAll();
    }
  }, [navigationReady, nothingPaired, probeAndRefreshAll, router, snapshots.overview]);

  // Android can crash when a page with pull-to-refresh is replaced in the moment it is first drawn.
  if (nothingPaired) {
    return <View style={[styles.screen, { backgroundColor: colors.background }]} />;
  }

  const overview = snapshots.overview;
  const isAsleep =
    connectionState === 'HANDHELD_ASLEEP' || connectionState === 'NETWORK_UNAVAILABLE';

  return (
    <ScrollView
      style={[styles.screen, { backgroundColor: colors.background }]}
      contentContainerStyle={styles.content}
      testID="overview-screen"
      refreshControl={
        <RefreshControl
          refreshing={isRefreshing}
          onRefresh={() => {
            void probeAndRefreshAll();
          }}
        />
      }
    >
      <View style={styles.topRow}>
        <ConnectionPill
          state={connectionState}
          latencyMs={latencyMs}
          lastSyncedAtMs={snapshots.lastSyncedAtMs}
          onPress={() => {
            void probeAndRefreshAll();
          }}
        />

        {!isDemoMode && profiles.length > 1 ? (
          <View style={styles.switcherRow}>
            {profiles.map((prof) => {
              const active = prof.deviceId === activeDeviceId;
              return (
                <Pressable
                  key={prof.deviceId}
                  onPress={() => {
                    void selectDevice(prof.deviceId);
                  }}
                  style={[
                    styles.deviceChip,
                    {
                      backgroundColor: active ? colors.accent : colors.surface,
                      borderColor: active ? colors.accent : colors.border,
                    },
                  ]}
                >
                  <Text
                    style={{
                      color: active ? colors.onAccent : colors.textPrimary,
                      fontSize: 12,
                      fontWeight: '600',
                    }}
                  >
                    {prof.deviceName}
                  </Text>
                </Pressable>
              );
            })}
          </View>
        ) : null}
      </View>

      <JobCards />
      <SafetyBanner
        warnings={overview?.warnings ?? []}
        activeLock={overview?.active_lock ?? null}
        pinMismatchWarning={pinMismatchWarning}
        isAsleepCached={isAsleep}
        lastSyncedAtMs={snapshots.lastSyncedAtMs}
      />

      {overview ? (
        <>
          <View
            style={[
              styles.card,
              { backgroundColor: colors.surface, borderColor: colors.border },
            ]}
            testID="overview-hardware-card"
          >
            <View style={styles.cardHeaderRow}>
              <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
                {overview.hardware.friendly_name}
              </Text>
              {isAsleep ? (
                <Text style={[styles.cachedBadge, { color: colors.warning }]}>
                  Cached
                </Text>
              ) : null}
            </View>
            <Text style={[styles.metaLine, { color: colors.textSecondary }]}>
              {overview.hardware.cpu} · {formatGiB(overview.hardware.ram_total_bytes)} RAM
            </Text>
            <Text style={[styles.metaLine, { color: colors.textSecondary }]}>
              {overview.hardware.os_caption} (Build {overview.hardware.os_build})
            </Text>
            <View style={styles.batteryRow}>
              <Text style={[styles.batteryValue, { color: colors.textPrimary }]}>
                Battery {overview.system.battery_percent}%
              </Text>
              <Text
                style={[
                  styles.powerBadge,
                  {
                    color: overview.system.on_ac_power ? colors.success : colors.textSecondary,
                  },
                ]}
              >
                {overview.system.on_ac_power ? 'Plugged in' : 'On battery'}
              </Text>
            </View>
          </View>

          <View style={styles.quickGrid}>
            <Pressable
              onPress={() => router.push('/(tabs)/saves')}
              disabled={isAsleep}
              testID="quick-action-backup-saves"
              style={[
                styles.quickTile,
                {
                  backgroundColor: colors.surface,
                  borderColor: colors.border,
                  opacity: isAsleep ? 0.55 : 1,
                },
              ]}
            >
              <Text style={[styles.quickTitle, { color: colors.textPrimary }]}>
                Back Up Saves
              </Text>
              <Text style={[styles.quickSub, { color: colors.textSecondary }]}>
                {isAsleep ? 'Wake the handheld first' : 'Keep a copy'}
              </Text>
            </Pressable>

            <Pressable
              onPress={() => router.push('/(tabs)/storage')}
              testID="quick-action-move-game"
              style={[
                styles.quickTile,
                { backgroundColor: colors.surface, borderColor: colors.border },
              ]}
            >
              <Text style={[styles.quickTitle, { color: colors.textPrimary }]}>
                Move a Game
              </Text>
              <Text style={[styles.quickSub, { color: colors.textSecondary }]}>
                Between drives
              </Text>
            </Pressable>

            <Pressable
              onPress={() =>
                router.push({
                  pathname: '/(tabs)/storage',
                  params: { subtab: 'transfer' },
                })
              }
              testID="quick-action-send-file"
              style={[
                styles.quickTile,
                { backgroundColor: colors.surface, borderColor: colors.border },
              ]}
            >
              <Text style={[styles.quickTitle, { color: colors.textPrimary }]}>
                Send File to Ally
              </Text>
              <Text style={[styles.quickSub, { color: colors.textSecondary }]}>
                4 MiB resumable upload
              </Text>
            </Pressable>

            <Pressable
              onPress={() => router.push('/(tabs)/controls')}
              disabled={isAsleep}
              testID="quick-action-hibernate"
              style={[
                styles.quickTile,
                {
                  backgroundColor: colors.surface,
                  borderColor: colors.border,
                  opacity: isAsleep ? 0.55 : 1,
                },
              ]}
            >
              <Text style={[styles.quickTitle, { color: colors.textPrimary }]}>
                Rescue, Travel & Power
              </Text>
              <Text style={[styles.quickSub, { color: colors.textSecondary }]}>
                {isAsleep ? 'Already asleep' : 'Unstick game, travel check & hibernate'}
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
              Storage
            </Text>
            {overview.environment.volumes.map((vol) => {
              const usedBytes = Math.max(0, vol.total_bytes - vol.free_bytes);
              const usedPct =
                vol.total_bytes > 0
                  ? Math.min(100, Math.round((usedBytes / vol.total_bytes) * 100))
                  : 0;
              return (
                <View key={vol.drive} style={styles.volumeBlock}>
                  <View style={styles.volumeHeader}>
                    <Text style={[styles.volumeName, { color: colors.textPrimary }]}>
                      {vol.drive} ({vol.label || 'Volume'}) · {vol.filesystem}
                    </Text>
                    <Text style={[styles.volumeFree, { color: colors.textSecondary }]}>
                      {formatGiB(vol.free_bytes)} free of {formatGiB(vol.total_bytes)}
                    </Text>
                  </View>
                  <View
                    style={[styles.barTrack, { backgroundColor: colors.surfaceElevated }]}
                  >
                    <View
                      style={[
                        styles.barFill,
                        {
                          width: `${usedPct}%`,
                          backgroundColor: usedPct > 90 ? colors.danger : colors.accent,
                        },
                      ]}
                    />
                  </View>
                </View>
              );
            })}
          </View>

          <View
            style={[
              styles.card,
              { backgroundColor: colors.surface, borderColor: colors.border },
            ]}
          >
            <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
              Windows & Power
            </Text>
            <View style={styles.postureList}>
              <Text style={[styles.postureItem, { color: colors.textSecondary }]}>
                Antivirus:{' '}
                <Text style={{ color: overview.system.antivirus_enabled ? colors.success : colors.danger, fontWeight: '700' }}>
                  {overview.system.antivirus_enabled ? 'On' : 'Off'}
                </Text>
              </Text>
              <Text style={[styles.postureItem, { color: colors.textSecondary }]}>
                Real-time protection:{' '}
                <Text style={{ color: overview.system.realtime_protection_enabled ? colors.success : colors.danger, fontWeight: '700' }}>
                  {overview.system.realtime_protection_enabled ? 'On' : 'Off'}
                </Text>
              </Text>
              <Text style={[styles.postureItem, { color: colors.textSecondary }]}>
                Power button:{' '}
                <Text style={{ color: overview.system.all_schemes_hibernate ? colors.success : colors.warning, fontWeight: '700' }}>
                  {overview.system.all_schemes_hibernate ? 'Hibernates' : 'Does not hibernate'}
                </Text>
              </Text>
              <Text style={[styles.postureItem, { color: colors.textSecondary }]}>
                Windows Fast Startup:{' '}
                <Text style={{ color: colors.textPrimary, fontWeight: '600' }}>
                  {overview.system.fast_startup_enabled ? 'On' : 'Off'}
                </Text>
              </Text>
              <Text style={[styles.postureItem, { color: colors.textSecondary }]}>
                Paired phones: {overview.system.paired_phones_count}
              </Text>
              {snapshots.lastSyncedAtMs ? (
                <Text style={[styles.syncTimestamp, { color: colors.textSecondary }]}>
                  Updated: {formatLocalTimestamp(snapshots.lastSyncedAtMs)}
                </Text>
              ) : null}
            </View>
          </View>
        </>
      ) : (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
        >
          <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
            Connecting to Handheld...
          </Text>
          <Text style={[styles.metaLine, { color: colors.textSecondary }]}>
            Pull down to try again.
          </Text>
        </View>
      )}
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
  topRow: {
    gap: 10,
  },
  switcherRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  deviceChip: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 999,
    borderWidth: 1,
  },
  card: {
    borderWidth: 1,
    borderRadius: 16,
    padding: 16,
    gap: 10,
  },
  cardHeaderRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
  },
  cardTitle: {
    fontSize: 17,
    fontWeight: '700',
  },
  cachedBadge: {
    fontSize: 12,
    fontWeight: '700',
  },
  metaLine: {
    fontSize: 13,
    lineHeight: 18,
  },
  batteryRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingTop: 4,
  },
  batteryValue: {
    fontSize: 15,
    fontWeight: '700',
  },
  powerBadge: {
    fontSize: 13,
    fontWeight: '600',
  },
  quickGrid: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 10,
  },
  quickTile: {
    width: '48%',
    borderWidth: 1,
    borderRadius: 14,
    padding: 14,
    gap: 4,
  },
  quickTitle: {
    fontSize: 14,
    fontWeight: '700',
  },
  quickSub: {
    fontSize: 12,
  },
  volumeBlock: {
    gap: 6,
  },
  volumeHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    flexWrap: 'wrap',
    gap: 4,
  },
  volumeName: {
    fontSize: 14,
    fontWeight: '600',
  },
  volumeFree: {
    fontSize: 12,
  },
  barTrack: {
    height: 8,
    borderRadius: 999,
    overflow: 'hidden',
  },
  barFill: {
    height: '100%',
    borderRadius: 999,
  },
  postureList: {
    gap: 6,
  },
  postureItem: {
    fontSize: 13,
  },
  syncTimestamp: {
    fontSize: 12,
    paddingTop: 4,
  },
});
