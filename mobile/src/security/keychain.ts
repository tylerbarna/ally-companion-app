import * as SecureStore from 'expo-secure-store';
import { deleteConfirmKey, type ConfirmKeyInfo } from './confirmKey';

export interface StoredDeviceCredentials {
  deviceId: string;
  clientId: string;
  privateKeyHex: string;
  publicKeyBase64: string;
  pinnedSpkiSha256: string;
  pairedAtMs: number;
  /** Absent on pairings made before approval keys existed; those need pairing again. */
  confirmKey?: ConfirmKeyInfo;
}

const KEY_PREFIX = 'ally_companion_cred_v1_';
const memoryFallback = new Map<string, string>();

function storageKeyForDevice(deviceId: string): string {
  const sanitized = deviceId.replace(/[^a-zA-Z0-9._-]/g, '_');
  return `${KEY_PREFIX}${sanitized}`;
}

async function isSecureStoreAvailable(): Promise<boolean> {
  try {
    if (typeof SecureStore.isAvailableAsync === 'function') {
      return await SecureStore.isAvailableAsync();
    }
    return typeof SecureStore.setItemAsync === 'function';
  } catch {
    return false;
  }
}

export async function saveDeviceCredentials(creds: StoredDeviceCredentials): Promise<void> {
  const key = storageKeyForDevice(creds.deviceId);
  const serialized = JSON.stringify(creds);
  if (await isSecureStoreAvailable()) {
    await SecureStore.setItemAsync(key, serialized, {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    });
    return;
  }
  memoryFallback.set(key, serialized);
}

export async function loadDeviceCredentials(
  deviceId: string,
): Promise<StoredDeviceCredentials | null> {
  const key = storageKeyForDevice(deviceId);
  let raw: string | null = null;
  if (await isSecureStoreAvailable()) {
    raw = await SecureStore.getItemAsync(key);
  } else {
    raw = memoryFallback.get(key) ?? null;
  }
  if (!raw) {
    return null;
  }
  try {
    const parsed = JSON.parse(raw) as Partial<StoredDeviceCredentials>;
    if (
      typeof parsed.deviceId === 'string' &&
      typeof parsed.clientId === 'string' &&
      typeof parsed.privateKeyHex === 'string' &&
      typeof parsed.publicKeyBase64 === 'string' &&
      typeof parsed.pinnedSpkiSha256 === 'string'
    ) {
      return {
        deviceId: parsed.deviceId,
        clientId: parsed.clientId,
        privateKeyHex: parsed.privateKeyHex,
        publicKeyBase64: parsed.publicKeyBase64,
        pinnedSpkiSha256: parsed.pinnedSpkiSha256,
        pairedAtMs: typeof parsed.pairedAtMs === 'number' ? parsed.pairedAtMs : 0,
        ...(parsed.confirmKey &&
        typeof parsed.confirmKey.ref === 'string' &&
        typeof parsed.confirmKey.osProtected === 'boolean'
          ? { confirmKey: { ref: parsed.confirmKey.ref, osProtected: parsed.confirmKey.osProtected } }
          : {}),
      };
    }
    return null;
  } catch {
    return null;
  }
}

export async function rotatePinnedSpki(
  deviceId: string,
  nextSpkiSha256: string,
): Promise<StoredDeviceCredentials | null> {
  const existing = await loadDeviceCredentials(deviceId);
  if (!existing) {
    return null;
  }
  const updated: StoredDeviceCredentials = {
    ...existing,
    pinnedSpkiSha256: nextSpkiSha256.trim(),
  };
  await saveDeviceCredentials(updated);
  return updated;
}

export async function deleteDeviceCredentials(deviceId: string): Promise<void> {
  const key = storageKeyForDevice(deviceId);
  const existing = await loadDeviceCredentials(deviceId);
  if (existing?.confirmKey) {
    await deleteConfirmKey(existing.confirmKey);
  }
  memoryFallback.delete(key);
  if (await isSecureStoreAvailable()) {
    await SecureStore.deleteItemAsync(key);
  }
}
