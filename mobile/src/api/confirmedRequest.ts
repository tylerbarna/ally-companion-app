import type { PinnedHttpResponse } from 'ally-tls';
import { readConfirmKey, unlockedConfirmKeyFor } from '../security/confirmKey';
import type { StoredDeviceCredentials } from '../security/keychain';
import { ApiErrorEnvelopeSchema } from './schemas';

export const REPAIR_FOR_APPROVALS_MESSAGE =
  'This phone needs a new approval key for that action. Unpair it in Settings, then pair it again with a new QR code.';

export interface ConfirmationSigning {
  userConfirmed: boolean;
  confirmPrivateKeyHex?: string;
}

/** This phone's approval key is gone, usually because Face ID or fingerprints were changed. */
export class ApprovalKeyMissingError extends Error {
  constructor() {
    super(REPAIR_FOR_APPROVALS_MESSAGE);
    this.name = 'ApprovalKeyMissingError';
  }
}

/**
 * CONFIRMATION_REQUIRED means the agent holds this phone's approval key but got no co-signature.
 * CONFIRMATION_KEY_REQUIRED means it holds no key at all, so signing again cannot help.
 */
function wantsCoSignature(resp: PinnedHttpResponse): boolean {
  if (resp.status !== 403) {
    return false;
  }
  try {
    const parsed = ApiErrorEnvelopeSchema.safeParse(JSON.parse(resp.bodyText));
    return parsed.success && parsed.data.error.code === 'CONFIRMATION_REQUIRED';
  } catch {
    return false;
  }
}

/**
 * Sends a request with the signing inputs its confirmation headers call for. If prompts are off and
 * the agent still demands the approval signature, unlocks it and sends once more. That is safe to repeat
 * because a 403 means the agent refused before acting.
 */
export async function sendWithConfirmation(params: {
  credentials: StoredDeviceCredentials;
  confirmHeaders?: Record<string, string>;
  send: (signing: ConfirmationSigning) => Promise<PinnedHttpResponse>;
}): Promise<PinnedHttpResponse> {
  const userConfirmed = params.confirmHeaders?.['X-Ally-User-Confirmed'] === 'true';
  const attached = userConfirmed ? unlockedConfirmKeyFor(params.confirmHeaders) : undefined;
  const first = await params.send({ userConfirmed, confirmPrivateKeyHex: attached });
  const info = params.credentials.confirmKey;
  if (!userConfirmed || attached || !info || !wantsCoSignature(first)) {
    return first;
  }
  const unlocked = await readConfirmKey(info);
  if (!unlocked) {
    throw new ApprovalKeyMissingError();
  }
  return params.send({ userConfirmed, confirmPrivateKeyHex: unlocked });
}
