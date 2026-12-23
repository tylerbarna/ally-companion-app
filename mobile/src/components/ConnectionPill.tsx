import React from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import type { ConnectionState } from '../api/endpointResolver';
import { useThemeColors } from '../theme/palette';
import { formatRelativeAge } from '../utils/time';

export interface ConnectionPillProps {
  state: ConnectionState;
  latencyMs?: number | null;
  lastSyncedAtMs?: number | null;
  onPress?: () => void;
}

export function describeConnectionState(
  state: ConnectionState,
  lastSyncedAtMs?: number | null,
): { label: string; tone: 'success' | 'warning' | 'danger' | 'accent' } {
  switch (state) {
    case 'ONLINE_DIRECT_LAN':
      return { label: 'Connected · Home Wi-Fi', tone: 'success' };
    case 'ONLINE_DIRECT_TAILSCALE':
      return { label: 'Connected · Tailscale', tone: 'success' };
    case 'ONLINE_VIA_BRIDGE':
      return { label: 'Connected · Home Computer', tone: 'success' };
    case 'PREVIEW_DEMO':
      return { label: 'Preview Mode · Sample Data', tone: 'accent' };
    case 'HANDHELD_ASLEEP': {
      const age = formatRelativeAge(lastSyncedAtMs);
      const suffix = lastSyncedAtMs ? `Seen ${age}` : 'Offline';
      return { label: `Asleep · ${suffix}`, tone: 'warning' };
    }
    case 'NETWORK_UNAVAILABLE':
      return { label: 'No Wi-Fi', tone: 'danger' };
  }
}

export const ConnectionPill: React.FC<ConnectionPillProps> = ({
  state,
  latencyMs,
  lastSyncedAtMs,
  onPress,
}) => {
  const colors = useThemeColors();
  const { label, tone } = describeConnectionState(state, lastSyncedAtMs);

  const toneColors = {
    success: { bg: colors.successBg, fg: colors.success },
    warning: { bg: colors.warningBg, fg: colors.warning },
    danger: { bg: colors.dangerBg, fg: colors.danger },
    accent: { bg: colors.accentMuted, fg: colors.accent },
  }[tone];

  return (
    <Pressable
      onPress={onPress}
      accessibilityRole="button"
      accessibilityLabel={`Connection status: ${label}`}
      testID="connection-pill"
      style={[styles.pill, { backgroundColor: toneColors.bg }]}
    >
      <View style={[styles.dot, { backgroundColor: toneColors.fg }]} />
      <Text style={[styles.text, { color: toneColors.fg }]}>
        {label}
        {latencyMs && tone === 'success' ? ` (${latencyMs} ms)` : ''}
      </Text>
    </Pressable>
  );
};

const styles = StyleSheet.create({
  pill: {
    flexDirection: 'row',
    alignItems: 'center',
    alignSelf: 'flex-start',
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 999,
    gap: 8,
  },
  dot: {
    width: 8,
    height: 8,
    borderRadius: 4,
  },
  text: {
    fontSize: 13,
    fontWeight: '600',
  },
});
