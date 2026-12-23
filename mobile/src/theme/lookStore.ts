import { create } from 'zustand';
import { cacheDriver } from '../store/cacheDriver';
import type { Brightness } from './palette';

const LOOK_STORAGE_KEY = 'ally_look_v1';

interface Look {
  themeId: string;
  brightness: Brightness;
}

interface LookState extends Look {
  setLook: (changes: Partial<Look>) => void;
}

export function readLook(): Look {
  let saved: Partial<Record<keyof Look, unknown>> = {};
  try {
    const parsed: unknown = JSON.parse(cacheDriver.getString(LOOK_STORAGE_KEY) ?? '{}');
    if (parsed && typeof parsed === 'object') saved = parsed;
  } catch {
    // A damaged entry just means the standard look
  }
  return {
    themeId: typeof saved.themeId === 'string' ? saved.themeId : 'standard',
    brightness: saved.brightness === 'light' || saved.brightness === 'dark' ? saved.brightness : 'auto',
  };
}

export const useLookStore = create<LookState>((set, get) => ({
  ...readLook(),
  setLook: (changes) => {
    set(changes);
    const { themeId, brightness } = get();
    try {
      cacheDriver.set(LOOK_STORAGE_KEY, JSON.stringify({ themeId, brightness }));
    } catch {
      // The look still changes now, only a restart forgets it
    }
  },
}));
