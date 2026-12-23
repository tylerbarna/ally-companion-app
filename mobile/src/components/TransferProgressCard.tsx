import React from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import type { TransferProgressSnapshot } from '../api/transfers';
import { useThemeColors } from '../theme/palette';
import { formatMiB } from '../utils/time';

export interface TransferProgressCardProps {
  transfer: TransferProgressSnapshot;
  onPause?: () => void;
  onResume?: () => void;
  onCancel?: () => void;
}

const ROUTE_LABELS: Record<TransferProgressSnapshot['routeKind'], string> = {
  direct_lan: 'Home Wi-Fi',
  direct_tailscale: 'Tailscale',
  pc_bridge: 'PC Bridge',
  demo: 'Preview Mode',
};

export const TransferProgressCard: React.FC<TransferProgressCardProps> = ({
  transfer,
  onPause,
  onResume,
  onCancel,
}) => {
  const colors = useThemeColors();
  const pct =
    transfer.totalBytes > 0
      ? Math.min(100, Math.round((transfer.transferredBytes / transfer.totalBytes) * 100))
      : transfer.status === 'completed'
        ? 100
        : 0;
  const speedMbSec = (transfer.speedBytesPerSec / 1024 ** 2).toFixed(1);

  return (
    <View
      style={[
        styles.card,
        { backgroundColor: colors.surface, borderColor: colors.border },
      ]}
      testID={`transfer-card-${transfer.transferId}`}
    >
      <View style={styles.headerRow}>
        <Text
          style={[styles.fileName, { color: colors.textPrimary }]}
          numberOfLines={1}
        >
          {transfer.direction === 'upload' ? 'Sending' : 'Receiving'} · {transfer.fileName}
        </Text>
        <Text style={[styles.routeBadge, { color: colors.accent }]}>
          {ROUTE_LABELS[transfer.routeKind]}
        </Text>
      </View>

      <View style={[styles.track, { backgroundColor: colors.surfaceElevated }]}>
        <View
          style={[
            styles.fill,
            {
              width: `${pct}%`,
              backgroundColor:
                transfer.status === 'failed'
                  ? colors.danger
                  : transfer.status === 'completed'
                    ? colors.success
                    : colors.accent,
            },
          ]}
        />
      </View>

      <View style={styles.metaRow}>
        <Text style={[styles.metaText, { color: colors.textSecondary }]}>
          {formatMiB(transfer.transferredBytes)} / {formatMiB(transfer.totalBytes)} ({pct}%)
        </Text>
        <Text style={[styles.metaText, { color: colors.textSecondary }]}>
          {transfer.status === 'switching_network'
            ? 'Reconnecting...'
            : transfer.status === 'verifying_sha256'
              ? 'Checking the copy...'
              : `${speedMbSec} MiB/s`}
        </Text>
      </View>

      {transfer.sha256Verified ? (
        <Text style={[styles.verifiedBadge, { color: colors.success }]}>
          Done. The copy was checked.
        </Text>
      ) : null}

      {transfer.error ? (
        <Text style={[styles.errorText, { color: colors.danger }]}>
          {transfer.error}
        </Text>
      ) : null}

      {transfer.status === 'running' || transfer.status === 'paused' ? (
        <View style={styles.controlsRow}>
          {transfer.status === 'running' && onPause ? (
            <Pressable
              onPress={onPause}
              style={[styles.ctrlBtn, { borderColor: colors.border }]}
            >
              <Text style={[styles.ctrlText, { color: colors.textPrimary }]}>Pause</Text>
            </Pressable>
          ) : null}
          {transfer.status === 'paused' && onResume ? (
            <Pressable
              onPress={onResume}
              style={[styles.ctrlBtn, { borderColor: colors.accent }]}
            >
              <Text style={[styles.ctrlText, { color: colors.accent }]}>Resume</Text>
            </Pressable>
          ) : null}
          {onCancel ? (
            <Pressable
              onPress={onCancel}
              style={[styles.ctrlBtn, { borderColor: colors.danger }]}
            >
              <Text style={[styles.ctrlText, { color: colors.danger }]}>Cancel</Text>
            </Pressable>
          ) : null}
        </View>
      ) : null}
    </View>
  );
};

const styles = StyleSheet.create({
  card: {
    borderWidth: 1,
    borderRadius: 14,
    padding: 14,
    gap: 8,
  },
  headerRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    gap: 8,
  },
  fileName: {
    flex: 1,
    fontSize: 14,
    fontWeight: '700',
  },
  routeBadge: {
    fontSize: 12,
    fontWeight: '700',
  },
  track: {
    height: 8,
    borderRadius: 999,
    overflow: 'hidden',
  },
  fill: {
    height: '100%',
    borderRadius: 999,
  },
  metaRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    flexWrap: 'wrap',
    gap: 6,
  },
  metaText: {
    fontSize: 12,
  },
  verifiedBadge: {
    fontSize: 12,
    fontWeight: '700',
  },
  errorText: {
    fontSize: 12,
    fontWeight: '600',
  },
  controlsRow: {
    flexDirection: 'row',
    gap: 8,
    paddingTop: 4,
  },
  ctrlBtn: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 8,
    borderWidth: 1,
  },
  ctrlText: {
    fontSize: 12,
    fontWeight: '600',
  },
});
