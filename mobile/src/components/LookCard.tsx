import React from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useLookStore } from '../theme/lookStore';
import { findTheme, pickLook, useLook, type Brightness } from '../theme/palette';
import { PHONE_THEMES } from '../theme/themes.generated';

const GROUPS = [
  { id: 'basic', title: 'Basics' },
  { id: 'calm', title: 'Calm' },
  { id: 'fun', title: 'Fun' },
];
const BRIGHTNESS: { id: Brightness; title: string }[] = [
  { id: 'auto', title: 'Match My Phone' },
  { id: 'light', title: 'Light' },
  { id: 'dark', title: 'Dark' },
];

/** The same themes as in the computer app. Each button is drawn in its own colors. */
export const LookCard: React.FC = () => {
  const { colors, dark } = useLook();
  const themeId = useLookStore((s) => s.themeId);
  const brightness = useLookStore((s) => s.brightness);
  const setLook = useLookStore((s) => s.setLook);
  const chosen = findTheme(themeId);
  const only = !chosen.light ? 'dark' : !chosen.dark ? 'light' : '';

  return (
    <View
      style={[styles.card, { backgroundColor: colors.surface, borderColor: colors.border }]}
      testID="look-card"
    >
      <Text style={[styles.title, { color: colors.textPrimary }]}>Look</Text>
      {only ? (
        <Text style={[styles.body, { color: colors.textSecondary }]}>
          {chosen.name} is always {only}.
        </Text>
      ) : (
        <View style={styles.wrap}>
          {BRIGHTNESS.map(({ id, title }) => {
            const active = id === brightness;
            return (
              <Pressable
                key={id}
                onPress={() => setLook({ brightness: id })}
                accessibilityRole="radio"
                accessibilityState={{ checked: active }}
                testID={`look-brightness-${id}`}
                style={[
                  styles.pill,
                  {
                    backgroundColor: active ? colors.accent : colors.surfaceElevated,
                    borderColor: active ? colors.accent : colors.border,
                  },
                ]}
              >
                <Text style={[styles.name, { color: active ? colors.onAccent : colors.textPrimary }]}>
                  {active ? '✓ ' : ''}
                  {title}
                </Text>
              </Pressable>
            );
          })}
        </View>
      )}
      {GROUPS.map((group) => (
        <View key={group.id} style={styles.group}>
          <Text style={[styles.name, { color: colors.textSecondary }]}>{group.title}</Text>
          <View style={styles.wrap}>
            {PHONE_THEMES.filter((theme) => theme.group === group.id).map((theme) => {
              const active = theme.id === chosen.id;
              const own = pickLook(theme, 'auto', dark).colors;
              return (
                <Pressable
                  key={theme.id}
                  onPress={() => setLook({ themeId: theme.id })}
                  accessibilityRole="radio"
                  accessibilityState={{ checked: active }}
                  accessibilityLabel={theme.name}
                  accessibilityHint={theme.about}
                  testID={`look-theme-${theme.id}`}
                  style={[
                    styles.pill,
                    active ? styles.chosen : null,
                    { backgroundColor: own.surface, borderColor: active ? own.accent : own.border },
                  ]}
                >
                  <View style={[styles.dot, { backgroundColor: own.accent }]} />
                  <Text style={[styles.name, { color: own.textPrimary }]}>
                    {active ? '✓ ' : ''}
                    {theme.name}
                  </Text>
                </Pressable>
              );
            })}
          </View>
        </View>
      ))}
    </View>
  );
};

const styles = StyleSheet.create({
  card: { borderWidth: 1, borderRadius: 16, padding: 16, gap: 12 },
  title: { fontSize: 16, fontWeight: '700' },
  body: { fontSize: 13, lineHeight: 18 },
  group: { gap: 8 },
  wrap: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  pill: {
    minHeight: 44,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    borderWidth: 1,
    borderRadius: 12,
    paddingHorizontal: 12,
  },
  chosen: { borderWidth: 3 },
  dot: { width: 12, height: 12, borderRadius: 6 },
  name: { fontSize: 13, fontWeight: '600' },
});
