import { Buffer as NodeBuffer } from 'node:buffer';
import * as fs from 'node:fs';
import * as http from 'node:http';
import * as os from 'node:os';
import * as path from 'node:path';
import { completeQrPairingHandshake } from '../src/api/client';
import {
  EndpointResolver,
  type PairedEndpointConfig,
} from '../src/api/endpointResolver';
import {
  NonRetryableTransferHttpError,
  buildSafeFileUri,
  downloadFileResumable,
  uploadFileResumable,
  type TransferProgressSnapshot,
} from '../src/api/transfers';
import {
  parsePairingQrUri,
  sha256Hex,
  verifyCanonicalRequestSignature,
} from '../src/security/ed25519Auth';
import {
  __getMaxSliceReadBytesObserved,
  __resetFileSystemReadTelemetry,
} from './mocks/expoFileSystemMock';
import { __resetSecureStoreMock } from './mocks/expoSecureStoreMock';
import {
  generateEphemeralSelfSignedCert,
  startLocalPinnedTlsServer,
  type EphemeralTlsCert,
  type RunningTestHttpsServer,
} from './helpers/tlsTestServer';

interface SharedStagingUpload {
  totalBytes: number;
  expectedFullSha256: string;
  chunkSize: number;
  chunks: Map<number, NodeBuffer>;
}

describe('Endpoint auto-failover (LAN -> Tailscale -> Bridge -> Asleep) & chunked upload resume', () => {
  const DEVICE_ID = 'ally-handheld-uuid-100';
  const BRIDGE_ID = 'home-pc-bridge-uuid-200';
  const PAIRING_TOKEN = 'valid_single_use_pairing_token_abcdef123456';

  let handheldCert: EphemeralTlsCert;
  let bridgeCert: EphemeralTlsCert;

  let lanServer: RunningTestHttpsServer | null = null;
  let tailscaleServer: RunningTestHttpsServer | null = null;
  let bridgeServer: RunningTestHttpsServer | null = null;

  let bridgeHandheldReachable = true;
  let perHandheldBridgeReachable: Record<string, boolean> = {};
  let dropLanAfterChunkIndex: number | null = null;
  let dropLanDownloadMidChunkStart: number | null = null;
  let dropLanDownloadDestPath: string | null = null;
  let corruptNextChunkOnServer = false;
  let forceNextChunkHttpError: { status: number; code: string; message: string } | null = null;
  let forceNextDownloadHttpError: { status: number; code: string; message: string } | null = null;

  const pairedClients = new Map<string, string>(); // clientId -> publicKeyB64
  const seenNonces = new Set<string>();
  const uploads = new Map<string, SharedStagingUpload>();
  const chunkRequestsByRoute: Record<string, number[]> = {
    lan: [],
    tailscale: [],
    bridge: [],
  };

  const downloadBlob = new Uint8Array(96 * 1024);

  function readRequestBody(req: http.IncomingMessage): Promise<NodeBuffer> {
    return new Promise((resolve, reject) => {
      const parts: NodeBuffer[] = [];
      req.on('data', (chunk: NodeBuffer) =>
        parts.push(NodeBuffer.isBuffer(chunk) ? chunk : NodeBuffer.from(chunk)),
      );
      req.on('end', () => resolve(NodeBuffer.concat(parts)));
      req.on('error', reject);
    });
  }

  function createCompanionHandler(routeTag: 'lan' | 'tailscale' | 'bridge') {
    return async (req: http.IncomingMessage, res: http.ServerResponse): Promise<void> => {
      const rawUrl = req.url ?? '/';
      const method = req.method ?? 'GET';

      if (
        (rawUrl === '/api/v1/ping' || rawUrl.startsWith('/api/v1/h/')) &&
        rawUrl.endsWith('/ping') &&
        method === 'GET'
      ) {
        let reachable = bridgeHandheldReachable;
        if (routeTag === 'bridge' && rawUrl.startsWith('/api/v1/h/')) {
          const hhSeg = decodeURIComponent(
            rawUrl.slice('/api/v1/h/'.length, rawUrl.length - '/ping'.length),
          );
          if (hhSeg in perHandheldBridgeReachable) {
            reachable = perHandheldBridgeReachable[hhSeg]!;
          }
        }
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            protocol_version: 1,
            device_id: routeTag === 'bridge' ? BRIDGE_ID : DEVICE_ID,
            device_name: routeTag === 'bridge' ? 'Home PC Bridge' : 'ROG Ally X',
            role: routeTag === 'bridge' ? 'bridge' : 'handheld',
            pair_active: true,
            server_time_ms: Date.now(),
            ...(routeTag === 'bridge'
              ? { handheld_reachable: reachable }
              : {}),
          }),
        );
        return;
      }

      const bodyBuf = await readRequestBody(req);

      if (rawUrl === '/api/v1/pair/complete' && method === 'POST') {
        const payload = JSON.parse(bodyBuf.toString('utf8')) as {
          pairing_token: string;
          client_name: string;
          platform: 'ios' | 'android';
          ed25519_pubkey_b64: string;
        };
        if (payload.pairing_token !== PAIRING_TOKEN) {
          res.writeHead(401, { 'Content-Type': 'application/json' });
          res.end(
            JSON.stringify({
              error: {
                code: 'PAIRING_INVALID',
                message: 'Invalid single-use pairing token',
                recoverable: false,
              },
            }),
          );
          return;
        }
        const clientId = 'paired-phone-client-1';
        pairedClients.set(clientId, payload.ed25519_pubkey_b64);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            client_id: clientId,
            device_id: DEVICE_ID,
            device_name: 'ROG Ally X',
            role: 'handheld',
            endpoints: [
              ...(lanServer ? [{ kind: 'direct_lan', url: lanServer.url }] : []),
              ...(tailscaleServer
                ? [{ kind: 'direct_tailscale', url: tailscaleServer.url }]
                : []),
            ],
          }),
        );
        return;
      }

      // Enforce Layer 3 Ed25519 signature + nonce replay check on all authenticated routes
      const clientId = String(req.headers['x-ally-client-id'] ?? '');
      const timestamp = String(req.headers['x-ally-timestamp'] ?? '');
      const nonce = String(req.headers['x-ally-nonce'] ?? '');
      const signature = String(req.headers['x-ally-signature'] ?? '');
      const pubKey = pairedClients.get(clientId);

      if (!pubKey || !signature || !nonce || !timestamp) {
        res.writeHead(401, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            error: {
              code: 'AUTH_MISSING',
              message: 'Missing Ed25519 authentication headers',
              recoverable: false,
            },
          }),
        );
        return;
      }

      const nonceKey = `${clientId}:${nonce}`;
      if (seenNonces.has(nonceKey)) {
        res.writeHead(401, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            error: {
              code: 'AUTH_REPLAY_DETECTED',
              message: 'Replay nonce rejected',
              recoverable: false,
            },
          }),
        );
        return;
      }

      const sigValid = verifyCanonicalRequestSignature({
        method,
        rawPathAndQuery: rawUrl,
        timestampHeader: timestamp,
        nonceHeader: nonce,
        signatureBase64Url: signature,
        publicKeyBase64: pubKey,
        body: new Uint8Array(bodyBuf),
      });
      if (!sigValid) {
        res.writeHead(401, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            error: {
              code: 'AUTH_INVALID_SIGNATURE',
              message: 'Invalid Ed25519 canonical request signature',
              recoverable: false,
            },
          }),
        );
        return;
      }
      seenNonces.add(nonceKey);

      // Normalize optional bridge prefix `/api/v1/h/<handheld_id>/...` -> `/api/v1/...`
      const normalizedRoute = rawUrl.replace(/^\/api\/v1\/h\/[^/]+\//, '/api/v1/');

      if (normalizedRoute === '/api/v1/transfers/uploads' && method === 'POST') {
        const initReq = JSON.parse(bodyBuf.toString('utf8')) as {
          total_bytes: number;
          sha256: string;
          chunk_size: number;
        };
        const uploadId = `up_${uploads.size + 1}`;
        uploads.set(uploadId, {
          totalBytes: initReq.total_bytes,
          expectedFullSha256: initReq.sha256.toLowerCase(),
          chunkSize: initReq.chunk_size,
          chunks: new Map(),
        });
        const totalChunks =
          initReq.total_bytes === 0
            ? 0
            : Math.ceil(initReq.total_bytes / initReq.chunk_size);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            upload_id: uploadId,
            chunk_size: initReq.chunk_size,
            total_chunks: totalChunks,
            received_chunks: [],
          }),
        );
        return;
      }

      const statusMatch = normalizedRoute.match(/^\/api\/v1\/transfers\/uploads\/([^/]+)$/);
      if (statusMatch && method === 'GET') {
        const up = uploads.get(decodeURIComponent(statusMatch[1]));
        if (!up) {
          res.writeHead(404);
          res.end();
          return;
        }
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            upload_id: statusMatch[1],
            total_bytes: up.totalBytes,
            chunk_size: up.chunkSize,
            total_chunks: Math.ceil(up.totalBytes / up.chunkSize),
            received_chunks: Array.from(up.chunks.keys()).sort((a, b) => a - b),
          }),
        );
        return;
      }

      const chunkMatch = normalizedRoute.match(
        /^\/api\/v1\/transfers\/uploads\/([^/]+)\/chunks\/(\d+)$/,
      );
      if (chunkMatch && method === 'PUT') {
        const uploadId = decodeURIComponent(chunkMatch[1]);
        const idx = Number(chunkMatch[2]);
        const up = uploads.get(uploadId);
        if (!up) {
          res.writeHead(404);
          res.end();
          return;
        }

        // Simulate abrupt Wi-Fi drop mid-chunk when walking out of home Wi-Fi range
        if (routeTag === 'lan' && dropLanAfterChunkIndex !== null && idx >= dropLanAfterChunkIndex) {
          req.socket.destroy();
          if (lanServer) {
            const closing = lanServer;
            lanServer = null;
            void closing.close();
          }
          return;
        }

        chunkRequestsByRoute[routeTag].push(idx);

        if (forceNextChunkHttpError) {
          const forced = forceNextChunkHttpError;
          res.writeHead(forced.status, { 'Content-Type': 'application/json' });
          res.end(
            JSON.stringify({
              error: {
                code: forced.code,
                message: forced.message,
                recoverable: false,
              },
            }),
          );
          return;
        }

        if (corruptNextChunkOnServer) {
          corruptNextChunkOnServer = false;
          res.writeHead(422, { 'Content-Type': 'application/json' });
          res.end(
            JSON.stringify({
              error: {
                code: 'TRANSFER_CHECKSUM_MISMATCH',
                message: 'Chunk SHA-256 digest mismatch detected on server',
                recoverable: true,
              },
            }),
          );
          return;
        }

        const expectedHeaderSha = String(req.headers['x-chunk-sha256'] ?? '').toLowerCase();
        const actualSha = sha256Hex(new Uint8Array(bodyBuf)).toLowerCase();
        if (expectedHeaderSha !== actualSha) {
          res.writeHead(422, { 'Content-Type': 'application/json' });
          res.end(
            JSON.stringify({
              error: {
                code: 'TRANSFER_CHECKSUM_MISMATCH',
                message: 'Wire chunk SHA-256 did not match X-Chunk-Sha256 header',
                recoverable: true,
              },
            }),
          );
          return;
        }

        up.chunks.set(idx, bodyBuf);
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ index: idx, received: true }));
        return;
      }

      const completeMatch = normalizedRoute.match(
        /^\/api\/v1\/transfers\/uploads\/([^/]+)\/complete$/,
      );
      if (completeMatch && method === 'POST') {
        const up = uploads.get(decodeURIComponent(completeMatch[1]));
        if (!up) {
          res.writeHead(404);
          res.end();
          return;
        }
        const totalChunks = Math.ceil(up.totalBytes / up.chunkSize);
        const ordered: NodeBuffer[] = [];
        for (let i = 0; i < totalChunks; i += 1) {
          const part = up.chunks.get(i);
          if (!part) {
            res.writeHead(422, { 'Content-Type': 'application/json' });
            res.end(
              JSON.stringify({
                error: {
                  code: 'TRANSFER_CHECKSUM_MISMATCH',
                  message: `Missing chunk ${i}`,
                  recoverable: true,
                },
              }),
            );
            return;
          }
          ordered.push(part);
        }
        const assembled = NodeBuffer.concat(ordered);
        const assembledSha = sha256Hex(new Uint8Array(assembled)).toLowerCase();
        if (assembledSha !== up.expectedFullSha256) {
          res.writeHead(422, { 'Content-Type': 'application/json' });
          res.end(
            JSON.stringify({
              error: {
                code: 'TRANSFER_CHECKSUM_MISMATCH',
                message: 'Assembled full-file SHA-256 mismatch',
                recoverable: false,
              },
            }),
          );
          return;
        }
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            ok: true,
            path: 'D:\\AllyCompanion\\Inbox\\ModPack.zip',
            sha256: assembledSha,
            bytes: assembled.byteLength,
          }),
        );
        return;
      }

      if (normalizedRoute.startsWith('/api/v1/transfers/downloads') && method === 'GET') {
        if (forceNextDownloadHttpError) {
          const forcedDl = forceNextDownloadHttpError;
          res.writeHead(forcedDl.status, { 'Content-Type': 'application/json' });
          res.end(
            JSON.stringify({
              error: {
                code: forcedDl.code,
                message: forcedDl.message,
                recoverable: false,
              },
            }),
          );
          return;
        }
        const fullSha = sha256Hex(downloadBlob);
        const range = req.headers.range;
        if (range && range.startsWith('bytes=')) {
          const [s, e] = range.replace('bytes=', '').split('-');
          const start = Number(s);
          const end = Math.min(
            downloadBlob.byteLength - 1,
            e ? Number(e) : downloadBlob.byteLength - 1,
          );
          const slice = NodeBuffer.from(downloadBlob.subarray(start, end + 1));
          if (
            routeTag === 'lan' &&
            dropLanDownloadMidChunkStart !== null &&
            start >= dropLanDownloadMidChunkStart
          ) {
            res.on('error', () => {});
            req.on('error', () => {});
            res.writeHead(206, {
              'Content-Type': 'application/octet-stream',
              'Content-Length': String(slice.byteLength),
              'Content-Range': `bytes ${start}-${end}/${downloadBlob.byteLength}`,
              'X-File-Sha256': fullSha,
            });
            // Simulate orphaned partial bytes written on disk before mid-chunk connection drop!
            if (dropLanDownloadDestPath && fs.existsSync(dropLanDownloadDestPath)) {
              fs.appendFileSync(
                dropLanDownloadDestPath,
                slice.subarray(0, Math.floor(slice.byteLength / 2)),
              );
            }
            res.write(slice.subarray(0, Math.floor(slice.byteLength / 2)), () => {
              req.socket.destroy();
              if (lanServer) {
                const closing = lanServer;
                lanServer = null;
                void closing.close();
              }
            });
            return;
          }
          res.writeHead(206, {
            'Content-Type': 'application/octet-stream',
            'Content-Length': String(slice.byteLength),
            'Content-Range': `bytes ${start}-${end}/${downloadBlob.byteLength}`,
            'X-File-Sha256': fullSha,
          });
          res.end(slice);
          return;
        }
        res.writeHead(200, {
          'Content-Type': 'application/octet-stream',
          'X-File-Sha256': fullSha,
        });
        res.end(NodeBuffer.from(downloadBlob));
        return;
      }

      res.writeHead(404);
      res.end();
    };
  }

  beforeAll(() => {
    for (let i = 0; i < downloadBlob.length; i += 1) {
      downloadBlob[i] = (i * 17 + 3) & 0xff;
    }
    handheldCert = generateEphemeralSelfSignedCert('127.0.0.1');
    bridgeCert = generateEphemeralSelfSignedCert('127.0.0.1');
  });

  afterAll(() => {
    handheldCert.cleanup();
    bridgeCert.cleanup();
  });

  beforeEach(async () => {
    __resetSecureStoreMock();
    pairedClients.clear();
    seenNonces.clear();
    uploads.clear();
    chunkRequestsByRoute.lan = [];
    chunkRequestsByRoute.tailscale = [];
    chunkRequestsByRoute.bridge = [];
    bridgeHandheldReachable = true;
    dropLanAfterChunkIndex = null;
    dropLanDownloadMidChunkStart = null;
    dropLanDownloadDestPath = null;
    corruptNextChunkOnServer = false;

    lanServer = await startLocalPinnedTlsServer(
      handheldCert,
      createCompanionHandler('lan'),
    );
    tailscaleServer = await startLocalPinnedTlsServer(
      handheldCert,
      createCompanionHandler('tailscale'),
    );
    bridgeServer = await startLocalPinnedTlsServer(
      bridgeCert,
      createCompanionHandler('bridge'),
    );
  });

  afterEach(async () => {
    if (lanServer) {
      await lanServer.close();
      lanServer = null;
    }
    if (tailscaleServer) {
      await tailscaleServer.close();
      tailscaleServer = null;
    }
    if (bridgeServer) {
      await bridgeServer.close();
      bridgeServer = null;
    }
  });

  it('fails over cleanly in priority order: direct_lan -> direct_tailscale -> pc_bridge -> HANDHELD_ASLEEP -> NETWORK_UNAVAILABLE', async () => {
    let networkUp = true;
    const resolver = new EndpointResolver({
      isNetworkConnected: async () => networkUp,
    });

    const candidates: PairedEndpointConfig[] = [
      {
        kind: 'pc_bridge',
        url: bridgeServer!.url,
        spkiSha256: bridgeCert.spkiSha256,
        expectedDeviceId: BRIDGE_ID,
        handheld_id: DEVICE_ID,
      },
      {
        kind: 'direct_tailscale',
        url: tailscaleServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
      {
        kind: 'direct_lan',
        url: lanServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
    ];

    // 1. All 3 healthy -> selects direct_lan regardless of input array order
    const step1 = await resolver.resolve(candidates);
    expect(step1.state).toBe('ONLINE_DIRECT_LAN');
    expect(step1.activeEndpoint?.kind).toBe('direct_lan');

    // 2. Active-transfer hysteresis holds direct_lan while healthy
    resolver.beginTransfer();
    const hysteresisStep = await resolver.resolve(candidates);
    expect(hysteresisStep.activeEndpoint?.url).toBe(lanServer!.url);
    resolver.endTransfer();

    // 3. Drop direct_lan -> fails over to direct_tailscale
    await lanServer!.close();
    lanServer = null;
    const step2 = await resolver.resolve(candidates);
    expect(step2.state).toBe('ONLINE_DIRECT_TAILSCALE');
    expect(step2.activeEndpoint?.kind).toBe('direct_tailscale');

    // 4. Drop direct_tailscale -> fails over to pc_bridge
    await tailscaleServer!.close();
    tailscaleServer = null;
    const step3 = await resolver.resolve(candidates);
    expect(step3.state).toBe('ONLINE_VIA_BRIDGE');
    expect(step3.activeEndpoint?.kind).toBe('pc_bridge');

    // 5. Bridge reports handheld is hibernated -> transitions to HANDHELD_ASLEEP
    bridgeHandheldReachable = false;
    const step4 = await resolver.resolve(candidates);
    expect(step4.state).toBe('HANDHELD_ASLEEP');
    expect(step4.activeEndpoint).toBeNull();

    // 6. Phone loses network connectivity -> transitions to NETWORK_UNAVAILABLE
    networkUp = false;
    const step5 = await resolver.resolve(candidates);
    expect(step5.state).toBe('NETWORK_UNAVAILABLE');
  });

  it('rejects a reachable endpoint that returns an unexpected device_id', async () => {
    const resolver = new EndpointResolver();
    const res = await resolver.resolve([
      {
        kind: 'direct_lan',
        url: lanServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: 'different-expected-device-id',
      },
    ]);
    expect(res.state).toBe('HANDHELD_ASLEEP');
    expect(res.activeEndpoint).toBeNull();
    expect(res.pinMismatchWarning).toContain('unexpected device_id');
  });

  it('pairs via QR URI, drops Wi-Fi mid-upload, fails over to Tailscale, and resumes strictly from unreceived chunks', async () => {
    const qrUri = `allypair://v1?id=${DEVICE_ID}&role=handheld&name=ROG%20Ally%20X&spki=${handheldCert.spkiSha256}&tok=${PAIRING_TOKEN}&ep=${encodeURIComponent(`${lanServer!.url},${tailscaleServer!.url}`)}`;
    const parsedQr = parsePairingQrUri(qrUri);

    const paired = await completeQrPairingHandshake({
      qr: parsedQr,
      clientName: 'Test Phone',
      platform: 'ios',
    });
    expect(paired.credentials.clientId).toBe('paired-phone-client-1');

    const candidates: PairedEndpointConfig[] = [
      {
        kind: 'direct_lan',
        url: lanServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
      {
        kind: 'direct_tailscale',
        url: tailscaleServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
    ];

    const resolver = new EndpointResolver();
    const initialRoute = await resolver.resolve(candidates);
    expect(initialRoute.state).toBe('ONLINE_DIRECT_LAN');

    // Create a 5-chunk payload (5 * 32 KiB = 160 KiB) and force LAN drop right at chunk index 2
    const chunkSize = 32 * 1024;
    const payload = new Uint8Array(chunkSize * 5);
    for (let i = 0; i < payload.length; i += 1) {
      payload[i] = (i * 13 + 5) & 0xff;
    }
    dropLanAfterChunkIndex = 2; // Chunks 0 and 1 succeed on LAN; chunk 2 tears down LAN socket

    const progressEvents: TransferProgressSnapshot[] = [];
    const completed = await uploadFileResumable({
      root: 'inbox',
      relPath: 'ModPack.zip',
      payloadBytes: payload,
      chunkSizeBytes: chunkSize,
      candidates,
      resolver,
      credentials: paired.credentials,
      onProgress: (snap) => progressEvents.push(snap),
    });

    expect(completed.ok).toBe(true);
    expect(completed.bytes).toBe(payload.byteLength);
    expect(completed.sha256).toBe(sha256Hex(payload));

    // Verify LAN received chunks [0, 1] and Tailscale resumed ONLY [2, 3, 4] without re-uploading [0, 1]
    expect(chunkRequestsByRoute.lan).toEqual([0, 1]);
    expect(chunkRequestsByRoute.tailscale).toEqual([2, 3, 4]);
    expect(progressEvents.some((e) => e.status === 'switching_network')).toBe(true);
    expect(progressEvents[progressEvents.length - 1]?.sha256Verified).toBe(true);

    // Also verify corrupted chunk returns 422 TRANSFER_CHECKSUM_MISMATCH immediately
    corruptNextChunkOnServer = true;
    await expect(
      uploadFileResumable({
        root: 'inbox',
        relPath: 'Corrupted.zip',
        payloadBytes: payload.subarray(0, chunkSize),
        chunkSizeBytes: chunkSize,
        candidates,
        resolver,
        credentials: paired.credentials,
      }),
    ).rejects.toThrow(/TRANSFER_CHECKSUM_MISMATCH/);

    // Verify byte-range download over Tailscale/Bridge with SHA-256 verification
    const dlResult = await downloadFileResumable({
      root: 'save_backups',
      relPath: 'snap_1.zip',
      chunkSizeBytes: 32 * 1024,
      candidates,
      resolver,
      credentials: paired.credentials,
    });
    expect(dlResult.bytes.byteLength).toBe(downloadBlob.byteLength);
    expect(dlResult.sha256Hex).toBe(sha256Hex(downloadBlob));
  });

  it('streams multi-chunk fileUri uploads when globalThis.Buffer is undefined (Hermes simulation) with bounded slice reads', async () => {
    const qrUri = `allypair://v1?id=${DEVICE_ID}&role=handheld&name=ROG%20Ally%20X&spki=${handheldCert.spkiSha256}&tok=${PAIRING_TOKEN}&ep=${encodeURIComponent(lanServer!.url)}`;
    const paired = await completeQrPairingHandshake({
      qr: parsePairingQrUri(qrUri),
      clientName: 'Hermes Phone',
      platform: 'android',
    });

    const candidates: PairedEndpointConfig[] = [
      {
        kind: 'direct_lan',
        url: lanServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
    ];
    const resolver = new EndpointResolver();
    await resolver.resolve(candidates);

    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ally-hermes-upload-'));
    const srcFile = path.join(tmpDir, 'HermesStreamedArchive.zip');
    const chunkSize = 32 * 1024;
    const totalLen = chunkSize * 4 + 7777; // 5 chunks (~135 KiB)
    const rawBytes = new Uint8Array(totalLen);
    for (let i = 0; i < totalLen; i += 1) {
      rawBytes[i] = (i * 31 + 11) & 0xff;
    }
    fs.writeFileSync(srcFile, rawBytes);
    const expectedSha = sha256Hex(rawBytes);

    const savedBuffer = (globalThis as Record<string, unknown>).Buffer;
    __resetFileSystemReadTelemetry();
    try {
      (globalThis as Record<string, unknown>).Buffer = undefined;

      const completed = await uploadFileResumable({
        root: 'inbox',
        relPath: 'HermesStreamedArchive.zip',
        fileUri: `file://${srcFile}`,
        chunkSizeBytes: chunkSize,
        candidates,
        resolver,
        credentials: paired.credentials,
      });

      expect(completed.ok).toBe(true);
      expect(completed.bytes).toBe(totalLen);
      expect(completed.sha256).toBe(expectedSha);
      // Verify JS FileSystem readAsStringAsync never read more than 1 chunk (<= 64 KiB floor / chunkSize) at once
      expect(__getMaxSliceReadBytesObserved()).toBeLessThanOrEqual(Math.max(64 * 1024, chunkSize));
      expect(__getMaxSliceReadBytesObserved()).toBeLessThan(totalLen);
    } finally {
      (globalThis as Record<string, unknown>).Buffer = savedBuffer;
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it('recovers from mid-chunk download drop into destinationUri without orphaned partial bytes and verifies on-disk SHA-256', async () => {
    const qrUri = `allypair://v1?id=${DEVICE_ID}&role=handheld&name=ROG%20Ally%20X&spki=${handheldCert.spkiSha256}&tok=${PAIRING_TOKEN}&ep=${encodeURIComponent(`${lanServer!.url},${tailscaleServer!.url}`)}`;
    const paired = await completeQrPairingHandshake({
      qr: parsePairingQrUri(qrUri),
      clientName: 'Download Failover Phone',
      platform: 'ios',
    });

    const candidates: PairedEndpointConfig[] = [
      {
        kind: 'direct_lan',
        url: lanServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
      {
        kind: 'direct_tailscale',
        url: tailscaleServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
    ];
    const resolver = new EndpointResolver();
    await resolver.resolve(candidates);

    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ally-dl-failover-'));
    const destPath = path.join(tmpDir, 'ResumedDownload.bin');
    try {
      // Drop LAN mid-way through chunk 1 (offset 32768..65535 of 98304-byte blob), leaving orphaned partial bytes
      dropLanDownloadMidChunkStart = 32 * 1024;
      dropLanDownloadDestPath = destPath;

      const dlOut = await downloadFileResumable({
        root: 'save_backups',
        relPath: 'ResumedDownload.bin',
        chunkSizeBytes: 32 * 1024,
        destinationUri: `file://${destPath}`,
        candidates,
        resolver,
        credentials: paired.credentials,
      });

      expect(dlOut.totalBytes).toBe(downloadBlob.byteLength);
      expect(dlOut.bytes.byteLength).toBe(0); // Streamed directly to disk without fullBuffer in JS heap
      expect(dlOut.sha256Hex).toBe(sha256Hex(downloadBlob));

      const diskBytes = new Uint8Array(fs.readFileSync(destPath));
      expect(diskBytes.byteLength).toBe(downloadBlob.byteLength);
      expect(sha256Hex(diskBytes)).toBe(sha256Hex(downloadBlob));

      // Also assert that if destinationUri on disk is corrupted before final verification, SHA-256 check fails!
      await expect(
        downloadFileResumable({
          root: 'save_backups',
          relPath: 'ResumedDownload.bin',
          chunkSizeBytes: 32 * 1024,
          expectedSha256Hex: '0'.repeat(64),
          destinationUri: `file://${path.join(tmpDir, 'TamperedCheck.bin')}`,
          candidates,
          resolver,
          credentials: paired.credentials,
        }),
      ).rejects.toThrow(/SHA-256 mismatch/);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it('demotes failedUrl on forceFailoverFromCurrent even when direct_lan still answers /api/v1/ping 200 OK', async () => {
    const candidates: PairedEndpointConfig[] = [
      {
        kind: 'direct_lan',
        url: lanServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
      {
        kind: 'direct_tailscale',
        url: tailscaleServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
      {
        kind: 'pc_bridge',
        url: bridgeServer!.url,
        spkiSha256: bridgeCert.spkiSha256,
        expectedDeviceId: BRIDGE_ID,
        handheld_id: DEVICE_ID,
      },
    ];

    const resolver = new EndpointResolver();
    const initial = await resolver.resolve(candidates);
    expect(initial.activeEndpoint?.kind).toBe('direct_lan');

    // Keep lanServer running (so /api/v1/ping still returns 200 OK), and force failover from current
    const failedOver = await resolver.resolve(candidates, {
      forceFailoverFromCurrent: true,
    });
    expect(failedOver.activeEndpoint?.kind).toBe('direct_tailscale');
    expect(failedOver.activeEndpoint?.url).toBe(tailscaleServer!.url);
  });

  it('fails fast with 0 network failover retries on deterministic HTTP 4xx upload/download errors', async () => {
    const qrUri = `allypair://v1?id=${DEVICE_ID}&role=handheld&name=ROG%20Ally%20X&spki=${handheldCert.spkiSha256}&tok=${PAIRING_TOKEN}&ep=${encodeURIComponent(`${lanServer!.url},${tailscaleServer!.url}`)}`;
    const paired = await completeQrPairingHandshake({
      qr: parsePairingQrUri(qrUri),
      clientName: 'FailFast 4xx Phone',
      platform: 'android',
    });
    const candidates: PairedEndpointConfig[] = [
      {
        kind: 'direct_lan',
        url: lanServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
      {
        kind: 'direct_tailscale',
        url: tailscaleServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
    ];

    for (const errSpec of [
      { status: 401, code: 'AUTH_REVOKED', message: 'Device access has been revoked' },
      { status: 404, code: 'TRANSFER_NOT_FOUND', message: 'Upload session expired' },
      { status: 400, code: 'SAFETY_VIOLATION', message: 'Protected folder rejected' },
    ]) {
      const resolver = new EndpointResolver();
      await resolver.resolve(candidates);
      const resolveSpy = jest.spyOn(resolver, 'resolve');
      const observedStatuses: string[] = [];
      forceNextChunkHttpError = errSpec;
      try {
        await expect(
          uploadFileResumable({
            root: 'inbox',
            relPath: 'BlockedMod.zip',
            payloadBytes: new Uint8Array(4096),
            chunkSizeBytes: 2048,
            candidates,
            resolver,
            credentials: paired.credentials,
            onProgress: (snap: TransferProgressSnapshot) => {
              observedStatuses.push(snap.status);
            },
          }),
        ).rejects.toThrow(NonRetryableTransferHttpError);
        expect(resolveSpy).not.toHaveBeenCalled();
        expect(observedStatuses).not.toContain('switching_network');
      } finally {
        forceNextChunkHttpError = null;
        resolveSpy.mockRestore();
      }

      const dlResolver = new EndpointResolver();
      await dlResolver.resolve(candidates);
      const dlResolveSpy = jest.spyOn(dlResolver, 'resolve');
      forceNextDownloadHttpError = errSpec;
      try {
        await expect(
          downloadFileResumable({
            root: 'save_backups',
            relPath: 'RevokedSave.zip',
            chunkSizeBytes: 32 * 1024,
            candidates,
            resolver: dlResolver,
            credentials: paired.credentials,
          }),
        ).rejects.toThrow(new RegExp(errSpec.code));
        expect(dlResolveSpy).not.toHaveBeenCalled();
      } finally {
        forceNextDownloadHttpError = null;
        dlResolveSpy.mockRestore();
      }
    }
  });

  it('streams chunked file:// uploads and downloads whose filenames contain spaces and # without fragment truncation', async () => {
    const qrUri = `allypair://v1?id=${DEVICE_ID}&role=handheld&name=ROG%20Ally%20X&spki=${handheldCert.spkiSha256}&tok=${PAIRING_TOKEN}&ep=${encodeURIComponent(lanServer!.url)}`;
    const paired = await completeQrPairingHandshake({
      qr: parsePairingQrUri(qrUri),
      clientName: 'URI Encoding Phone',
      platform: 'ios',
    });
    const candidates: PairedEndpointConfig[] = [
      {
        kind: 'direct_lan',
        url: lanServer!.url,
        spkiSha256: handheldCert.spkiSha256,
        expectedDeviceId: DEVICE_ID,
      },
    ];
    const resolver = new EndpointResolver();
    await resolver.resolve(candidates);

    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ally-uri-hash-'));
    try {
      const srcDiskPath = path.join(tmpDir, 'My Mod #2 (Final).zip');
      const srcPayload = new Uint8Array(40 * 1024);
      for (let i = 0; i < srcPayload.length; i += 1) {
        srcPayload[i] = (i * 17 + 3) & 0xff;
      }
      fs.writeFileSync(srcDiskPath, srcPayload);

      const baseDirUri = `file://${tmpDir}/`;
      const encodedUploadUri = buildSafeFileUri(baseDirUri, 'My Mod #2 (Final).zip');
      expect(encodedUploadUri).toContain('My%20Mod%20%232');

      const upDone = await uploadFileResumable({
        root: 'inbox',
        relPath: 'My Mod #2 (Final).zip',
        fileUri: encodedUploadUri,
        chunkSizeBytes: 16 * 1024,
        candidates,
        resolver,
        credentials: paired.credentials,
      });
      expect(upDone.sha256.toLowerCase()).toBe(sha256Hex(srcPayload).toLowerCase());

      const encodedDestUri = buildSafeFileUri(baseDirUri, 'Screenshot #1.png');
      expect(encodedDestUri).toContain('Screenshot%20%231.png');

      const dlOut = await downloadFileResumable({
        root: 'screenshots',
        relPath: 'Screenshot #1.png',
        chunkSizeBytes: 32 * 1024,
        destinationUri: encodedDestUri,
        candidates,
        resolver,
        credentials: paired.credentials,
      });
      expect(dlOut.sha256Hex).toBe(sha256Hex(downloadBlob));

      const expectedDestDiskPath = path.join(tmpDir, 'Screenshot #1.png');
      expect(fs.existsSync(expectedDestDiskPath)).toBe(true);
      expect(fs.existsSync(path.join(tmpDir, 'Screenshot '))).toBe(false);
      expect(fs.statSync(expectedDestDiskPath).size).toBe(downloadBlob.byteLength);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  test('EndpointResolver probes /api/v1/h/<handheld_id>/ping for multi-handheld pc_bridge candidates', async () => {
    bridgeHandheldReachable = false;
    perHandheldBridgeReachable = {
      'ally-asleep': false,
      'ally-awake': true,
    };
    try {
      const awakeRes = await new EndpointResolver().resolve([
        {
          kind: 'pc_bridge',
          url: bridgeServer!.url,
          spkiSha256: bridgeCert.spkiSha256,
          expectedDeviceId: BRIDGE_ID,
          handheld_id: 'ally-awake',
        },
      ]);
      expect(awakeRes.state).toBe('ONLINE_VIA_BRIDGE');
      expect(awakeRes.activeEndpoint?.handheld_id).toBe('ally-awake');

      const asleepRes = await new EndpointResolver().resolve([
        {
          kind: 'pc_bridge',
          url: bridgeServer!.url,
          spkiSha256: bridgeCert.spkiSha256,
          expectedDeviceId: BRIDGE_ID,
          handheld_id: 'ally-asleep',
        },
      ]);
      expect(asleepRes.state).toBe('HANDHELD_ASLEEP');
    } finally {
      bridgeHandheldReachable = true;
      perHandheldBridgeReachable = {};
    }
  });
});
