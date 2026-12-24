import { spawn, spawnSync, type ChildProcessWithoutNullStreams } from 'node:child_process';
import * as fs from 'node:fs';
import * as net from 'node:net';
import * as os from 'node:os';
import * as path from 'node:path';
import { AllyTls, TlsPinMismatchError } from '../modules/ally-tls';
import {
  CompanionApiClient,
  CompanionApiError,
  completeQrPairingHandshake,
} from '../src/api/client';
import { EndpointResolver } from '../src/api/endpointResolver';
import { WsEventSchema } from '../src/api/schemas';
import { downloadFileResumable, uploadFileResumable } from '../src/api/transfers';
import { buildDefaultFomodSelections } from '../src/components/FomodWizardModal';
import {
  bytesToBase64Url,
  csprngBytes,
  deriveManualSetupCode,
  generateNonceHex,
  parsePairingQrUri,
  sha256Hex,
  signCanonicalRequest,
} from '../src/security/ed25519Auth';
import { confirmWithBiometrics } from '../src/security/biometrics';
import type { StoredDeviceCredentials } from '../src/security/keychain';
import { useCompanionStore } from '../src/store/companionStore';
import { resolvePythonExecutable } from './helpers/python';
import { __resetSecureStoreMock } from './mocks/expoSecureStoreMock';

/** One approval, co-signed the way the screens do it. */
async function approve(credentials: StoredDeviceCredentials): Promise<Record<string, string>> {
  const { headers } = await confirmWithBiometrics({
    action: 'capability_setup',
    promptMessage: 'Approve',
    credentials,
  });
  return headers;
}

function getFreeLocalPort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address();
      if (!addr || typeof addr === 'string') {
        srv.close(() => reject(new Error('Failed to bind ephemeral port')));
        return;
      }
      const port = addr.port;
      srv.close((err) => (err ? reject(err) : resolve(port)));
    });
  });
}

function crc32(bytes: Uint8Array): number {
  let c = 0xffffffff;
  for (let i = 0; i < bytes.length; i += 1) {
    c ^= bytes[i];
    for (let k = 0; k < 8; k += 1) {
      c = (c & 1) !== 0 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
  }
  return (c ^ 0xffffffff) >>> 0;
}

function buildStoreZipArchive(entries: Array<{ name: string; data: Uint8Array }>): Uint8Array {
  const localParts: Buffer[] = [];
  const centralParts: Buffer[] = [];
  let localOffset = 0;

  for (const entry of entries) {
    const nameBuf = Buffer.from(entry.name, 'utf8');
    const dataBuf = Buffer.from(entry.data);
    const crc = crc32(entry.data);

    const localHdr = Buffer.alloc(30);
    localHdr.writeUInt32LE(0x04034b50, 0);
    localHdr.writeUInt16LE(20, 4);
    localHdr.writeUInt16LE(0, 6);
    localHdr.writeUInt16LE(0, 8);
    localHdr.writeUInt16LE(0, 10);
    localHdr.writeUInt16LE(0, 12);
    localHdr.writeUInt32LE(crc, 14);
    localHdr.writeUInt32LE(dataBuf.length, 18);
    localHdr.writeUInt32LE(dataBuf.length, 22);
    localHdr.writeUInt16LE(nameBuf.length, 26);
    localHdr.writeUInt16LE(0, 28);

    localParts.push(localHdr, nameBuf, dataBuf);

    const centralHdr = Buffer.alloc(46);
    centralHdr.writeUInt32LE(0x02014b50, 0);
    centralHdr.writeUInt16LE(20, 4);
    centralHdr.writeUInt16LE(20, 6);
    centralHdr.writeUInt16LE(0, 8);
    centralHdr.writeUInt16LE(0, 10);
    centralHdr.writeUInt16LE(0, 12);
    centralHdr.writeUInt16LE(0, 14);
    centralHdr.writeUInt32LE(crc, 16);
    centralHdr.writeUInt32LE(dataBuf.length, 20);
    centralHdr.writeUInt32LE(dataBuf.length, 24);
    centralHdr.writeUInt16LE(nameBuf.length, 28);
    centralHdr.writeUInt16LE(0, 30);
    centralHdr.writeUInt16LE(0, 32);
    centralHdr.writeUInt16LE(0, 34);
    centralHdr.writeUInt16LE(0, 36);
    centralHdr.writeUInt32LE(0, 38);
    centralHdr.writeUInt32LE(localOffset, 42);

    centralParts.push(centralHdr, nameBuf);
    localOffset += localHdr.length + nameBuf.length + dataBuf.length;
  }

  const centralBuf = Buffer.concat(centralParts);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(0, 4);
  eocd.writeUInt16LE(0, 6);
  eocd.writeUInt16LE(entries.length, 8);
  eocd.writeUInt16LE(entries.length, 10);
  eocd.writeUInt32LE(centralBuf.length, 12);
  eocd.writeUInt32LE(localOffset, 16);
  eocd.writeUInt16LE(0, 20);

  return new Uint8Array(Buffer.concat([...localParts, centralBuf, eocd]));
}

async function stopChildProcess(proc: ChildProcessWithoutNullStreams | null): Promise<void> {
  if (proc && proc.exitCode === null) {
    proc.kill('SIGTERM');
    await new Promise<void>((resolve) => {
      const killTimer = setTimeout(() => {
        if (proc && proc.exitCode === null) {
          proc.kill('SIGKILL');
        }
        resolve();
      }, 3000);
      proc.once('exit', () => {
        clearTimeout(killTimer);
        resolve();
      });
    });
  }
}

describe('Live Python TLS Agent <-> TypeScript Mobile Client End-to-End Contract', () => {
  const repoRoot = path.resolve(__dirname, '..', '..');
  let tempCfgDir = '';
  let agentProc: ChildProcessWithoutNullStreams | null = null;
  let agentPort = 0;
  let agentPairingUri = '';
  let pyBin = '';

  beforeAll(async () => {
    __resetSecureStoreMock();
    tempCfgDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ally-live-contract-'));
    agentPort = await getFreeLocalPort();
    pyBin = resolvePythonExecutable(repoRoot);

    agentProc = spawn(
      pyBin,
      [
        '-m',
        'ally_companion',
        'agent',
        '--demo',
        '--bind',
        '127.0.0.1',
        '--port',
        String(agentPort),
      ],
      {
        cwd: repoRoot,
        env: {
          ...process.env,
          PYTHONDONTWRITEBYTECODE: '1',
          PYTHONUNBUFFERED: '1',
          PYTHONPATH: path.join(repoRoot, 'src'),
          ALLY_COMPANION_CONFIG_DIR: tempCfgDir,
        },
      },
    );

    agentPairingUri = await new Promise<string>((resolve, reject) => {
      let combinedOut = '';
      let errOut = '';
      const timer = setTimeout(() => {
        reject(
          new Error(
            `Timed out waiting for Python agent pairing URI.\nSTDOUT:\n${combinedOut}\nSTDERR:\n${errOut}`,
          ),
        );
      }, 15000);

      const checkLines = () => {
        const match = combinedOut.match(/(allypair:\/\/v1\?[^\s\r\n]+)/);
        if (match && combinedOut.includes('listening on https://')) {
          clearTimeout(timer);
          resolve(match[1]);
        }
      };

      agentProc!.stdout.on('data', (chunk: Buffer) => {
        combinedOut += chunk.toString('utf8');
        checkLines();
      });
      agentProc!.stderr.on('data', (chunk: Buffer) => {
        errOut += chunk.toString('utf8');
      });
      agentProc!.once('exit', (code) => {
        clearTimeout(timer);
        reject(
          new Error(
            `Python agent exited early (code=${String(code)}).\nSTDOUT:\n${combinedOut}\nSTDERR:\n${errOut}`,
          ),
        );
      });
    });
  }, 25000);

  afterAll(async () => {
    await stopChildProcess(agentProc);
    if (tempCfgDir && fs.existsSync(tempCfgDir)) {
      fs.rmSync(tempCfgDir, { recursive: true, force: true });
    }
  });

  it('matches Python derive_manual_fallback_code bit-for-bit across shared token vectors', () => {
    const vectors = [
      'tok_alpha_1234567890abcdef',
      '  padded_token_value_987654321  ',
      'QrToken-With_Base64Url-Chars_001',
      'Z9Y8X7W6V5U4T3S2R1Q0',
    ];
    const pyScript = [
      'import json, sys',
      'from ally_companion.api.pairing import derive_manual_fallback_code',
      'vecs = json.loads(sys.argv[1])',
      'print(json.dumps([derive_manual_fallback_code(v) for v in vecs]))',
    ].join('; ');
    const out = spawnSync(pyBin, ['-c', pyScript, JSON.stringify(vectors)], {
      env: {
        ...process.env,
        PYTHONDONTWRITEBYTECODE: '1',
        PYTHONPATH: path.join(repoRoot, 'src'),
      },
      encoding: 'utf8',
      timeout: 8000,
    });
    expect(out.status).toBe(0);
    const pyCodes = JSON.parse(out.stdout.trim()) as string[];
    const tsCodes = vectors.map((v) => deriveManualSetupCode(v));
    expect(tsCodes).toEqual(pyCodes);
  });

  it('validates full CompanionApiClient surface, companionStore.probeAndRefreshAll(), SSE frames, multi-chunk >4 MiB + 0-byte destinationUri downloads, and revocation', async () => {
    const parsedQr = parsePairingQrUri(agentPairingUri);
    expect(parsedQr.role).toBe('handheld');
    expect(parsedQr.endpoints).toContain(`https://127.0.0.1:${agentPort}`);
    const baseUrl = `https://127.0.0.1:${agentPort}`;

    // 1. Wrong SPKI pin is hard-rejected during TLS handshake
    const wrongPin = bytesToBase64Url(csprngBytes(32));
    await expect(
      AllyTls.pinnedRequest({
        url: `${baseUrl}/api/v1/ping`,
        method: 'GET',
        pinnedSpkiSha256: wrongPin,
        timeoutMs: 5000,
      }),
    ).rejects.toThrow(TlsPinMismatchError);

    // 2. Complete POST /api/v1/pair/complete with real single-use QR token + SPKI pin
    const paired = await completeQrPairingHandshake({
      qr: parsedQr,
      clientName: 'Contract Test iPhone',
      platform: 'ios',
    });
    expect(paired.credentials.pinnedSpkiSha256).toBe(parsedQr.spkiSha256);

    // 3. Exercise companionStore.registerPairedDevice -> probeAndRefreshAll() across all 9 concurrent Zod endpoints!
    await useCompanionStore.getState().registerPairedDevice(
      {
        deviceId: paired.response.device_id,
        deviceName: paired.response.device_name,
        role: paired.response.role,
        endpoints: paired.endpoints,
        lastSyncedAtMs: null,
      },
      paired.credentials,
    );
    expect(useCompanionStore.getState().lastError).toBeNull();
    const storeSnaps = useCompanionStore.getState().getActiveSnapshots();
    expect(storeSnaps.overview?.device_id).toBe(parsedQr.deviceId);
    expect(storeSnaps.doctor?.read_only).toBe(true);
    expect((storeSnaps.games ?? []).length).toBeGreaterThanOrEqual(1);
    expect((storeSnaps.saveSnapshots ?? []).length).toBeGreaterThanOrEqual(1);
    expect((storeSnaps.modsGames?.active ?? []).length).toBeGreaterThanOrEqual(1);
    expect((storeSnaps.presets?.presets ?? []).length).toBe(3);
    expect((storeSnaps.streaming?.apps ?? []).length).toBeGreaterThanOrEqual(4);
    expect((storeSnaps.fileRoots ?? []).length).toBeGreaterThanOrEqual(4);
    expect(storeSnaps.pairedClients?.[0]?.is_self).toBe(true);

    const resolver = new EndpointResolver();
    await resolver.resolve(paired.endpoints);
    const client = new CompanionApiClient({
      isDemoMode: false,
      resolver,
      candidates: paired.endpoints,
      credentials: paired.credentials,
    });

    // 4. Exercise remaining CompanionApiClient endpoints against real Python payloads
    const movePrev = await client.previewSteamMove('413150', 'D:');
    expect(movePrev.dry_run).toBe(true);
    expect(movePrev.can_proceed).toBe(true);

    const shaderPrev = await client.previewOrCleanOrphanedShaderCaches(true);
    expect(shaderPrev.dry_run).toBe(true);
    const shaderClean = await client.previewOrCleanOrphanedShaderCaches(false, await approve(paired.credentials));
    expect(shaderClean.dry_run).toBe(false);

    const saveBakPrev = await client.previewSaveBackup();
    expect(saveBakPrev.dry_run).toBe(true);

    const snaps = await client.fetchSaveSnapshots();
    const saveRestPrev = await client.previewSaveRestore(snaps[0].snapshot_id);
    expect(saveRestPrev.will_create_pre_restore_snapshot).toBe(true);

    const modDetail = await client.fetchModDetail('413150');
    expect(modDetail.game.adapter).toBe('SMAPI');

    const { items: catalogItems } = await client.searchModCatalog('413150', '');
    expect(catalogItems.length).toBeGreaterThanOrEqual(1);
    expect(catalogItems[0].download_url.startsWith('https://')).toBe(true);

    const presetPrev = await client.previewPresetApply('hibernate_on_power_button');
    expect(presetPrev.dry_run).toBe(true);
    expect(presetPrev.changes_summary.length).toBeGreaterThanOrEqual(1);

    const wakeGuardPrev = await client.previewPresetApply('bag_safe_wake_guard');
    expect(wakeGuardPrev.dry_run).toBe(true);
    expect(wakeGuardPrev.requires_admin).toBe(false);

    // Wave A-C endpoints: capabilities, battery, hung game rescue, media, and travel readiness
    const caps = await client.fetchCapabilities();
    expect(caps.ok).toBe(true);
    expect(caps.ordered.map((c) => c.id)).toEqual([
      'saves',
      'playtime',
      'mods',
      'emulation',
      'streaming',
      'phone_companion',
      'remote_tailscale',
    ]);
    expect(caps.capabilities.saves?.id).toBe('saves');

    const capSetup = await client.runCapabilitySetup('mods', 'enable_mods_workspace');
    expect(capSetup.ok).toBe(true);
    expect(capSetup.capability_id).toBe('mods');

    // Confirmation-gated setup action (register_nxm_bridge) requires X-Ally-User-Confirmed
    await expect(
      client.runCapabilitySetup('mods', 'register_nxm_bridge'),
    ).rejects.toMatchObject({
      status: 403,
      code: 'CONFIRMATION_REQUIRED',
    });

    const nxmSetupOk = await client.runCapabilitySetup(
      'mods',
      'register_nxm_bridge',
      undefined,
      await approve(paired.credentials),
    );
    expect(nxmSetupOk.ok).toBe(true);
    expect(nxmSetupOk.action_id).toBe('register_nxm_bridge');
    await new Promise((r) => setTimeout(r, 1200));

    const battDiag = await client.fetchBatteryDiagnostics();
    expect(battDiag.ok).toBe(true);
    expect(battDiag.bag_safety_status).toBe('protected');

    const rescueList = await client.fetchRescueProcesses();
    expect(rescueList.ok).toBe(true);
    expect(rescueList.processes.length).toBeGreaterThanOrEqual(1);

    // POST /api/v1/rescue/close WITHOUT X-Ally-User-Confirmed MUST fail with 403 CONFIRMATION_REQUIRED
    await expect(
      client.closeHungProcess(14820, 'Cyberpunk2077.exe', {}, true),
    ).rejects.toMatchObject({
      status: 403,
      code: 'CONFIRMATION_REQUIRED',
    });

    // POST /api/v1/rescue/close WITH X-Ally-User-Confirmed succeeds for user-session game
    const closedGame = await client.closeHungProcess(
      14820,
      'Cyberpunk2077.exe',
      await approve(paired.credentials),
      true,
    );
    expect(closedGame.ok).toBe(true);
    expect(closedGame.closed).toBe(true);

    // Protected process (System / sshd) is hard-blocked even with confirmation header
    await expect(
      client.closeHungProcess(
        4,
        'System',
        await approve(paired.credentials),
        true,
      ),
    ).rejects.toMatchObject({
      status: 400,
      code: 'SAFETY_VIOLATION',
    });

    const mediaList = await client.fetchMedia('all', 20);
    expect(mediaList.ok).toBe(true);
    expect(mediaList.items.length).toBeGreaterThanOrEqual(1);

    const travel = await client.fetchTravelReadiness();
    expect(travel.ok).toBe(true);
    expect(travel.score_total).toBe(6);
    expect(travel.checks.length).toBe(6);

    const powerPrev = await client.previewPowerAction('hibernate');
    expect(powerPrev.dry_run).toBe(true);
    expect(powerPrev.disconnect_warning.length).toBeGreaterThan(10);

    const inboxEntriesBefore = await client.listFiles('inbox', '');
    expect(Array.isArray(inboxEntriesBefore)).toBe(true);

    // 5. SSE GET /api/v1/events frame parses cleanly against WsEventSchema
    const ssePath = '/api/v1/events?max_events=1';
    const sseSigned = signCanonicalRequest({
      method: 'GET',
      rawPathAndQuery: ssePath,
      clientId: paired.credentials.clientId,
      privateKeyHex: paired.credentials.privateKeyHex,
    });
    const sseResp = await AllyTls.pinnedRequest({
      url: `${baseUrl}${ssePath}`,
      method: 'GET',
      pinnedSpkiSha256: parsedQr.spkiSha256,
      headers: { ...sseSigned.headers },
      timeoutMs: 20000,
    });
    expect(sseResp.status).toBe(200);
    const dataLine = sseResp.bodyText
      .split('\n')
      .find((ln) => ln.startsWith('data: '));
    expect(dataLine).toBeDefined();
    const parsedWsEvent = WsEventSchema.parse(JSON.parse(dataLine!.slice(6)));
    expect(parsedWsEvent.event).toBe('system.heartbeat');

    // 6. Exact duplicate nonce replay is rejected with HTTP 401 AUTH_REPLAY_DETECTED
    const replayNonce = generateNonceHex(16);
    const replayTs = Date.now();
    const signedReq = signCanonicalRequest({
      method: 'GET',
      rawPathAndQuery: '/api/v1/devices',
      clientId: paired.credentials.clientId,
      privateKeyHex: paired.credentials.privateKeyHex,
      timestampMs: replayTs,
      nonceHex: replayNonce,
    });
    const firstAttempt = await AllyTls.pinnedRequest({
      url: `${baseUrl}/api/v1/devices`,
      method: 'GET',
      pinnedSpkiSha256: parsedQr.spkiSha256,
      headers: { ...signedReq.headers },
    });
    expect(firstAttempt.status).toBe(200);
    const replayAttempt = await AllyTls.pinnedRequest({
      url: `${baseUrl}/api/v1/devices`,
      method: 'GET',
      pinnedSpkiSha256: parsedQr.spkiSha256,
      headers: { ...signedReq.headers },
    });
    expect(replayAttempt.status).toBe(401);
    expect((JSON.parse(replayAttempt.bodyText) as { error: { code: string } }).error.code).toBe(
      'AUTH_REPLAY_DETECTED',
    );

    // 7. overwrite=true upload WITHOUT X-Ally-User-Confirmed is blocked with 403 CONFIRMATION_REQUIRED
    const tinyBytes = new TextEncoder().encode('hello');
    const overwriteUnconfirmedBody = JSON.stringify({
      root: 'inbox',
      rel_path: 'OverwriteGuard.txt',
      total_bytes: tinyBytes.byteLength,
      sha256: sha256Hex(tinyBytes),
      chunk_size: 65536,
      overwrite: true,
      idempotency_key: generateNonceHex(16),
    });
    const unconfSigned = signCanonicalRequest({
      method: 'POST',
      rawPathAndQuery: '/api/v1/transfers/uploads',
      clientId: paired.credentials.clientId,
      privateKeyHex: paired.credentials.privateKeyHex,
      body: overwriteUnconfirmedBody,
    });
    const unconfResp = await AllyTls.pinnedRequest({
      url: `${baseUrl}/api/v1/transfers/uploads`,
      method: 'POST',
      pinnedSpkiSha256: parsedQr.spkiSha256,
      headers: { ...unconfSigned.headers, 'Content-Type': 'application/json' },
      bodyText: overwriteUnconfirmedBody,
    });
    expect(unconfResp.status).toBe(403);
    expect((JSON.parse(unconfResp.bodyText) as { error: { code: string } }).error.code).toBe(
      'CONFIRMATION_REQUIRED',
    );

    // 8. Multi-chunk (> 4 MiB) + 0-byte upload & downloadFileResumable with destinationUri populated
    const largePayload = new Uint8Array(4 * 1024 * 1024 + 256 * 1024); // 4.25 MiB -> 2x 4 MiB chunks
    for (let i = 0; i < largePayload.length; i += 1) {
      largePayload[i] = (i * 29 + 7) & 0xff;
    }
    const largeUp = await uploadFileResumable({
      root: 'inbox',
      relPath: 'Large4MiBPlus.bin',
      payloadBytes: largePayload,
      overwrite: true,
      confirmHeaders: await approve(paired.credentials),
      candidates: paired.endpoints,
      resolver,
      credentials: paired.credentials,
    });
    expect(largeUp.bytes).toBe(largePayload.byteLength);

    const destLargePath = path.join(tempCfgDir, 'downloaded_large.bin');
    const largeDl = await downloadFileResumable({
      root: 'inbox',
      relPath: 'Large4MiBPlus.bin',
      destinationUri: `file://${destLargePath}`,
      candidates: paired.endpoints,
      resolver,
      credentials: paired.credentials,
    });
    expect(largeDl.totalBytes).toBe(largePayload.byteLength);
    expect(largeDl.bytes.byteLength).toBe(0);
    expect(largeDl.sha256Hex).toBe(sha256Hex(largePayload));
    expect(fs.readFileSync(destLargePath).byteLength).toBe(largePayload.byteLength);

    const emptyPayload = new Uint8Array(0);
    await uploadFileResumable({
      root: 'inbox',
      relPath: 'ZeroByte.txt',
      payloadBytes: emptyPayload,
      confirmHeaders: await approve(paired.credentials),
      candidates: paired.endpoints,
      resolver,
      credentials: paired.credentials,
    });
    const destZeroPath = path.join(tempCfgDir, 'downloaded_zero.txt');
    const zeroDl = await downloadFileResumable({
      root: 'inbox',
      relPath: 'ZeroByte.txt',
      destinationUri: `file://${destZeroPath}`,
      candidates: paired.endpoints,
      resolver,
      credentials: paired.credentials,
    });
    expect(zeroDl.totalBytes).toBe(0);
    expect(zeroDl.bytes.byteLength).toBe(0);
    expect(zeroDl.sha256Hex).toBe(sha256Hex(emptyPayload));

    // 8b. Exercise execute* tracked-job endpoints against live Python agent --demo (where fast jobs
    // can transition straight to 'completed') AND verify idempotent HTTP 202 retry after completion!
    const confirmHdrs = await approve(paired.credentials);
    const saveIdemKey = `idem_save_bak_${generateNonceHex(12)}`;
    const saveJob1 = await client.executeSaveBackup(confirmHdrs, saveIdemKey);
    expect(saveJob1.job_id.length).toBeGreaterThan(0);

    let saveJobStatus = await client.fetchJobStatus(saveJob1.job_id);
    for (
      let i = 0;
      i < 40 && (saveJobStatus.status === 'queued' || saveJobStatus.status === 'running');
      i += 1
    ) {
      await new Promise((r) => setTimeout(r, 50));
      saveJobStatus = await client.fetchJobStatus(saveJob1.job_id);
    }
    expect(saveJobStatus.status).toBe('completed');

    // Retry with identical idempotencyKey AFTER job reached terminal 'completed' status -> HTTP 202 parses cleanly!
    const saveJobRetry = await client.executeSaveBackup(confirmHdrs, saveIdemKey);
    expect(saveJobRetry.job_id).toBe(saveJob1.job_id);
    expect(saveJobRetry.status).toBe('completed');

    const moveJob = await client.executeSteamMove('413150', 'D:', confirmHdrs);
    expect(moveJob.job_id.length).toBeGreaterThan(0);

    const sdPrev = await client.previewSdNtfsMigration('D:', 'internal_ssd');
    expect(sdPrev.dry_run).toBe(true);
    const sdJob = await client.executeSdNtfsMigration('D:', 'internal_ssd', confirmHdrs);
    expect(sdJob.job_id.length).toBeGreaterThan(0);

    // 9. Revoke device cleanly & confirm subsequent Ed25519 requests fail with 401 AUTH_REVOKED
    await client.revokePairedDevice('self', await approve(paired.credentials));
    await expect(client.fetchOverview()).rejects.toMatchObject({
      status: 401,
      code: 'AUTH_REVOKED',
    });
  }, 40000);

  it('installs non-default mobile FOMOD selection on disk and detects asleep handheld via real Python bridge /api/v1/ping', async () => {
    const sbDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ally-live-fomod-bridge-'));
    const livePort = await getFreeLocalPort();
    const bridgePort = await getFreeLocalPort();
    let liveProc: ChildProcessWithoutNullStreams | null = null;

    const helperScript = `
import json, os, sys, threading, time
from pathlib import Path
from ally_companion.api.pairing import build_pairing_uri
from ally_companion.api.server import create_mobile_server
from ally_companion.config import CompanionConfig
from ally_companion.safety import sha256_file
from ally_companion.transport.base import CommandResult

root = Path(sys.argv[1])
live_port = int(sys.argv[2])
bridge_port = int(sys.argv[3])

class _SandboxTx:
    mode_name = "local_handheld"
    target_label = "Sandbox"
    def __init__(self, online: bool):
        self.online = online
        self.steam_root = root / "Steam"
        self.backup_root = root / "AllyCompanion"
        self.user_profile = root / "Users" / "Player"
        self.d_card_root = root / "D_Card"
        stardew = self.steam_root / "steamapps" / "common" / "Stardew Valley"
        for d in (stardew, self.d_card_root, self.backup_root / "Inbox", self.backup_root / "Saves", self.user_profile / "Downloads", self.user_profile / "Pictures" / "Screenshots"):
            d.mkdir(parents=True, exist_ok=True)
        (self.d_card_root / "sample_rom.bin").write_bytes(b"SD_CARD_SAMPLE_DATA")
        (self.steam_root / "steamapps" / "appmanifest_413150.acf").write_text(
            '"AppState"\\n{\\n\\t"appid"\\t\\t"413150"\\n\\t"name"\\t\\t"Stardew Valley"\\n\\t"installdir"\\t\\t"Stardew Valley"\\n\\t"SizeOnDisk"\\t\\t"512"\\n}\\n',
            encoding="utf-8",
        )
    def probe(self):
        return {"ok": self.online, "message": "ok" if self.online else "Handheld asleep"}
    def run_powershell(self, script, timeout=30):
        if "Get-Partition" in script and "Get-Volume" in script:
            return CommandResult(0, json.dumps({
                "is_admin": False,
                "system_drive": "C",
                "user_profile": str(self.user_profile),
                "target": {
                    "exists": True, "letter": "D", "label": "SD", "fs": "exFAT", "health": "Healthy",
                    "drive_type": "Removable", "size_bytes": 128 * 1024**3, "free_bytes": 127 * 1024**3,
                    "disk_number": 1, "partition_number": 1, "volume_serial": "1A2B3C4D", "total_bytes": 128 * 1024**3, "bus_type": "SD", "media_type": "Unspecified",
                    "is_boot": False, "is_system": False, "is_readonly": False, "is_offline": False,
                    "is_efi": False, "gpt_type": "", "has_pagefile": False, "is_os_volume": False,
                },
                "volumes": [
                    {"letter": "C", "fs": "NTFS", "label": "OS", "free_bytes": 80 * 1024**3, "total_bytes": 512 * 1024**3},
                    {"letter": "D", "fs": "exFAT", "label": "SD", "free_bytes": 127 * 1024**3, "total_bytes": 128 * 1024**3},
                ],
                "processes": [{"name": "explorer", "path": r"C:\\Windows\\explorer.exe"}],
            }), "")
        return CommandResult(0, "explorer", "")
    def run_python(self, script, timeout=30):
        import subprocess
        if '"volumes": vols' in script and "probe_volumes_fallback" in script:
            return CommandResult(0, json.dumps({
                "username": "Player",
                "user_profile": str(self.user_profile),
                "steam_path": str(self.steam_root),
                "steam_libraries": [str(self.steam_root)],
                "xbox_roots": [], "epic_roots": [], "gog_roots": [], "emulation_roots": [],
                "volumes": [{"letter": "C", "root": str(root), "fs": "NTFS", "label": "OS", "free_bytes": 50 * 1024**3, "total_bytes": 256 * 1024**3}],
            }), "")
        if "battery_report_xml" in script and "rtcwake_qh_raw" in script:
            return CommandResult(0, json.dumps({
                "battery_report_xml": (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<BatteryReport xmlns="http://schemas.microsoft.com/battery/2012">'
                    '<Batteries><Battery>'
                    '<Id>ASUS-RC72LA</Id><Chemistry>LIon</Chemistry>'
                    '<DesignCapacity>80000</DesignCapacity><FullChargeCapacity>77600</FullChargeCapacity>'
                    '<CycleCount>18</CycleCount>'
                    '</Battery></Batteries></BatteryReport>'
                ),
                "battery_report_error": "",
                "win32_battery": {"estimated_charge_remaining": 76, "battery_status": 1},
                "system_power": {"battery_percent": 76, "on_ac": False},
                "lastwake_raw": "Wake History Count - 0",
                "waketimers_raw": (
                    "Timer set by [SERVICE] \\\\Device\\\\HarddiskVolume3\\\\Windows\\\\System32\\\\svchost.exe "
                    "(SystemEventsBroker) expires at 3:00:00 AM on 12/23/2026.\\n"
                    "  Reason: Windows will execute 'NT TASK\\\\Microsoft\\\\Windows\\\\UpdateOrchestrator\\\\Schedule Wake To Work'."
                ),
                "requests_raw": "DISPLAY:\\nNone.\\n\\nSYSTEM:\\nNone.\\n",
                "rtcwake_qh_raw": (
                    "    Current AC Power Setting Index: 0x00000002\\n"
                    "    Current DC Power Setting Index: 0x00000002\\n"
                ),
                "power_button": {
                    "scheme_count": 4,
                    "all_schemes_hibernate": False,
                    "dc_index": 1,
                    "ac_index": 1,
                },
            }), "")
        patched_script = script.replace(json.dumps("D:\\\\"), json.dumps(str(self.d_card_root)))
        proc = subprocess.run([sys.executable, "-c", patched_script], capture_output=True, text=True, timeout=timeout, check=False)
        return CommandResult(proc.returncode, proc.stdout, proc.stderr)
    def upload_file(self, lp, rp, **kw):
        p = Path(rp); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(Path(lp).read_bytes())
        return {"ok": True, "bytes": p.stat().st_size, "sha256": sha256_file(p)}
    def download_file(self, rp, lp, **kw):
        p = Path(lp); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(Path(rp).read_bytes())
        return {"ok": True, "bytes": p.stat().st_size, "sha256": sha256_file(p)}

live_tx = _SandboxTx(online=True)
cfg = CompanionConfig(mode="local_handheld", data_root=str(live_tx.backup_root))
srv_a, st_a = create_mobile_server(
    role="handheld", bind_host="127.0.0.1", port=live_port, cfg=cfg,
    tls_dir=root / "tls_a", devices_path=root / "dev_a.json", transport_override=live_tx,
)
sess_a = st_a.pairing_manager.start_pairing(
    spki_sha256_b64url=st_a.tls_identity.spki_sha256_b64url,
    endpoints=[f"https://127.0.0.1:{live_port}"],
)
uri_a = build_pairing_uri(
    device_id=st_a.pairing_manager.device_id, role="handheld", device_name="Sandbox Ally",
    spki_sha256_b64url=st_a.tls_identity.spki_sha256_b64url,
    pairing_token=sess_a.pairing_token, endpoints=[f"https://127.0.0.1:{live_port}"],
)

asleep_tx = _SandboxTx(online=False)
srv_b, st_b = create_mobile_server(
    role="bridge", bind_host="127.0.0.1", port=bridge_port, cfg=CompanionConfig(mode="remote_ssh", host="192.168.1.99"),
    tls_dir=root / "tls_b", devices_path=root / "dev_b.json", transport_override=asleep_tx,
)
threading.Thread(target=srv_a.serve_forever, daemon=True).start()
threading.Thread(target=srv_b.serve_forever, daemon=True).start()
print(json.dumps({"uri_a": uri_a, "bridge_spki": st_b.tls_identity.spki_sha256_b64url, "bridge_id": st_b.pairing_manager.device_id}), flush=True)
while True:
    time.sleep(0.5)
`;

    try {
      liveProc = spawn(pyBin, ['-c', helperScript, sbDir, String(livePort), String(bridgePort)], {
        cwd: repoRoot,
        env: {
          ...process.env,
          PYTHONDONTWRITEBYTECODE: '1',
          PYTHONUNBUFFERED: '1',
          PYTHONPATH: path.join(repoRoot, 'src'),
          ALLY_COMPANION_CONFIG_DIR: sbDir,
        },
      });

      const meta = await new Promise<{ uri_a: string; bridge_spki: string; bridge_id: string }>(
        (resolve, reject) => {
          let buf = '';
          const t = setTimeout(() => reject(new Error(`Timeout starting helper: ${buf}`)), 15000);
          liveProc!.stdout.on('data', (chunk: Buffer) => {
            buf += chunk.toString('utf8');
            const nl = buf.indexOf('\n');
            if (nl >= 0) {
              clearTimeout(t);
              resolve(JSON.parse(buf.slice(0, nl).trim()));
            }
          });
        },
      );

      // A. Real Python role="bridge" server with asleep handheld -> EndpointResolver detects HANDHELD_ASLEEP!
      const bridgeResolver = new EndpointResolver();
      const bridgeRes = await bridgeResolver.resolve([
        {
          kind: 'pc_bridge',
          url: `https://127.0.0.1:${bridgePort}`,
          spkiSha256: meta.bridge_spki,
          expectedDeviceId: meta.bridge_id,
        },
      ]);
      expect(bridgeRes.state).toBe('HANDHELD_ASLEEP');
      expect(bridgeRes.activeEndpoint).toBeNull();

      // B. Pair with live handheld server, upload FOMOD zip, select NON-DEFAULT "Ultra Sharp" via synthetic group ID, and verify disk extraction!
      const qr = parsePairingQrUri(meta.uri_a);
      const paired = await completeQrPairingHandshake({
        qr,
        clientName: 'FOMOD Tester',
        platform: 'android',
      });
      const resolver = new EndpointResolver();
      await resolver.resolve(paired.endpoints);
      const client = new CompanionApiClient({
        isDemoMode: false,
        resolver,
        candidates: paired.endpoints,
        credentials: paired.credentials,
      });

      // Full non-demo useCompanionStore.probeAndRefreshAll() against live collect_overview_snapshot (winreg=None -> fast_startup_enabled=None before enrichment)
      await useCompanionStore.getState().registerPairedDevice(
        {
          deviceId: paired.response.device_id,
          deviceName: paired.response.device_name,
          role: paired.response.role,
          endpoints: paired.endpoints,
          lastSyncedAtMs: null,
        },
        paired.credentials,
      );
      const liveStoreState = useCompanionStore.getState();
      expect(liveStoreState.lastError).toBeNull();
      const liveSnaps = liveStoreState.getActiveSnapshots();
      expect(typeof liveSnaps.overview?.system.fast_startup_enabled).toBe('boolean');
      expect(typeof liveSnaps.overview?.system.all_schemes_hibernate).toBe('boolean');
      expect(liveSnaps.games?.some((g) => g.name === 'Stardew Valley')).toBe(true);

      // Non-elevated (is_admin=False) SD NTFS preview returns structured blockers, while execute returns 403 ADMIN_REQUIRED
      const sdPreview = await client.previewSdNtfsMigration('D:', 'internal_ssd', 'AllySD');
      expect(sdPreview.is_admin_available).toBe(false);
      expect(sdPreview.can_proceed).toBe(false);

      let adminErr: CompanionApiError | null = null;
      try {
        await client.executeSdNtfsMigration('D:', 'internal_ssd', await approve(paired.credentials));
      } catch (err) {
        if (err instanceof CompanionApiError) {
          adminErr = err;
        } else {
          throw err;
        }
      }
      expect(adminErr).not.toBeNull();
      expect(adminErr?.status).toBe(403);
      expect(adminErr?.code).toBe('ADMIN_REQUIRED');

      // Live catalog search (&live=1) against non-demo Stardew Valley game_id
      const { items: liveCatalog } = await client.searchModCatalog('413150', 'SMAPI');
      expect(liveCatalog.some((c) => c.name.includes('SMAPI'))).toBe(true);

      // Non-demo GET /api/v1/battery against unhardened Windows 11 handheld state returns bag_safety_status === 'attention'
      const liveBatt = await client.fetchBatteryDiagnostics();
      expect(liveBatt.ok).toBe(true);
      expect(liveBatt.bag_safety_status).toBe('attention');
      expect(liveBatt.power_button_hibernate).toBe(false);
      expect(liveBatt.rtcwake_dc_index).toBe(2);
      expect(liveBatt.has_windows_update_wake_timer).toBe(true);
      expect(liveBatt.wake_timers.length).toBe(1);

      const fomodXml = new TextEncoder().encode(`<?xml version="1.0" encoding="UTF-8"?>
<config>
  <moduleName>Handheld HD Pack</moduleName>
  <installSteps order="Explicit">
    <installStep name="Quality Preset">
      <optionalFileGroups order="Explicit">
        <group name="Texture Tier" type="SelectExactlyOne">
          <plugins order="Explicit">
            <plugin name="Balanced 1080p">
              <description>Recommended default</description>
              <files><file source="balanced/tier.txt" destination="HDPack/tier.txt"/></files>
              <typeDescriptor><type name="Recommended"/></typeDescriptor>
            </plugin>
            <plugin name="Ultra Sharp">
              <description>Non-default user choice</description>
              <files><file source="ultra/tier.txt" destination="HDPack/tier.txt"/></files>
              <typeDescriptor><type name="Optional"/></typeDescriptor>
            </plugin>
          </plugins>
        </group>
      </optionalFileGroups>
    </installStep>
  </installSteps>
</config>`);
      const zipBytes = buildStoreZipArchive([
        { name: 'fomod/ModuleConfig.xml', data: fomodXml },
        { name: 'balanced/tier.txt', data: new TextEncoder().encode('BALANCED_DEFAULT') },
        { name: 'ultra/tier.txt', data: new TextEncoder().encode('ULTRA_NON_DEFAULT_SELECTED') },
      ]);

      const uploaded = await uploadFileResumable({
        root: 'inbox',
        relPath: 'FomodChoiceTest.zip',
        payloadBytes: zipBytes,
        confirmHeaders: await approve(paired.credentials),
        candidates: paired.endpoints,
        resolver,
        credentials: paired.credentials,
      });

      const preview = await client.previewModInstall('413150', {
        type: 'upload',
        upload_id: uploaded.upload_id,
      });
      expect(preview.has_fomod).toBe(true);
      const steps = preview.fomod_steps ?? [];
      const defaults = buildDefaultFomodSelections(steps);
      const groupKey = steps[0].groups[0].id;
      expect(groupKey).toMatch(/^group_0_0_/);
      expect(defaults[groupKey]).toEqual(['Balanced 1080p']);

      // Override with non-default "Ultra Sharp" and install!
      const nonDefaultChoices = { ...defaults, [groupKey]: ['Ultra Sharp'] };
      const installJob = await client.executeModInstall(
        '413150',
        { type: 'upload', upload_id: uploaded.upload_id },
        nonDefaultChoices,
        await approve(paired.credentials),
      );

      let jobStatus = await client.fetchJobStatus(installJob.job_id);
      for (let attempt = 0; attempt < 40 && (jobStatus.status === 'queued' || jobStatus.status === 'running'); attempt += 1) {
        await new Promise((r) => setTimeout(r, 100));
        jobStatus = await client.fetchJobStatus(installJob.job_id);
      }
      expect(jobStatus.status).toBe('completed');

      const installedTierPath = path.join(
        sbDir,
        'Steam',
        'steamapps',
        'common',
        'Stardew Valley',
        'Mods',
        'HDPack',
        'tier.txt',
      );
      expect(fs.existsSync(installedTierPath)).toBe(true);
      expect(fs.readFileSync(installedTierPath, 'utf8')).toBe('ULTRA_NON_DEFAULT_SELECTED');
    } finally {
      await stopChildProcess(liveProc);
      fs.rmSync(sbDir, { recursive: true, force: true });
    }
  }, 35000);
});
