import React from 'react';
import { StyleSheet, Text, View } from 'react-native';
import type { ActiveOperationLock } from '../api/schemas';
import { useThemeColors } from '../theme/palette';
import { formatLocalTimestamp } from '../utils/time';

export interface SafetyBannerProps {
  warnings: string[];
  activeLock?: ActiveOperationLock | null;
  pinMismatchWarning?: string | null;
  isAsleepCached?: boolean;
  lastSyncedAtMs?: number | null;
}

export const SafetyBanner: React.FC<SafetyBannerProps> = ({
  warnings,
  activeLock,
  pinMismatchWarning,
  isAsleepCached,
  lastSyncedAtMs,
}) => {
  const colors = useThemeColors();

  if (
    warnings.length === 0 &&
    !activeLock &&
    !pinMismatchWarning &&
    !isAsleepCached
  ) {
    return null;
  }

  return (
    <View style={styles.stack} testID="safety-banner">
      {pinMismatchWarning ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.dangerBg, borderColor: colors.danger },
          ]}
        >
          <Text style={[styles.heading, { color: colors.danger }]}>
            This May Not Be Your Handheld
          </Text>
          <Text style={[styles.body, { color: colors.textPrimary }]}>
            A device answered, but its security fingerprint is not the one you paired with, so nothing was sent. If you reinstalled Ally Companion there, pair again in Settings.
          </Text>
        </View>
      ) : null}

      {activeLock ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.accentMuted, borderColor: colors.accent },
          ]}
        >
          <Text style={[styles.heading, { color: colors.accent }]}>
            The Handheld Is Busy
          </Text>
          <Text style={[styles.body, { color: colors.textPrimary }]}>
            A task started at {formatLocalTimestamp(activeLock.started_at)}. You can make other changes when it is done.
          </Text>
        </View>
      ) : null}

      {isAsleepCached ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.warningBg, borderColor: colors.warning },
          ]}
        >
          <Text style={[styles.heading, { color: colors.warning }]}>
            The Handheld Is Asleep or Offline
          </Text>
          <Text style={[styles.body, { color: colors.textPrimary }]}>
            This is what it looked like
            {lastSyncedAtMs ? ` at ${formatLocalTimestamp(lastSyncedAtMs)}` : ' last time'}. Press its power button to wake it.
          </Text>
        </View>
      ) : null}

      {warnings.map((warning, idx) => (
        <View
          key={`${idx}_${warning.slice(0, 24)}`}
          style={[
            styles.card,
            { backgroundColor: colors.warningBg, borderColor: colors.warning },
          ]}
        >
          <Text style={[styles.body, { color: colors.textPrimary }]}>{warning}</Text>
        </View>
      ))}
    </View>
  );
};

const styles = StyleSheet.create({
  stack: {
    gap: 10,
    marginVertical: 8,
  },
  card: {
    borderWidth: 1,
    borderRadius: 12,
    padding: 12,
    gap: 4,
  },
  heading: {
    fontSize: 14,
    fontWeight: '700',
  },
  body: {
    fontSize: 13,
    lineHeight: 18,
  },
});
