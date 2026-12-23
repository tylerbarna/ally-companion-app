import { useColorScheme } from 'react-native';
import { useLookStore } from './lookStore';
import { PHONE_THEMES } from './themes.generated';

export interface ThemeColors {
  background: string;
  surface: string;
  surfaceElevated: string;
  border: string;
  textPrimary: string;
  textSecondary: string;
  accent: string;
  accentMuted: string;
  onAccent: string;
  success: string;
  successBg: string;
  warning: string;
  warningBg: string;
  danger: string;
  dangerBg: string;
  onDanger: string;
}

export interface PhoneTheme {
  id: string;
  name: string;
  group: string;
  about: string;
  light?: ThemeColors;
  dark?: ThemeColors;
}

export type Brightness = 'auto' | 'light' | 'dark';

/** An unknown theme, for example from a newer version, becomes the standard one. */
export function findTheme(id: string): PhoneTheme {
  return PHONE_THEMES.find((theme) => theme.id === id) ?? PHONE_THEMES[0];
}

/** Some themes have only a light or only a dark look. Those are shown as they are. */
export function pickLook(
  theme: PhoneTheme,
  brightness: Brightness,
  phoneIsDark: boolean,
): { colors: ThemeColors; dark: boolean } {
  const wantsDark = brightness === 'auto' ? phoneIsDark : brightness === 'dark';
  const dark = theme.dark !== undefined && (wantsDark || theme.light === undefined);
  return { colors: (dark ? theme.dark : theme.light) as ThemeColors, dark };
}

export function useLook(): { colors: ThemeColors; dark: boolean } {
  const phoneIsDark = useColorScheme() === 'dark';
  const themeId = useLookStore((s) => s.themeId);
  const brightness = useLookStore((s) => s.brightness);
  return pickLook(findTheme(themeId), brightness, phoneIsDark);
}

export function useThemeColors(): ThemeColors {
  return useLook().colors;
}
