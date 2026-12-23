import { spawnSync } from 'node:child_process';
import * as fs from 'node:fs';
import * as path from 'node:path';
import type {
  AllyTlsTransport,
  PinnedHttpRequestOptions,
  PinnedHttpResponse,
} from '../modules/ally-tls';
import {
  CompanionApiClient,
  PairingIdentityError,
  PairingReplacesExistingError,
  completeQrPairingHandshake,
} from '../src/api/client';
import { EndpointResolver, type PairedEndpointConfig } from '../src/api/endpointResolver';
import { uploadFileResumable } from '../src/api/transfers';
import {
  changeConfirmPromptPreference,
  confirmWithBiometrics,
} from '../src/security/biometrics';
import {
  generateEd25519Keypair,
  validateManualPairingCodeInput,
  verifyCanonicalRequestSignature,
  type ParsedPairingQrPayload,
} from '../src/security/ed25519Auth';
import {
  deleteDeviceCredentials,
  loadDeviceCredentials,
  type StoredDeviceCredentials,
} from '../src/security/keychain';
import { __configureLocalAuthMock } from './mocks/expoLocalAuthMock';
import {
  __authenticatedReadCount,
  __configureSecureStoreMock,
  __invalidateProtectedEntries,
  __resetSecureStoreMock,
  __storedEntryCount,
} from './mocks/expoSecureStoreMock';

const PIN = 'A'.repeat(43);
const OTHER_PIN = 'B'.repeat(43);
const LAN = 'https://192.168.1.50:8766';
const TAILNET = 'https://100.64.0.5:8766';
const BRIDGE = 'https://192.168.1.60:8767';

type Handler = (
  req: PinnedHttpRequestOptions,
) => PinnedHttpResponse | Promise<PinnedHttpResponse>;

const json = (status: number, body: unknown): PinnedHttpResponse => ({
  status,
  headers: {},
  bodyText: JSON.stringify(body),
  bodyBytes: new Uint8Array(0),
  peerSpkiSha256: PIN,
});

const apiError = (status: number, code: string): PinnedHttpResponse =>
  json(status, { error: { code, message: code, recoverable: true } });

function fakeTls(handler: Handler): { tls: AllyTlsTransport; sent: PinnedHttpRequestOptions[] } {
  const sent: PinnedHttpRequestOptions[] = [];
  const tls = {
    pinnedRequest: async (req: PinnedHttpRequestOptions) => {
      sent.push(req);
      return handler(req);
    },
    startForegroundTransferService: async () => ({ active: false, platform: 'node' as const }),
    stopForegroundTransferService: async () => ({ active: false, platform: 'node' as const }),
  } as unknown as AllyTlsTransport;
  return { tls, sent };
}

const qr = (over: Partial<ParsedPairingQrPayload> = {}): ParsedPairingQrPayload => ({
  version: 1,
  deviceId: 'handheld-1',
  role: 'handheld',
  name: 'Handheld',
  spkiSha256: PIN,
  pairingToken: 'token_token_token_token',
  shortCode: 'ABCD-EFGH',
  endpoints: [LAN],
  ...over,
});

const pairReply = (over: Record<string, unknown> = {}): PinnedHttpResponse =>
  json(200, {
    client_id: 'client-1',
    device_id: 'handheld-1',
    device_name: 'Handheld',
    role: 'handheld',
    endpoints: [{ kind: 'direct_lan', url: LAN }],
    ...over,
  });

async function pair(
  over: Partial<Parameters<typeof completeQrPairingHandshake>[0]> = {},
  reply: Handler = () => pairReply(),
) {
  const { tls, sent } = fakeTls(reply);
  const result = await completeQrPairingHandshake({
    qr: qr(),
    clientName: 'Phone',
    platform: 'ios',
    tls,
    ...over,
  });
  return { ...result, body: JSON.parse(sent[0]!.bodyText!) as Record<string, string> };
}

const lan: PairedEndpointConfig = {
  kind: 'direct_lan',
  url: LAN,
  spkiSha256: PIN,
  expectedDeviceId: 'handheld-1',
};
const tailnet: PairedEndpointConfig = { ...lan, kind: 'direct_tailscale', url: TAILNET };
const bridge: PairedEndpointConfig = {
  kind: 'pc_bridge',
  url: BRIDGE,
  spkiSha256: PIN,
  expectedDeviceId: 'bridge-1',
  handheld_id: 'handheld-1',
};

function clientFor(
  credentials: StoredDeviceCredentials,
  tls: AllyTlsTransport,
  next: PairedEndpointConfig = tailnet,
): CompanionApiClient {
  const resolver = {
    getActiveEndpoint: () => lan,
    resolve: async () => ({ activeEndpoint: next }),
  } as unknown as EndpointResolver;
  return new CompanionApiClient({
    isDemoMode: false,
    resolver,
    candidates: [lan, next],
    credentials,
    tls,
  });
}

function signatureIsValid(
  req: PinnedHttpRequestOptions,
  header: 'X-Ally-Signature' | 'X-Ally-Confirm-Signature',
  publicKeyBase64: string,
  userConfirmed: boolean,
): boolean {
  const parsed = new URL(req.url);
  return verifyCanonicalRequestSignature({
    method: req.method,
    rawPathAndQuery: `${parsed.pathname}${parsed.search}`,
    timestampHeader: req.headers!['X-Ally-Timestamp']!,
    nonceHeader: req.headers!['X-Ally-Nonce']!,
    signatureBase64Url: req.headers![header] ?? '',
    publicKeyBase64,
    body: req.bodyText,
    userConfirmed,
  });
}

beforeEach(() => {
  __resetSecureStoreMock();
  __configureLocalAuthMock({ hasHardware: true, isEnrolled: true, nextSuccess: true });
});

describe('signed confirmations', () => {
  it('signs the confirmation with both keys, so neither can be stripped or added', async () => {
    const paired = await pair();
    const { tls, sent } = fakeTls(() => json(200, { ok: true }));
    const bio = await confirmWithBiometrics({
      action: 'mod_remove',
      promptMessage: 'Remove',
      credentials: paired.credentials,
    });
    expect(__authenticatedReadCount()).toBe(1);
    await clientFor(paired.credentials, tls).removeMod('g', 'm', bio.headers);

    const req = sent[0]!;
    expect(req.headers!['X-Ally-User-Confirmed']).toBe('true');
    expect(signatureIsValid(req, 'X-Ally-Signature', paired.credentials.publicKeyBase64, true)).toBe(true);
    expect(signatureIsValid(req, 'X-Ally-Signature', paired.credentials.publicKeyBase64, false)).toBe(false);
    expect(signatureIsValid(req, 'X-Ally-Confirm-Signature', paired.body.confirm_public_key!, true)).toBe(true);
    expect(paired.body.confirm_public_key).not.toBe(paired.body.ed25519_pubkey_b64);
  });

  it('leaves unconfirmed requests in the original signed form', async () => {
    const { credentials } = await pair();
    const { tls, sent } = fakeTls(() => json(200, { ok: true }));
    await clientFor(credentials, tls).setGameExcluded('Game', true);
    expect(sent[0]!.headers).not.toHaveProperty('X-Ally-User-Confirmed');
    expect(sent[0]!.headers).not.toHaveProperty('X-Ally-Confirm-Signature');
    expect(signatureIsValid(sent[0]!, 'X-Ally-Signature', credentials.publicKeyBase64, false)).toBe(true);
  });

  it('does not confirm when the OS prompt for the approval key is cancelled', async () => {
    const { credentials } = await pair();
    __configureSecureStoreMock({ nextAuthSucceeds: false });
    const bio = await confirmWithBiometrics({
      action: 'sd_ntfs_migrate',
      promptMessage: 'Format',
      credentials,
    });
    expect(bio.confirmed).toBe(false);
    expect(bio.headers).toEqual({});
  });

  it('uses the app prompt and says so when the phone has no biometrics', async () => {
    __configureSecureStoreMock({ biometricsAvailable: false });
    const { credentials } = await pair();
    expect(credentials.confirmKey?.osProtected).toBe(false);
    __configureLocalAuthMock({ nextSuccess: false });
    const denied = await confirmWithBiometrics({
      action: 'power_action',
      promptMessage: 'Restart',
      credentials,
    });
    expect(denied.confirmed).toBe(false);
  });

  it('unlocks the key and repeats once when the agent asks for it, then sends no more', async () => {
    const { credentials } = await pair();
    const { tls, sent } = fakeTls((req) =>
      req.headers!['X-Ally-Confirm-Signature']
        ? json(200, { ok: true })
        : apiError(403, 'CONFIRMATION_REQUIRED'),
    );
    const bio = await confirmWithBiometrics({
      action: 'mod_toggle',
      promptMessage: 'Disable',
      userPreferenceEnabled: false,
      credentials,
    });
    await clientFor(credentials, tls).toggleMod('g', 'm', 'disable', bio.headers);
    expect(sent).toHaveLength(2);
  });

  it('tells the user to pair again once biometric changes have destroyed the key', async () => {
    const { credentials } = await pair();
    __invalidateProtectedEntries();
    const { tls, sent } = fakeTls(() => apiError(403, 'CONFIRMATION_REQUIRED'));
    const bio = await confirmWithBiometrics({
      action: 'mod_remove',
      promptMessage: 'Remove',
      credentials,
    });
    await expect(
      clientFor(credentials, tls).removeMod('g', 'm', bio.headers),
    ).rejects.toThrow('pair it again');
    expect(sent).toHaveLength(1);
  });

  it('explains how to recover when the agent has no approval key for this phone', async () => {
    const { credentials } = await pair();
    const { tls, sent } = fakeTls(() => apiError(403, 'CONFIRMATION_KEY_REQUIRED'));
    await expect(
      clientFor(credentials, tls).removeMod('g', 'm', { 'X-Ally-User-Confirmed': 'true' }),
    ).rejects.toMatchObject({
      code: 'CONFIRMATION_KEY_REQUIRED',
      message: expect.stringContaining('pair it again'),
    });
    expect(sent).toHaveLength(1);
  });

  it('co-signs upload requests', async () => {
    const paired = await pair();
    const { tls, sent } = fakeTls(() => apiError(403, 'CONFIRMATION_REQUIRED'));
    const bio = await confirmWithBiometrics({
      action: 'file_upload',
      promptMessage: 'Send',
      credentials: paired.credentials,
    });
    await expect(
      uploadFileResumable({
        root: 'inbox',
        relPath: 'a.txt',
        payloadBytes: new Uint8Array([1]),
        confirmHeaders: bio.headers,
        candidates: [lan],
        resolver: {
          getActiveEndpoint: () => lan,
          beginTransfer: () => undefined,
          endTransfer: () => undefined,
        } as unknown as EndpointResolver,
        credentials: paired.credentials,
        tls,
      }),
    ).rejects.toThrow('CONFIRMATION_REQUIRED');
    expect(signatureIsValid(sent[0]!, 'X-Ally-Confirm-Signature', paired.body.confirm_public_key!, true)).toBe(true);
  });

  it('requires a successful prompt to turn prompts off, but not to turn them on', async () => {
    const applied: boolean[] = [];
    const apply = (v: boolean): void => {
      applied.push(v);
    };
    __configureLocalAuthMock({ nextSuccess: false });
    expect(await changeConfirmPromptPreference(false, apply)).toBe(false);
    expect(await changeConfirmPromptPreference(true, apply)).toBe(true);
    __configureLocalAuthMock({ nextSuccess: true });
    expect(await changeConfirmPromptPreference(false, apply)).toBe(true);
    expect(applied).toEqual([true, false]);

    for (const file of ['settings.tsx', 'onboarding/pair.tsx']) {
      const source = fs.readFileSync(path.join(__dirname, '../src/app', file), 'utf8');
      expect(source).not.toContain('onValueChange={setRequireBiometrics}');
    }
  });
});

describe('pairing identity', () => {
  it.each([
    ['device id', { device_id: 'someone-else' }],
    ['role', { role: 'bridge' }],
    ['fingerprint', { spki_sha256: OTHER_PIN }],
  ])('saves nothing when the replying %s differs from the QR code', async (_label, over) => {
    await expect(pair({}, () => pairReply(over))).rejects.toBeInstanceOf(PairingIdentityError);
    expect(__storedEntryCount()).toBe(0);
  });

  it('asks before replacing a pairing, without spending the one-time token', async () => {
    const original = await pair();
    const reply = jest.fn(() => pairReply({ client_id: 'client-2' }));
    await expect(pair({}, reply)).rejects.toMatchObject({ fingerprintChanged: false });
    await expect(pair({ qr: qr({ spkiSha256: OTHER_PIN }) }, reply)).rejects.toMatchObject({
      fingerprintChanged: true,
    });
    expect(reply).not.toHaveBeenCalled();
    expect(await loadDeviceCredentials('handheld-1')).toEqual(original.credentials);

    await pair({ allowReplace: true }, reply);
    expect((await loadDeviceCredentials('handheld-1'))?.clientId).toBe('client-2');
    expect(__storedEntryCount()).toBe(2);
  });

  it('accepts the real device id for a typed code, but still protects existing pairings', async () => {
    const manual = validateManualPairingCodeInput({
      host: '192.168.1.50',
      port: 8766,
      setupCode: 'ABCD-EFGH',
      spkiSha256: PIN,
    });
    const first = await pair({ qr: manual });
    expect(first.credentials.deviceId).toBe('handheld-1');
    await expect(pair({ qr: manual })).rejects.toBeInstanceOf(PairingReplacesExistingError);

    const reply = jest.fn(() => pairReply());
    await expect(
      pair({ qr: manual, knownPairings: [{ deviceId: 'handheld-1', spkiSha256: PIN }] }, reply),
    ).rejects.toBeInstanceOf(PairingReplacesExistingError);
    expect(reply).not.toHaveBeenCalled();
  });

  it('removes both keys when a device is removed', async () => {
    await pair();
    expect(__storedEntryCount()).toBe(2);
    await deleteDeviceCredentials('handheld-1');
    expect(__storedEntryCount()).toBe(0);
  });
});

describe('dropped connections', () => {
  const credentials: StoredDeviceCredentials = {
    deviceId: 'handheld-1',
    clientId: 'client-1',
    ...generateEd25519Keypair(),
    pinnedSpkiSha256: PIN,
    pairedAtMs: 0,
  };
  const confirmed = { 'X-Ally-User-Confirmed': 'true' };
  const dropFirst = (reply: PinnedHttpResponse): Handler => {
    let calls = 0;
    return () => {
      calls += 1;
      if (calls === 1) throw new Error('socket closed');
      return reply;
    };
  };
  const job = json(202, { job_id: 'j1', status: 'running' });

  it.each<[string, (c: CompanionApiClient) => Promise<unknown>]>([
    ['power action', (c) => c.executePowerAction('restart', confirmed)],
    ['mod removal', (c) => c.removeMod('g', 'm', confirmed)],
    ['shader cleanup, whose key the agent ignores', (c) => c.previewOrCleanOrphanedShaderCaches(false, confirmed)],
    ['device revoke', (c) => c.revokePairedDevice('self', confirmed)],
  ])('never repeats a %s', async (_label, act) => {
    const { tls, sent } = fakeTls(dropFirst(json(200, { ok: true })));
    await expect(act(clientFor(credentials, tls))).rejects.toThrow('may or may not have run');
    expect(sent).toHaveLength(1);
  });

  it('waits for previews that take the handheld most of a minute', async () => {
    const { tls, sent } = fakeTls(() => json(500, {}));
    const client = clientFor(credentials, tls);
    for (const ask of [
      () => client.previewSaveBackup(),
      () => client.previewSaveRestore('s'),
      () => client.previewSteamMove('1', 'D:'),
      () => client.previewSdNtfsMigration('D:', 'internal_ssd', 'AllySD', 'C:'),
    ]) {
      await expect(ask()).rejects.toThrow('That did not work');
    }
    expect(sent.map((r) => (r.timeoutMs ?? 0) >= 120_000)).toEqual([true, true, true, true]);
  });

  it('repeats a de-duplicated job on another route to the same agent, with the same key', async () => {
    const { tls, sent } = fakeTls(dropFirst(job));
    await clientFor(credentials, tls).executeSaveBackup(confirmed);
    expect(sent).toHaveLength(2);
    expect(sent[1]!.bodyText).toBe(sent[0]!.bodyText);
    expect(sent[1]!.headers!['X-Ally-Nonce']).not.toBe(sent[0]!.headers!['X-Ally-Nonce']);
  });

  it('does not repeat that job through a bridge, which keeps separate records', async () => {
    const { tls, sent } = fakeTls(dropFirst(job));
    await expect(
      clientFor(credentials, tls, bridge).executeSaveBackup(confirmed),
    ).rejects.toThrow('may or may not have run');
    expect(sent).toHaveLength(1);
  });

  it('still repeats reads', async () => {
    const { tls, sent } = fakeTls(dropFirst(json(200, { devices: [] })));
    await clientFor(credentials, tls, bridge).fetchPairedDevices();
    expect(sent).toHaveLength(2);
  });
});

describe('native transport', () => {
  const moduleRoot = path.join(__dirname, '../modules/ally-tls');
  const read = (rel: string): string => fs.readFileSync(path.join(moduleRoot, rel), 'utf8');

  it.each(['apple', 'android'])('is linked into the %s app by the Expo autolinker', (platform) => {
    const mobileRoot = path.join(__dirname, '..');
    const cli = path.join(
      mobileRoot,
      'node_modules/expo-modules-autolinking/bin/expo-modules-autolinking.js',
    );
    const run = spawnSync(process.execPath, [cli, 'resolve', '-p', platform, '--json'], {
      cwd: mobileRoot,
      encoding: 'utf8',
    });
    const { modules } = JSON.parse(run.stdout) as { modules: Array<{ packageName: string }> };
    expect(modules.map((m) => m.packageName)).toContain('ally-tls');
  }, 30000);

  it('does not follow redirects on either platform', () => {
    const kotlin = read('android/src/main/java/expo/modules/allytls/AllyTlsModule.kt');
    expect(kotlin).toContain('.followRedirects(false)');
    expect(kotlin).toContain('.followSslRedirects(false)');
    expect(read('ios/AllyTlsModule.swift')).toMatch(
      /willPerformHTTPRedirection[\s\S]{0,220}completionHandler\(nil\)/,
    );
  });
});
