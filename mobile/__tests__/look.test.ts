import { cacheDriver } from '../src/store/cacheDriver';
import { readLook, useLookStore } from '../src/theme/lookStore';
import { findTheme, pickLook } from '../src/theme/palette';
import { PHONE_THEMES } from '../src/theme/themes.generated';

describe('look', () => {
  it('keeps the choice after a restart and survives a damaged one', () => {
    expect(readLook()).toEqual({ themeId: 'standard', brightness: 'auto' });
    useLookStore.getState().setLook({ themeId: 'synthwave' });
    useLookStore.getState().setLook({ brightness: 'light' });
    expect(readLook()).toEqual({ themeId: 'synthwave', brightness: 'light' });
    for (const broken of ['{', 'null', '[]', '{"themeId":5,"brightness":"x"}']) {
      cacheDriver.set('ally_look_v1', broken);
      expect(readLook()).toEqual({ themeId: 'standard', brightness: 'auto' });
    }
  });

  it('follows the phone unless light or dark was chosen', () => {
    const both = findTheme('standard');
    expect(pickLook(both, 'auto', true)).toEqual({ colors: both.dark, dark: true });
    expect(pickLook(both, 'auto', false)).toEqual({ colors: both.light, dark: false });
    expect(pickLook(both, 'light', true).dark).toBe(false);
    expect(pickLook(findTheme('synthwave'), 'light', false).dark).toBe(true);
  });

  it('always finds colors', () => {
    expect(findTheme('from-a-newer-version').id).toBe('standard');
    for (const theme of PHONE_THEMES) {
      for (const phoneIsDark of [true, false]) {
        for (const brightness of ['auto', 'light', 'dark'] as const) {
          expect(pickLook(theme, brightness, phoneIsDark).colors.background).toMatch(/^#[0-9a-f]{6}$/);
        }
      }
    }
  });
});
