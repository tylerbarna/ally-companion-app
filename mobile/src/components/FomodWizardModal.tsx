import React, { useEffect, useState } from 'react';
import {
  Modal,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import type { FomodGroup, FomodStep } from '../api/schemas';
import { useThemeColors } from '../theme/palette';
import { fomodGroupsNow, nextFomodStep, type FomodSelections } from '../utils/fomodRules';

const HINTS: Record<FomodGroup['type'], string> = {
  SelectExactlyOne: 'Choose one',
  SelectAtMostOne: 'Choose one, or none',
  SelectAtLeastOne: 'Choose at least one',
  SelectAny: 'Choose any you like',
  SelectAll: 'All of these are added',
};

const usableOptions = (group: FomodGroup): FomodGroup['options'] =>
  group.options.filter((o) => o.type_descriptor !== 'NotUsable');

function usualChoice(group: FomodGroup): string[] {
  const usable = usableOptions(group);
  const needed = usable.filter((o) => o.type_descriptor === 'Required');
  const suggested = usable.filter((o) => o.recommended);
  let picks = [...needed, ...suggested.filter((o) => !needed.includes(o))];
  if (group.type === 'SelectAll') picks = usable;
  if (group.type === 'SelectExactlyOne' || group.type === 'SelectAtLeastOne') {
    picks = picks.length > 0 ? picks : usable.slice(0, 1);
  }
  if (group.type === 'SelectExactlyOne' || group.type === 'SelectAtMostOne') picks = picks.slice(0, 1);
  return picks.map((o) => o.id);
}

export function buildDefaultFomodSelections(steps: FomodStep[]): FomodSelections {
  return Object.fromEntries(steps.flatMap((step) => step.groups.map((g) => [g.id, usualChoice(g)])));
}

/** Goes to a step: keeps the answers that still fit, and fills in the usual ones for the rest. */
export function openFomodStep(steps: FomodStep[], selections: FomodSelections, index: number): FomodSelections {
  const next = { ...selections };
  for (const group of fomodGroupsNow(steps, selections, index)) {
    const usable = usableOptions(group);
    const kept = selections[group.id]?.filter((id) => usable.some((o) => o.id === id));
    const needed = usable.filter((o) => o.type_descriptor === 'Required' && !kept?.includes(o.id)).map((o) => o.id);
    const single = group.type === 'SelectExactlyOne' || group.type === 'SelectAtMostOne';
    const answered = kept && !(kept.length === 0 && group.type === 'SelectExactlyOne') && !(single && needed.length > 0);
    next[group.id] = answered ? [...kept, ...needed] : usualChoice(group);
  }
  return next;
}

export function validateFomodStepSelections(
  step: FomodStep,
  selections: Record<string, string[]>,
): string | null {
  for (const group of step.groups) {
    const usable = usableOptions(group);
    if (usable.length === 0) continue;
    const picked = selections[group.id] ?? [];
    if (group.type === 'SelectExactlyOne' && picked.length !== 1) {
      return `Choose exactly one option in "${group.name}".`;
    }
    if (group.type === 'SelectAtLeastOne' && picked.length < 1) {
      return `Choose at least one option in "${group.name}".`;
    }
    if (group.type === 'SelectAtMostOne' && picked.length > 1) {
      return `Choose at most one option in "${group.name}".`;
    }
    if (group.type === 'SelectAll' && picked.length !== usable.length) {
      return `All required options in "${group.name}" must stay selected.`;
    }
  }
  return null;
}

export interface FomodWizardModalProps {
  visible: boolean;
  archiveName: string;
  steps: FomodStep[];
  onCancel: () => void;
  onComplete: (choices: Record<string, string[]>) => void;
}

export const FomodWizardModal: React.FC<FomodWizardModalProps> = ({
  visible,
  archiveName,
  steps,
  onCancel,
  onComplete,
}) => {
  const colors = useThemeColors();
  const [stepIndex, setStepIndex] = useState(-1);
  const [selections, setSelections] = useState<FomodSelections>({});

  const goTo = (index: number, from: FomodSelections): void => {
    setStepIndex(index);
    setSelections(index < 0 ? from : openFomodStep(steps, from, index));
  };

  useEffect(() => {
    goTo(nextFomodStep(steps, {}, -1, 1), {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [steps, visible]);

  if (!steps[stepIndex]) {
    return null;
  }
  const currentStep = { ...steps[stepIndex], groups: fomodGroupsNow(steps, selections, stepIndex) };

  const validationError = validateFomodStepSelections(currentStep, selections);
  const after = nextFomodStep(steps, selections, stepIndex, 1);
  const before = nextFomodStep(steps, selections, stepIndex, -1);
  let stepNumber = 1;
  for (let i = before; i >= 0; i = nextFomodStep(steps, selections, i, -1)) stepNumber += 1;

  const toggleOption = (group: FomodGroup, optionId: string): void => {
    const kind = group.options.find((o) => o.id === optionId)?.type_descriptor;
    if (group.type === 'SelectAll' || kind === 'Required' || kind === 'NotUsable') {
      return;
    }
    setSelections((prev) => {
      const current = prev[group.id] ?? [];
      if (group.type === 'SelectExactlyOne') {
        return { ...prev, [group.id]: [optionId] };
      }
      if (group.type === 'SelectAtMostOne') {
        const next = current.includes(optionId) ? [] : [optionId];
        return { ...prev, [group.id]: next };
      }
      const next = current.includes(optionId)
        ? current.filter((id) => id !== optionId)
        : [...current, optionId];
      return { ...prev, [group.id]: next };
    });
  };

  return (
    <Modal visible={visible} animationType="slide" transparent onRequestClose={onCancel}>
      <View style={styles.backdrop}>
        <View
          style={[
            styles.card,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
          testID="fomod-wizard-modal"
        >
          <Text style={[styles.title, { color: colors.textPrimary }]}>
            Choose Options · {archiveName}
          </Text>
          <Text style={[styles.stepMeta, { color: colors.textSecondary }]}>
            Step {stepNumber}: {currentStep.name}
          </Text>

          <ScrollView style={styles.scrollArea} contentContainerStyle={styles.scrollContent}>
            {currentStep.groups.map((group) => {
              const chosen = selections[group.id] ?? [];
              return (
                <View
                  key={group.id}
                  style={[
                    styles.groupBox,
                    { backgroundColor: colors.surfaceElevated, borderColor: colors.border },
                  ]}
                >
                  <Text style={[styles.groupTitle, { color: colors.textPrimary }]}>
                    {group.name}
                  </Text>
                  <Text style={[styles.optionDesc, { color: colors.textSecondary }]}>{HINTS[group.type]}</Text>
                  {group.options.map((opt) => {
                    const selected = chosen.includes(opt.id);
                    const fits = opt.type_descriptor !== 'NotUsable';
                    return (
                      <Pressable
                        key={opt.id}
                        onPress={() => toggleOption(group, opt.id)}
                        testID={`fomod-option-${opt.id}`}
                        disabled={!fits}
                        style={[
                          styles.optionRow,
                          {
                            borderColor: selected ? colors.accent : colors.border,
                            backgroundColor: selected ? colors.accentMuted : colors.surface,
                            opacity: fits ? 1 : 0.5,
                          },
                        ]}
                      >
                        <View style={styles.optionTextCol}>
                          <Text style={[styles.optionName, { color: colors.textPrimary }]}>
                            {selected ? '● ' : '○ '}
                            {opt.name}
                          </Text>
                          <Text
                            style={[styles.optionDesc, { color: colors.textSecondary }]}
                          >
                            {fits ? opt.description : 'Does not fit your other choices.'}
                          </Text>
                        </View>
                      </Pressable>
                    );
                  })}
                </View>
              );
            })}

            {validationError ? (
              <Text style={[styles.validationText, { color: colors.danger }]}>
                {validationError}
              </Text>
            ) : null}
          </ScrollView>

          <View style={styles.footerRow}>
            <Pressable
              onPress={before >= 0 ? () => goTo(before, selections) : onCancel}
              style={[styles.btn, { backgroundColor: colors.surfaceElevated }]}
            >
              <Text style={[styles.btnText, { color: colors.textPrimary }]}>
                {before >= 0 ? 'Back' : 'Cancel'}
              </Text>
            </Pressable>

            <Pressable
              disabled={Boolean(validationError)}
              onPress={() => {
                if (after < 0) {
                  onComplete(selections);
                } else {
                  goTo(after, selections);
                }
              }}
              testID="fomod-next-or-finish"
              style={[
                styles.btn,
                {
                  backgroundColor: validationError ? colors.surfaceElevated : colors.accent,
                },
              ]}
            >
              <Text style={[styles.btnText, { color: validationError ? colors.textSecondary : colors.onAccent }]}>
                {after < 0 ? 'Continue' : 'Next Step'}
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
    backgroundColor: 'rgba(15, 23, 42, 0.65)',
    justifyContent: 'flex-end',
  },
  card: {
    maxHeight: '88%',
    borderTopLeftRadius: 20,
    borderTopRightRadius: 20,
    borderWidth: 1,
    padding: 20,
    gap: 10,
  },
  title: {
    fontSize: 18,
    fontWeight: '700',
  },
  stepMeta: {
    fontSize: 13,
    fontWeight: '600',
  },
  scrollArea: {
    maxHeight: 430,
  },
  scrollContent: {
    gap: 14,
    paddingBottom: 8,
  },
  groupBox: {
    borderWidth: 1,
    borderRadius: 12,
    padding: 12,
    gap: 8,
  },
  groupTitle: {
    fontSize: 14,
    fontWeight: '700',
  },
  optionRow: {
    borderWidth: 1,
    borderRadius: 10,
    padding: 10,
  },
  optionTextCol: {
    gap: 3,
  },
  optionName: {
    fontSize: 13,
    fontWeight: '700',
  },
  optionDesc: {
    fontSize: 12,
    lineHeight: 17,
  },
  validationText: {
    fontSize: 13,
    fontWeight: '600',
  },
  footerRow: {
    flexDirection: 'row',
    gap: 10,
    paddingTop: 6,
  },
  btn: {
    flex: 1,
    paddingVertical: 13,
    borderRadius: 12,
    alignItems: 'center',
  },
  btnText: {
    fontSize: 14,
    fontWeight: '700',
  },
});
