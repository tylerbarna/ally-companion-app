import * as LocalAuthentication from 'expo-local-authentication';
import { attachUnlockedConfirmKey, readConfirmKey } from './confirmKey';
import type { StoredDeviceCredentials } from './keychain';

export type BiometricProtectedAction =
  | 'steam_move'
  | 'sd_ntfs_migrate'
  | 'shader_cache_clean'
  | 'file_upload'
  | 'file_overwrite'
  | 'save_restore'
  | 'mod_install'
  | 'mod_toggle'
  | 'mod_remove'
  | 'mod_rollback'
  | 'preset_apply'
  | 'restore_windows_defaults'
  | 'power_action'
  | 'bridge_stage_push'
  | 'device_revoke'
  | 'unpair_self'
  | 'disable_mobile_agent'
  | 'rescue_close'
  | 'capability_setup'
  | 'replace_pairing'
  | 'disable_confirm_prompts';

const MANDATORY_BIOMETRIC_ACTIONS: ReadonlySet<BiometricProtectedAction> = new Set([
  'sd_ntfs_migrate',
  'save_restore',
  'restore_windows_defaults',
  'power_action',
  'device_revoke',
  'unpair_self',
  'disable_mobile_agent',
  'replace_pairing',
  'disable_confirm_prompts',
]);

export interface BiometricCapability {
  hasHardware: boolean;
  isEnrolled: boolean;
  supportedTypes: LocalAuthentication.AuthenticationType[];
}

export interface BiometricConfirmationResult {
  confirmed: boolean;
  headers: Record<string, string>;
  reason?: string;
}

export async function inspectBiometricCapability(): Promise<BiometricCapability> {
  try {
    const [hasHardware, isEnrolled, supportedTypes] = await Promise.all([
      LocalAuthentication.hasHardwareAsync(),
      LocalAuthentication.isEnrolledAsync(),
      LocalAuthentication.supportedAuthenticationTypesAsync(),
    ]);
    return { hasHardware, isEnrolled, supportedTypes };
  } catch {
    return { hasHardware: false, isEnrolled: false, supportedTypes: [] };
  }
}

export function isBiometricAlwaysRequired(action: BiometricProtectedAction): boolean {
  return MANDATORY_BIOMETRIC_ACTIONS.has(action);
}

/**
 * Gates high-impact mutations behind a local prompt and returns the headers for one request.
 *
 * With an OS-protected approval key, unlocking that key is the prompt, and the key is attached to
 * the returned headers so the request can be co-signed. Otherwise this is the app's own Face ID /
 * fingerprint / passcode check, followed by a plain read of the approval key if there is one.
 */
export async function confirmWithBiometrics(options: {
  action: BiometricProtectedAction;
  promptMessage: string;
  userPreferenceEnabled?: boolean;
  isPreviewDemoMode?: boolean;
  credentials?: StoredDeviceCredentials | null;
}): Promise<BiometricConfirmationResult> {
  if (options.isPreviewDemoMode) {
    return {
      confirmed: true,
      headers: { 'X-Ally-User-Confirmed': 'true' },
    };
  }

  const requireGate =
    isBiometricAlwaysRequired(options.action) || (options.userPreferenceEnabled ?? true);

  const headers: Record<string, string> = { 'X-Ally-User-Confirmed': 'true' };
  const confirmKey = options.credentials?.confirmKey;

  if (!requireGate) {
    return { confirmed: true, headers };
  }

  try {
    if (confirmKey?.osProtected) {
      const unlocked = await readConfirmKey(confirmKey, options.promptMessage);
      if (unlocked) {
        attachUnlockedConfirmKey(headers, unlocked);
        return { confirmed: true, headers };
      }
      // The OS discards this key when biometrics are re-enrolled. Continue with the app's own
      // prompt so unpairing still works; the agent refuses anything that needed the key.
    }

    const authResult = await LocalAuthentication.authenticateAsync({
      promptMessage: options.promptMessage,
      cancelLabel: 'Cancel',
      disableDeviceFallback: false,
    });

    if (!authResult.success) {
      return {
        confirmed: false,
        headers: {},
        reason: authResult.error || 'Authentication cancelled',
      };
    }

    if (confirmKey && !confirmKey.osProtected) {
      const plain = await readConfirmKey(confirmKey);
      if (plain) {
        attachUnlockedConfirmKey(headers, plain);
      }
    }
    return { confirmed: true, headers };
  } catch (err) {
    return {
      confirmed: false,
      headers: {},
      reason: err instanceof Error ? err.message : 'Authentication unavailable',
    };
  }
}

/** Turning prompts on is free; turning them off must pass one last local check. */
export async function changeConfirmPromptPreference(
  enabled: boolean,
  apply: (enabled: boolean) => void,
): Promise<boolean> {
  if (!enabled) {
    const auth = await confirmWithBiometrics({
      action: 'disable_confirm_prompts',
      promptMessage: 'Turn off confirmation prompts',
    });
    if (!auth.confirmed) {
      return false;
    }
  }
  apply(enabled);
  return true;
}

export function describeConfirmKeyProtection(
  credentials?: StoredDeviceCredentials | null,
): string {
  if (!credentials) {
    return 'Pair a device to set up approvals.';
  }
  if (!credentials.confirmKey) {
    return 'This pairing has no approval key. Unpair and pair again to use actions that need approval.';
  }
  return credentials.confirmKey.osProtected
    ? 'Your phone only unlocks the approval key after Face ID or a fingerprint. Some actions may still ask with this switched off.'
    : 'No Face ID or fingerprint was set up when you paired, so approvals rely on this app\u2019s own screen-lock check. For stronger protection, set one up and pair again.';
}
