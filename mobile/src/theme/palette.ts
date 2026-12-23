import { useColorScheme } from 'react-native';

export interface ThemeColors {
  background: string;
  surface: string;
  surfaceElevated: string;
  border: string;
  textPrimary: string;
  textSecondary: string;
  accent: string;
  accentMuted: string;
  success: string;
  successBg: string;
  warning: string;
  warningBg: string;
  danger: string;
  dangerBg: string;
}

const LIGHT_COLORS: ThemeColors = {
  background: '#F4F6F9',
  surface: '#FFFFFF',
  surfaceElevated: '#EEF2F7',
  border: '#D8E0EA',
  textPrimary: '#0F172A',
  textSecondary: '#475569',
  accent: '#1D4ED8',
  accentMuted: '#DBEAFE',
  success: '#15803D',
  successBg: '#DCFCE7',
  warning: '#B45309',
  warningBg: '#FEF3C7',
  danger: '#B91C1C',
  dangerBg: '#FEE2E2',
};

const DARK_COLORS: ThemeColors = {
  background: '#0B1120',
  surface: '#151E32',
  surfaceElevated: '#1E293B',
  border: '#2D3C54',
  textPrimary: '#F8FAFC',
  textSecondary: '#94A3B8',
  accent: '#60A5FA',
  accentMuted: '#1E3A5F',
  success: '#4ADE80',
  successBg: '#143322',
  warning: '#FBBF24',
  warningBg: '#3B2A0F',
  danger: '#F87171',
  dangerBg: '#3B1818',
};

export function useThemeColors(): ThemeColors {
  const scheme = useColorScheme();
  return scheme === 'dark' ? DARK_COLORS : LIGHT_COLORS;
}
