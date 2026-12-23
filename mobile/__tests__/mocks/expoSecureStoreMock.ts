interface MockOptions {
  requireAuthentication?: boolean;
  keychainService?: string;
}

const store = new Map<string, string>();
const protectedKeys = new Set<string>();
let biometricsAvailable = true;
let nextAuthSucceeds = true;
let authenticatedReads = 0;

const slot = (key: string, options?: MockOptions): string =>
  `${options?.keychainService ?? 'default'}|${key}`;

export function __configureSecureStoreMock(opts: {
  biometricsAvailable?: boolean;
  nextAuthSucceeds?: boolean;
}): void {
  biometricsAvailable = opts.biometricsAvailable ?? biometricsAvailable;
  nextAuthSucceeds = opts.nextAuthSucceeds ?? nextAuthSucceeds;
}

export const __authenticatedReadCount = (): number => authenticatedReads;
export const __storedEntryCount = (): number => store.size;

/** What iOS and Android do to authentication-bound entries when biometrics are re-enrolled. */
export function __invalidateProtectedEntries(): void {
  for (const key of protectedKeys) store.delete(key);
  protectedKeys.clear();
}

export function canUseBiometricAuthentication(): boolean {
  return biometricsAvailable;
}

export const WHEN_UNLOCKED_THIS_DEVICE_ONLY = 1;

export async function isAvailableAsync(): Promise<boolean> {
  return true;
}

export async function setItemAsync(
  key: string,
  value: string,
  options?: MockOptions,
): Promise<void> {
  if (options?.requireAuthentication && !biometricsAvailable) {
    throw new Error('No biometrics enrolled');
  }
  store.set(slot(key, options), value);
  if (options?.requireAuthentication) protectedKeys.add(slot(key, options));
}

export async function getItemAsync(key: string, options?: MockOptions): Promise<string | null> {
  const id = slot(key, options);
  if (protectedKeys.has(id)) {
    if (!options?.requireAuthentication) throw new Error('Entry requires authentication');
    if (!nextAuthSucceeds) throw new Error('User canceled the authentication');
    authenticatedReads += 1;
  }
  return store.get(id) ?? null;
}

export async function deleteItemAsync(key: string, options?: MockOptions): Promise<void> {
  store.delete(slot(key, options));
  protectedKeys.delete(slot(key, options));
}

export function __resetSecureStoreMock(): void {
  store.clear();
  protectedKeys.clear();
  biometricsAvailable = true;
  nextAuthSucceeds = true;
  authenticatedReads = 0;
}
