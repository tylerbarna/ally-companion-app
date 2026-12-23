import * as SecureStore from 'expo-secure-store';
import { generateNonceHex } from './ed25519Auth';

/**
 * The approval key is a second Ed25519 key that co-signs high-impact requests.
 *
 * Where the phone has biometrics enrolled it is stored with `requireAuthentication`, so iOS or
 * Android itself refuses to hand it over without a fresh Face ID / fingerprint check. Elsewhere it
 * is an ordinary secure-storage entry behind the app's own screen-lock prompt, which is weaker:
 * code running inside the app could read it without a prompt. `osProtected` records which applies.
 */
export interface ConfirmKeyInfo {
  ref: string;
  osProtected: boolean;
}

const KEY_PREFIX = 'ally_companion_confirm_v1_';
const PROTECTED_SERVICE = 'ally_companion_confirm_protected_v1';
const PLAIN_SERVICE = 'ally_companion_confirm_plain_v1';

function optionsFor(info: ConfirmKeyInfo, prompt?: string): SecureStore.SecureStoreOptions {
  return {
    keychainService: info.osProtected ? PROTECTED_SERVICE : PLAIN_SERVICE,
    keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    ...(info.osProtected
      ? { requireAuthentication: true, authenticationPrompt: prompt ?? 'Confirm this action' }
      : {}),
  };
}

export function canProtectConfirmKeyWithBiometrics(): boolean {
  try {
    return SecureStore.canUseBiometricAuthentication();
  } catch {
    return false;
  }
}

/** Throws when the user cancels the prompt some Android versions show while storing the key. */
export async function storeConfirmKey(privateKeyHex: string): Promise<ConfirmKeyInfo> {
  const info: ConfirmKeyInfo = {
    ref: generateNonceHex(16),
    osProtected: canProtectConfirmKeyWithBiometrics(),
  };
  await SecureStore.setItemAsync(
    `${KEY_PREFIX}${info.ref}`,
    privateKeyHex,
    optionsFor(info, 'Protect approvals on this phone'),
  );
  return info;
}

/**
 * Returns null when the key is gone, which is what happens after biometrics are re-enrolled.
 * Rejects when the user cancels. For an OS-protected key the read itself shows the prompt.
 */
export async function readConfirmKey(
  info: ConfirmKeyInfo,
  prompt?: string,
): Promise<string | null> {
  return SecureStore.getItemAsync(`${KEY_PREFIX}${info.ref}`, optionsFor(info, prompt));
}

export async function deleteConfirmKey(info: ConfirmKeyInfo): Promise<void> {
  await SecureStore.deleteItemAsync(`${KEY_PREFIX}${info.ref}`, {
    keychainService: info.osProtected ? PROTECTED_SERVICE : PLAIN_SERVICE,
  });
}

const unlockedKeys = new WeakMap<object, string>();

/**
 * Ties an unlocked key to the exact header object returned by one confirmation, so it is never
 * placed in a header value and becomes unreachable once that request is done.
 */
export function attachUnlockedConfirmKey(
  headers: Record<string, string>,
  privateKeyHex: string,
): void {
  unlockedKeys.set(headers, privateKeyHex);
}

export function unlockedConfirmKeyFor(headers?: Record<string, string>): string | undefined {
  return headers ? unlockedKeys.get(headers) : undefined;
}
