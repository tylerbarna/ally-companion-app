import { spawnSync } from 'node:child_process';
import * as path from 'node:path';
import { z } from 'zod';
import { FomodStepSchema, type FomodStep } from '../src/api/schemas';
import { openFomodStep, validateFomodStepSelections } from '../src/components/FomodWizardModal';
import { fomodGroupsNow, nextFomodStep, type FomodSelections } from '../src/utils/fomodRules';
import { resolvePythonExecutable } from './helpers/python';

const REPO = path.resolve(__dirname, '../..');

const option = (name: string, flag = '', kind = '<type name="Optional"/>'): string =>
  `<plugin name="${name}"><files><file source="${name}.pak" destination="${name}.pak"/></files>` +
  `<conditionFlags>${flag}</conditionFlags><typeDescriptor>${kind}</typeDescriptor></plugin>`;
const step = (name: string, rule: string, type: string, ...options: string[]): string =>
  `<installStep name="${name}">${rule}<optionalFileGroups><group name="${name}" type="${type}">` +
  `<plugins>${options.join('')}</plugins></group></optionalFileGroups></installStep>`;
const BIG = '<flagDependency flag="size" value="4k"/>';
const BETTER_WITH_4K =
  `<dependencyType><defaultType name="NotUsable"/><patterns><pattern><dependencies>${BIG}</dependencies>` +
  '<type name="Recommended"/></pattern></patterns></dependencyType>';
const XML =
  '<config><installSteps>' +
  step('Size', '', 'SelectExactlyOne', option('2K', '<flag name="size">2k</flag>'), option('4K', '<flag name="size">4k</flag>')) +
  step('Sky', `<visible>${BIG}</visible>`, 'SelectExactlyOne', option('Clear'), option('Cloudy')) +
  step('Rain', `<visible operator="Or"><fileDependency file="x.esp" state="Active"/><dependencies>${BIG}</dependencies></visible>`,
    'SelectAtLeastOne', option('Wet')) +
  step('Signs', '', 'SelectExactlyOne', option('Plain'), option('Sharp', '', BETTER_WITH_4K)) +
  '</installSteps></config>';

const python = resolvePythonExecutable(REPO);
/** The handheld's own code: the steps as it sends them, or the files it adds for these answers. */
function onHandheld(choices: FomodSelections | null): unknown {
  const script = `
import json, sys
from ally_companion.api.handlers import _normalize_fomod_steps_for_mobile
from ally_companion.features.mods.archive import parse_fomod_xml, plan_fomod_install
xml, choices = json.load(sys.stdin)
names = ["2K", "4K", "Clear", "Cloudy", "Wet", "Plain", "Sharp"]
members = ["fomod/ModuleConfig.xml", *(n + ".pak" for n in names)]
print(json.dumps(_normalize_fomod_steps_for_mobile(parse_fomod_xml(xml)["steps"]) if choices is None
    else sorted(dest[:-4] for _, dest in plan_fomod_install(xml, members, choices))))`;
  const run = spawnSync(python, ['-c', script], {
    input: JSON.stringify([XML, choices]),
    encoding: 'utf8',
    timeout: 20_000,
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1', PYTHONPATH: path.join(REPO, 'src') },
  });
  if (run.status !== 0) throw new Error(run.stderr);
  return JSON.parse(run.stdout);
}

describe('mod options on the phone follow the rules of the mod', () => {
  const steps: FomodStep[] = z.array(FomodStepSchema).parse(onHandheld(null));

  /** Goes through the questions as a person would. */
  function answer(picks: Record<string, string>, from: FomodSelections = {}) {
    let selections = from;
    const asked: string[] = [];
    for (let i = nextFomodStep(steps, {}, -1, 1); i >= 0; i = nextFomodStep(steps, selections, i, 1)) {
      asked.push(steps[i].name);
      selections = openFomodStep(steps, selections, i);
      const groups = fomodGroupsNow(steps, selections, i);
      if (picks[steps[i].name]) selections = { ...selections, [groups[0].id]: [picks[steps[i].name]] };
      expect(validateFomodStepSelections({ ...steps[i], groups }, selections)).toBeNull();
    }
    return { asked, selections };
  }

  test('only the steps that apply are asked, and the handheld adds the same choices', () => {
    const small = answer({ Size: '2K' });
    expect(small.asked).toEqual(['Size', 'Signs']);
    expect(onHandheld(small.selections)).toEqual(['2K', 'Plain']);
    const big = answer({ Size: '4K', Sky: 'Cloudy' });
    expect(big.asked).toEqual(['Size', 'Sky', 'Rain', 'Signs']);
    expect(onHandheld(big.selections)).toEqual(['4K', 'Cloudy', 'Sharp', 'Wet']);
  });

  test('going back and changing an answer drops what no longer fits', () => {
    const changed = answer({ Size: '2K' }, answer({ Size: '4K', Sky: 'Cloudy' }).selections);
    expect(changed.asked).toEqual(['Size', 'Signs']);
    expect(onHandheld(changed.selections)).toEqual(['2K', 'Plain']);
    expect(nextFomodStep(steps, changed.selections, 3, -1)).toBe(0);
  });
});
