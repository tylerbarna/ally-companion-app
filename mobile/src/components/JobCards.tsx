import React from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useCompanionStore } from '../store/companionStore';
import { useThemeColors } from '../theme/palette';

/** Long tasks started from this phone: how far they are, and how they ended. */
export const JobCards: React.FC = () => {
  const colors = useThemeColors();
  const jobs = useCompanionStore((s) => s.jobs);
  const dismissJob = useCompanionStore((s) => s.dismissJob);

  return (
    <>
      {jobs.map((job) => {
        const tone =
          job.state === 'done'
            ? colors.success
            : job.state === 'failed'
              ? colors.danger
              : job.state === 'unknown' || job.state === 'partly'
                ? colors.warning
                : colors.accent;
        return (
          <View
            key={job.jobId}
            style={[styles.card, { backgroundColor: colors.surface, borderColor: tone }]}
            testID={`job-card-${job.state}`}
            accessibilityLiveRegion="polite"
          >
            <View style={styles.row}>
              <Text style={[styles.title, { color: colors.textPrimary }]}>{job.title}</Text>
              {job.state === 'running' ? (
                <Text style={{ color: tone, fontWeight: '700', fontSize: 13 }}>{job.pct}%</Text>
              ) : (
                <Pressable onPress={() => dismissJob(job.jobId)} testID="dismiss-job-button" hitSlop={12}>
                  <Text style={{ color: colors.accent, fontWeight: '700', fontSize: 13 }}>Close</Text>
                </Pressable>
              )}
            </View>
            {job.state === 'running' ? (
              <View style={[styles.track, { backgroundColor: colors.surfaceElevated }]}>
                <View style={[styles.fill, { width: `${job.pct}%`, backgroundColor: tone }]} />
              </View>
            ) : null}
            <Text style={{ color: colors.textSecondary, fontSize: 13 }}>
              {job.state === 'done' ? '✓ ' : job.state === 'failed' ? '✕ ' : job.state === 'partly' ? '! ' : ''}
              {job.message}
            </Text>
          </View>
        );
      })}
    </>
  );
};

const styles = StyleSheet.create({
  card: { borderWidth: 1, borderRadius: 14, padding: 14, gap: 8 },
  row: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 8 },
  title: { flex: 1, fontSize: 14, fontWeight: '700' },
  track: { height: 8, borderRadius: 999, overflow: 'hidden' },
  fill: { height: '100%', borderRadius: 999 },
});
