import React, { useRef, useState } from 'react';
import {
  CameraView,
  useCameraPermissions,
  type BarcodeScanningResult,
} from 'expo-camera';
import { useLocalSearchParams, useRouter } from 'expo-router';
import {
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from 'react-native';
import { PairingReplacesExistingError, completeQrPairingHandshake } from '../../api/client';
import type { DeviceRole } from '../../api/schemas';
import {
  parsePairingQrUri,
  validateManualPairingCodeInput,
  type ParsedPairingQrPayload,
} from '../../security/ed25519Auth';
import { changeConfirmPromptPreference, confirmWithBiometrics } from '../../security/biometrics';
import { useCompanionStore } from '../../store/companionStore';
import { useThemeColors } from '../../theme/palette';

type HandshakeStage =
  | 'idle'
  | 'connecting_pinned_tls'
  | 'exchanging_ed25519_key'
  | 'saving_credentials';

export default function PairDeviceScreen(): React.ReactElement {
  const colors = useThemeColors();
  const router = useRouter();
  const params = useLocalSearchParams<{ role?: string }>();
  const initialRole: DeviceRole = params.role === 'bridge' ? 'bridge' : 'handheld';

  const registerPairedDevice = useCompanionStore((s) => s.registerPairedDevice);
  const profiles = useCompanionStore((s) => s.profiles);
  const requireBiometrics = useCompanionStore((s) => s.requireBiometricsForMutations);
  const setRequireBiometrics = useCompanionStore((s) => s.setRequireBiometrics);

  const [permission, requestPermission] = useCameraPermissions();
  const [torchOn, setTorchOn] = useState(false);
  const [manualMode, setManualMode] = useState(false);
  const [host, setHost] = useState('');
  const [port, setPort] = useState(initialRole === 'bridge' ? '8767' : '8766');
  const [setupCode, setSetupCode] = useState('');
  const [spkiInput, setSpkiInput] = useState('');
  const [clientLabel, setClientLabel] = useState(
    Platform.OS === 'android' ? 'Android Phone' : 'iPhone',
  );
  const [stage, setStage] = useState<HandshakeStage>('idle');
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [replacePrompt, setReplacePrompt] = useState<{
    payload: ParsedPairingQrPayload;
    message: string;
  } | null>(null);
  const scanLockRef = useRef(false);

  const runPairingExchange = async (
    payload: ParsedPairingQrPayload,
    allowReplace = false,
  ): Promise<void> => {
    setErrorMsg(null);
    setReplacePrompt(null);
    setStage('connecting_pinned_tls');
    try {
      setStage('exchanging_ed25519_key');
      const result = await completeQrPairingHandshake({
        qr: payload,
        clientName: clientLabel.trim() || 'Mobile Companion',
        platform: Platform.OS === 'android' ? 'android' : 'ios',
        allowReplace,
        knownPairings: profiles.flatMap((p) =>
          p.endpoints.map((ep) => ({ deviceId: p.deviceId, spkiSha256: ep.spkiSha256 })),
        ),
      });
      setStage('saving_credentials');
      await registerPairedDevice(
        {
          deviceId: result.response.device_id,
          deviceName: result.response.device_name,
          role: result.response.role,
          endpoints: result.endpoints,
          lastSyncedAtMs: Date.now(),
        },
        result.credentials,
      );
      router.replace('/(tabs)');
    } catch (err) {
      setStage('idle');
      if (err instanceof PairingReplacesExistingError) {
        // Keep the scan lock so the camera does not restart pairing behind this question.
        setReplacePrompt({ payload, message: err.message });
        return;
      }
      scanLockRef.current = false;
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmReplace = async (): Promise<void> => {
    if (!replacePrompt) return;
    const auth = await confirmWithBiometrics({
      action: 'replace_pairing',
      promptMessage: 'Replace the existing pairing',
    });
    if (auth.confirmed) {
      await runPairingExchange(replacePrompt.payload, true);
    }
  };

  const handleCancelReplace = (): void => {
    setReplacePrompt(null);
    scanLockRef.current = false;
  };

  const handleBarcodeScanned = (scan: BarcodeScanningResult): void => {
    if (scanLockRef.current || stage !== 'idle') {
      return;
    }
    scanLockRef.current = true;
    try {
      const parsed = parsePairingQrUri(scan.data);
      void runPairingExchange(parsed);
    } catch (err) {
      scanLockRef.current = false;
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  };

  const handleManualPair = (): void => {
    try {
      const parsed = validateManualPairingCodeInput({
        host,
        port,
        setupCode,
        spkiSha256: spkiInput,
        role: initialRole,
      });
      void runPairingExchange(parsed);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <ScrollView
      style={[styles.screen, { backgroundColor: colors.background }]}
      contentContainerStyle={styles.content}
      testID="pair-device-screen"
    >
      <View style={styles.modeToggleRow}>
        <Pressable
          onPress={() => setManualMode(false)}
          testID="pair-tab-qr"
          style={[
            styles.segmentBtn,
            {
              backgroundColor: !manualMode ? colors.accent : colors.surface,
              borderColor: !manualMode ? colors.accent : colors.border,
            },
          ]}
        >
          <Text style={{ color: !manualMode ? colors.onAccent : colors.textPrimary, fontWeight: '700' }}>
            Scan QR Code
          </Text>
        </Pressable>

        <Pressable
          onPress={() => setManualMode(true)}
          testID="pair-tab-manual"
          style={[
            styles.segmentBtn,
            {
              backgroundColor: manualMode ? colors.accent : colors.surface,
              borderColor: manualMode ? colors.accent : colors.border,
            },
          ]}
        >
          <Text style={{ color: manualMode ? colors.onAccent : colors.textPrimary, fontWeight: '700' }}>
            8-Char Setup Code
          </Text>
        </Pressable>
      </View>

      {!manualMode ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
        >
          {permission?.granted ? (
            <View style={styles.cameraWrapper}>
              <CameraView
                style={styles.camera}
                facing="back"
                enableTorch={torchOn}
                barcodeScannerSettings={{ barcodeTypes: ['qr'] }}
                onBarcodeScanned={handleBarcodeScanned}
              />
              <Pressable
                onPress={() => setTorchOn((v) => !v)}
                style={[styles.torchBtn, { backgroundColor: colors.surfaceElevated }]}
              >
                <Text style={{ color: colors.textPrimary, fontWeight: '600', fontSize: 12 }}>
                  {torchOn ? 'Turn Off Torch' : 'Turn On Torch'}
                </Text>
              </Pressable>
            </View>
          ) : (
            <View style={styles.permissionBox}>
              <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
                Camera Access for QR Pairing
              </Text>
              <Text style={[styles.bodyText, { color: colors.textSecondary }]}>
                Point your camera at the QR code shown in Ally Companion, or switch to the 8-character setup code tab above.
              </Text>
              <Pressable
                onPress={() => {
                  void requestPermission();
                }}
                testID="request-camera-permission-button"
                style={[styles.primaryBtn, { backgroundColor: colors.accent }]}
              >
                <Text style={[styles.primaryBtnText, { color: colors.onAccent }]}>Allow Camera Access</Text>
              </Pressable>
            </View>
          )}
        </View>
      ) : (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
        >
          <Text style={[styles.cardTitle, { color: colors.textPrimary }]}>
            Enter Setup Code Manually
          </Text>
          <Text style={[styles.bodyText, { color: colors.textSecondary }]}>
            Copy these from below the QR code. The address and the security fingerprint are under Technical details there, on your {initialRole === 'bridge' ? 'home computer' : 'handheld'}.
          </Text>

          <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
            Address
          </Text>
          <TextInput
            value={host}
            onChangeText={setHost}
            placeholder="192.168.1.50"
            placeholderTextColor={colors.textSecondary}
            autoCapitalize="none"
            autoCorrect={false}
            testID="manual-host-input"
            style={[
              styles.input,
              { color: colors.textPrimary, borderColor: colors.border },
            ]}
          />

          <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
            Port
          </Text>
          <TextInput
            value={port}
            onChangeText={setPort}
            keyboardType="number-pad"
            testID="manual-port-input"
            style={[
              styles.input,
              { color: colors.textPrimary, borderColor: colors.border },
            ]}
          />

          <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
            8-Character Setup Code
          </Text>
          <TextInput
            value={setupCode}
            onChangeText={setSetupCode}
            placeholder="ABCD-EFGH"
            placeholderTextColor={colors.textSecondary}
            autoCapitalize="characters"
            autoCorrect={false}
            testID="manual-code-input"
            style={[
              styles.input,
              { color: colors.textPrimary, borderColor: colors.border },
            ]}
          />

          <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
            Security Fingerprint
          </Text>
          <TextInput
            value={spkiInput}
            onChangeText={setSpkiInput}
            placeholder="43 letters and numbers"
            placeholderTextColor={colors.textSecondary}
            autoCapitalize="none"
            autoCorrect={false}
            testID="manual-spki-input"
            style={[
              styles.input,
              { color: colors.textPrimary, borderColor: colors.border },
            ]}
          />

          <Pressable
            onPress={handleManualPair}
            disabled={stage !== 'idle'}
            testID="manual-pair-submit-button"
            style={[styles.primaryBtn, { backgroundColor: colors.accent }]}
          >
            <Text style={[styles.primaryBtnText, { color: colors.onAccent }]}>Verify Fingerprint & Pair</Text>
          </Pressable>
        </View>
      )}

      <View
        style={[
          styles.card,
          { backgroundColor: colors.surface, borderColor: colors.border },
        ]}
      >
        <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
          Name for This Phone
        </Text>
        <TextInput
          value={clientLabel}
          onChangeText={setClientLabel}
          style={[
            styles.input,
            { color: colors.textPrimary, borderColor: colors.border },
          ]}
        />

        <View style={styles.switchRow}>
          <View style={styles.switchTextCol}>
            <Text style={[styles.switchTitle, { color: colors.textPrimary }]}>
              Ask Before Making Changes
            </Text>
            <Text style={[styles.bodyText, { color: colors.textSecondary }]}>
              Asks for Face ID, your fingerprint or your screen lock before it moves games, restores saves or erases a card.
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

      {stage !== 'idle' ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.accentMuted, borderColor: colors.accent },
          ]}
        >
          <Text style={[styles.cardTitle, { color: colors.accent }]}>
            Pairing
          </Text>
          <Text style={[styles.bodyText, { color: colors.textPrimary }]}>
            1. Checking this is the right device{' '}
            {stage !== 'connecting_pinned_tls' ? '✓' : '...'}
          </Text>
          <Text style={[styles.bodyText, { color: colors.textPrimary }]}>
            2. Introducing this phone{' '}
            {stage === 'saving_credentials' ? '✓' : '...'}
          </Text>
          <Text style={[styles.bodyText, { color: colors.textPrimary }]}>
            3. Saving the pairing on this phone...
          </Text>
        </View>
      ) : null}

      {replacePrompt ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.dangerBg, borderColor: colors.danger },
          ]}
          testID="replace-pairing-card"
        >
          <Text style={[styles.cardTitle, { color: colors.danger }]}>Already Paired</Text>
          <Text style={[styles.bodyText, { color: colors.textPrimary }]}>
            {replacePrompt.message}
          </Text>
          <Pressable
            onPress={() => {
              void handleConfirmReplace();
            }}
            testID="replace-pairing-confirm"
            style={[styles.primaryBtn, { backgroundColor: colors.danger }]}
          >
            <Text style={[styles.primaryBtnText, { color: colors.onDanger }]}>Replace Pairing</Text>
          </Pressable>
          <Pressable
            onPress={handleCancelReplace}
            testID="replace-pairing-cancel"
            style={[styles.primaryBtn, { backgroundColor: colors.surfaceElevated }]}
          >
            <Text style={[styles.primaryBtnText, { color: colors.textPrimary }]}>
              Keep Existing Pairing
            </Text>
          </Pressable>
        </View>
      ) : null}

      {errorMsg ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.dangerBg, borderColor: colors.danger },
          ]}
        >
          <Text style={[styles.cardTitle, { color: colors.danger }]}>
            Pairing Did Not Work
          </Text>
          <Text style={[styles.bodyText, { color: colors.textPrimary }]}>
            {errorMsg}
          </Text>
        </View>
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
  modeToggleRow: {
    flexDirection: 'row',
    gap: 10,
  },
  segmentBtn: {
    flex: 1,
    paddingVertical: 11,
    borderRadius: 12,
    borderWidth: 1,
    alignItems: 'center',
  },
  card: {
    borderWidth: 1,
    borderRadius: 16,
    padding: 16,
    gap: 10,
  },
  cameraWrapper: {
    gap: 10,
  },
  camera: {
    width: '100%',
    height: 270,
    borderRadius: 12,
    overflow: 'hidden',
  },
  torchBtn: {
    alignSelf: 'center',
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 999,
  },
  permissionBox: {
    gap: 10,
    paddingVertical: 12,
  },
  cardTitle: {
    fontSize: 16,
    fontWeight: '700',
  },
  bodyText: {
    fontSize: 13,
    lineHeight: 18,
  },
  fieldLabel: {
    fontSize: 12,
    fontWeight: '600',
  },
  input: {
    borderWidth: 1,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    fontSize: 14,
  },
  primaryBtn: {
    paddingVertical: 13,
    borderRadius: 12,
    alignItems: 'center',
    marginTop: 4,
  },
  primaryBtnText: {
    fontSize: 14,
    fontWeight: '700',
  },
  switchRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 12,
    paddingTop: 4,
  },
  switchTextCol: {
    flex: 1,
    gap: 3,
  },
  switchTitle: {
    fontSize: 14,
    fontWeight: '700',
  },
});
