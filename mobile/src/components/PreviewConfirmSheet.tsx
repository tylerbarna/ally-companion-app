import React from 'react';
import {
  Modal,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { useThemeColors } from '../theme/palette';

export interface PreviewDetailRow {
  label: string;
  value: string;
}

export interface PreviewConfirmSheetProps {
  visible: boolean;
  title: string;
  subtitle?: string;
  details?: PreviewDetailRow[];
  checklistTitle?: string;
  checklistSteps?: string[];
  warnings?: string[];
  blockingReason?: string | null;
  rollbackNote?: string;
  confirmLabel: string;
  destructive?: boolean;
  requiresBiometricBadge?: boolean;
  busy?: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

export const PreviewConfirmSheet: React.FC<PreviewConfirmSheetProps> = ({
  visible,
  title,
  subtitle,
  details = [],
  checklistTitle = 'What Happens',
  checklistSteps = [],
  warnings = [],
  blockingReason,
  rollbackNote,
  confirmLabel,
  destructive = false,
  requiresBiometricBadge = true,
  busy = false,
  onCancel,
  onConfirm,
}) => {
  const colors = useThemeColors();
  const canConfirm = !blockingReason && !busy;

  return (
    <Modal
      visible={visible}
      animationType="slide"
      transparent
      onRequestClose={onCancel}
    >
      <View style={styles.backdrop}>
        <View
          style={[
            styles.sheet,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
          testID="preview-confirm-sheet"
        >
          <Text style={[styles.title, { color: colors.textPrimary }]}>{title}</Text>
          {subtitle ? (
            <Text style={[styles.subtitle, { color: colors.textSecondary }]}>
              {subtitle}
            </Text>
          ) : null}

          <ScrollView style={styles.scrollArea} contentContainerStyle={styles.scrollContent}>
            {details.length > 0 ? (
              <View
                style={[
                  styles.box,
                  { backgroundColor: colors.surfaceElevated, borderColor: colors.border },
                ]}
              >
                {details.map((row) => (
                  <View key={row.label} style={styles.detailRow}>
                    <Text style={[styles.detailLabel, { color: colors.textSecondary }]}>
                      {row.label}
                    </Text>
                    <Text style={[styles.detailValue, { color: colors.textPrimary }]}>
                      {row.value}
                    </Text>
                  </View>
                ))}
              </View>
            ) : null}

            {checklistSteps.length > 0 ? (
              <View style={styles.section}>
                <Text style={[styles.sectionTitle, { color: colors.textPrimary }]}>
                  {checklistTitle}
                </Text>
                {checklistSteps.map((step, index) => (
                  <Text
                    key={`${index}_${step.slice(0, 20)}`}
                    style={[styles.stepItem, { color: colors.textSecondary }]}
                  >
                    {index + 1}. {step}
                  </Text>
                ))}
              </View>
            ) : null}

            {warnings.map((warn, index) => (
              <View
                key={`${index}_${warn.slice(0, 18)}`}
                style={[
                  styles.alertBox,
                  { backgroundColor: colors.warningBg, borderColor: colors.warning },
                ]}
              >
                <Text style={[styles.alertText, { color: colors.textPrimary }]}>
                  {warn}
                </Text>
              </View>
            ))}

            {blockingReason ? (
              <View
                style={[
                  styles.alertBox,
                  { backgroundColor: colors.dangerBg, borderColor: colors.danger },
                ]}
              >
                <Text style={[styles.blockingTitle, { color: colors.danger }]}>
                  Not Possible Yet
                </Text>
                <Text style={[styles.alertText, { color: colors.textPrimary }]}>
                  {blockingReason}
                </Text>
              </View>
            ) : null}

            {rollbackNote ? (
              <Text style={[styles.rollbackText, { color: colors.textSecondary }]}>
                {rollbackNote}
              </Text>
            ) : null}

            {requiresBiometricBadge ? (
              <Text style={[styles.biometricHint, { color: colors.accent }]}>
                Asks for Face ID, your fingerprint or your screen lock first.
              </Text>
            ) : null}
          </ScrollView>

          <View style={styles.actionsRow}>
            <Pressable
              onPress={onCancel}
              accessibilityRole="button"
              testID="preview-cancel-button"
              style={[
                styles.button,
                { backgroundColor: colors.surfaceElevated, borderColor: colors.border },
              ]}
            >
              <Text style={[styles.buttonText, { color: colors.textPrimary }]}>
                Cancel
              </Text>
            </Pressable>

            <Pressable
              onPress={onConfirm}
              disabled={!canConfirm}
              accessibilityRole="button"
              testID="preview-confirm-button"
              style={[
                styles.button,
                {
                  backgroundColor: !canConfirm
                    ? colors.surfaceElevated
                    : destructive
                      ? colors.danger
                      : colors.accent,
                },
              ]}
            >
              <Text style={[styles.buttonText, { color: !canConfirm ? colors.textSecondary : destructive ? colors.onDanger : colors.onAccent }]}>
                {busy ? 'Working...' : confirmLabel}
              </Text>
            </Pressable>
          </View>
        </View>
      </View>
    </Modal>
  );
};

const styles = StyleSheet.create({
  backdrop: {
    flex: 1,
    backgroundColor: 'rgba(15, 23, 42, 0.62)',
    justifyContent: 'flex-end',
  },
  sheet: {
    maxHeight: '86%',
    borderTopLeftRadius: 20,
    borderTopRightRadius: 20,
    borderWidth: 1,
    padding: 20,
    gap: 12,
  },
  title: {
    fontSize: 19,
    fontWeight: '700',
  },
  subtitle: {
    fontSize: 14,
    lineHeight: 19,
  },
  scrollArea: {
    maxHeight: 420,
  },
  scrollContent: {
    gap: 12,
    paddingBottom: 6,
  },
  box: {
    borderWidth: 1,
    borderRadius: 12,
    padding: 12,
    gap: 8,
  },
  detailRow: {
    gap: 2,
  },
  detailLabel: {
    fontSize: 12,
    fontWeight: '600',
  },
  detailValue: {
    fontSize: 13,
  },
  section: {
    gap: 6,
  },
  sectionTitle: {
    fontSize: 14,
    fontWeight: '700',
  },
  stepItem: {
    fontSize: 13,
    lineHeight: 18,
  },
  alertBox: {
    borderWidth: 1,
    borderRadius: 10,
    padding: 10,
    gap: 4,
  },
  blockingTitle: {
    fontSize: 13,
    fontWeight: '700',
  },
  alertText: {
    fontSize: 13,
    lineHeight: 18,
  },
  rollbackText: {
    fontSize: 12,
    lineHeight: 17,
  },
  biometricHint: {
    fontSize: 12,
    fontWeight: '600',
  },
  actionsRow: {
    flexDirection: 'row',
    gap: 10,
    paddingTop: 4,
  },
  button: {
    flex: 1,
    paddingVertical: 13,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 1,
    borderColor: 'transparent',
  },
  buttonText: {
    fontSize: 14,
    fontWeight: '700',
  },
});
