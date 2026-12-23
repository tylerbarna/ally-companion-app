import React, { useState } from 'react';
import { useRouter } from 'expo-router';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import type { DeviceRole } from '../../api/schemas';
import { useCompanionStore } from '../../store/companionStore';
import { useThemeColors } from '../../theme/palette';

export default function OnboardingWelcomeScreen(): React.ReactElement {
  const colors = useThemeColors();
  const router = useRouter();
  const enterDemoMode = useCompanionStore((s) => s.enterDemoMode);
  const [selectedRole, setSelectedRole] = useState<DeviceRole>('handheld');

  const handlePreviewMode = async (): Promise<void> => {
    await enterDemoMode();
    router.replace('/(tabs)');
  };

  return (
    <SafeAreaView style={[styles.safe, { backgroundColor: colors.background }]}>
      <ScrollView contentContainerStyle={styles.container}>
        <View style={styles.hero}>
          <Text style={[styles.kicker, { color: colors.accent }]}>
            FOR YOUR WINDOWS HANDHELD
          </Text>
          <Text style={[styles.title, { color: colors.textPrimary }]}>
            Ally Companion
          </Text>
          <Text style={[styles.subtitle, { color: colors.textSecondary }]}>
            Back up saves, move games and add mods from your phone, over your home Wi-Fi. You need no account.
          </Text>
        </View>

        <View style={styles.section}>
          <Text style={[styles.sectionTitle, { color: colors.textPrimary }]}>
            Choose How to Connect
          </Text>

          <Pressable
            onPress={() => setSelectedRole('handheld')}
            testID="onboarding-path-handheld"
            style={[
              styles.modeCard,
              {
                backgroundColor: colors.surface,
                borderColor: selectedRole === 'handheld' ? colors.accent : colors.border,
              },
            ]}
          >
            <Text style={[styles.modeTitle, { color: colors.textPrimary }]}>
              {selectedRole === 'handheld' ? '● ' : '○ '}
              Straight to the Handheld
            </Text>
            <Text style={[styles.modeBody, { color: colors.textSecondary }]}>
              The simplest choice. Your phone talks to the handheld over your home Wi-Fi, or Tailscale if you use it.
            </Text>
          </Pressable>

          <Pressable
            onPress={() => setSelectedRole('bridge')}
            testID="onboarding-path-bridge"
            style={[
              styles.modeCard,
              {
                backgroundColor: colors.surface,
                borderColor: selectedRole === 'bridge' ? colors.accent : colors.border,
              },
            ]}
          >
            <Text style={[styles.modeTitle, { color: colors.textPrimary }]}>
              {selectedRole === 'bridge' ? '● ' : '○ '}
              Through a Home Computer
            </Text>
            <Text style={[styles.modeBody, { color: colors.textSecondary }]}>
              For when Ally Companion on your computer is already connected to the handheld. The computer has to be on.
            </Text>
          </Pressable>
        </View>

        <View
          style={[
            styles.stepsBox,
            { backgroundColor: colors.surfaceElevated, borderColor: colors.border },
          ]}
        >
          <Text style={[styles.stepsHeading, { color: colors.textPrimary }]}>
            Ready to Pair
          </Text>
          <Text style={[styles.stepsBody, { color: colors.textSecondary }]}>
            Open Ally Companion on your {selectedRole === 'handheld' ? 'handheld' : 'home computer'} and select Pair Mobile Phone to show a QR code. It works once.
          </Text>
        </View>

        <View style={styles.ctaCol}>
          <Pressable
            onPress={() =>
              router.push({
                pathname: '/onboarding/pair',
                params: { role: selectedRole },
              })
            }
            testID="onboarding-scan-qr-button"
            style={[styles.primaryBtn, { backgroundColor: colors.accent }]}
          >
            <Text style={[styles.primaryBtnText, { color: colors.onAccent }]}>Scan Pairing QR Code</Text>
          </Pressable>

          <Pressable
            onPress={() => {
              void handlePreviewMode();
            }}
            testID="onboarding-preview-mode-button"
            style={[
              styles.secondaryBtn,
              { backgroundColor: colors.surface, borderColor: colors.border },
            ]}
          >
            <Text style={[styles.secondaryBtnText, { color: colors.textPrimary }]}>
              Try Preview Mode
            </Text>
          </Pressable>
        </View>
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: {
    flex: 1,
  },
  container: {
    padding: 20,
    gap: 20,
  },
  hero: {
    gap: 8,
    paddingTop: 8,
  },
  kicker: {
    fontSize: 12,
    fontWeight: '800',
    letterSpacing: 1,
  },
  title: {
    fontSize: 30,
    fontWeight: '800',
  },
  subtitle: {
    fontSize: 15,
    lineHeight: 22,
  },
  section: {
    gap: 10,
  },
  sectionTitle: {
    fontSize: 16,
    fontWeight: '700',
  },
  modeCard: {
    borderWidth: 2,
    borderRadius: 14,
    padding: 14,
    gap: 6,
  },
  modeTitle: {
    fontSize: 15,
    fontWeight: '700',
  },
  modeBody: {
    fontSize: 13,
    lineHeight: 19,
  },
  stepsBox: {
    borderWidth: 1,
    borderRadius: 14,
    padding: 14,
    gap: 4,
  },
  stepsHeading: {
    fontSize: 14,
    fontWeight: '700',
  },
  stepsBody: {
    fontSize: 13,
    lineHeight: 19,
  },
  ctaCol: {
    gap: 12,
  },
  primaryBtn: {
    paddingVertical: 15,
    borderRadius: 14,
    alignItems: 'center',
  },
  primaryBtnText: {
    fontSize: 15,
    fontWeight: '700',
  },
  secondaryBtn: {
    paddingVertical: 14,
    borderRadius: 14,
    borderWidth: 1,
    alignItems: 'center',
  },
  secondaryBtnText: {
    fontSize: 15,
    fontWeight: '700',
  },
});
