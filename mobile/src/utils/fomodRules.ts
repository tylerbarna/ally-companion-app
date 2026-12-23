import type { FomodGroup, FomodRule, FomodStep } from '../api/schemas';

export type FomodSelections = Record<string, string[]>;

/** The handheld works these rules out again when it adds the mod (_condition_met in mods/archive.py). */
export function fomodMet(rule: FomodRule, flags: Record<string, string>): boolean {
  if (typeof rule === 'boolean') return rule;
  const [kind, ...parts] = rule;
  if (kind === 'flag') return (flags[String(parts[0])] ?? '') === String(parts[1] ?? '');
  const check = (part: unknown): boolean => fomodMet(part as FomodRule, flags);
  return kind === 'or' && parts.length ? parts.some(check) : parts.every(check);
}

/** What the answers in the steps before this one have set. Steps that were not asked set nothing. */
function flagsBefore(steps: FomodStep[], selections: FomodSelections, index: number): Record<string, string> {
  const flags: Record<string, string> = {};
  for (const step of steps.slice(0, index)) {
    if (!fomodMet(step.visible ?? true, flags)) continue;
    const chosen: Record<string, string> = {};
    for (const group of step.groups) {
      for (const option of group.options) {
        if (!(selections[group.id] ?? []).includes(option.id)) continue;
        for (const flag of option.condition_flags ?? []) chosen[flag.name] = flag.value;
      }
    }
    Object.assign(flags, chosen);
  }
  return flags;
}

/** The next step to ask from here, or -1 when there is none. */
export function nextFomodStep(steps: FomodStep[], selections: FomodSelections, from: number, direction: 1 | -1): number {
  for (let i = from + direction; i >= 0 && i < steps.length; i += direction) {
    if (fomodMet(steps[i].visible ?? true, flagsBefore(steps, selections, i))) return i;
  }
  return -1;
}

/** The step's groups, with each option's kind as it is after the earlier answers. */
export function fomodGroupsNow(steps: FomodStep[], selections: FomodSelections, index: number): FomodGroup[] {
  const flags = flagsBefore(steps, selections, index);
  return steps[index].groups.map((group) => ({
    ...group,
    options: group.options.map((option) => {
      const rule = option.type_rules?.find((r) => fomodMet(r.when, flags));
      return rule ? { ...option, type_descriptor: rule.type, recommended: rule.type === 'Recommended' } : option;
    }),
  }));
}
