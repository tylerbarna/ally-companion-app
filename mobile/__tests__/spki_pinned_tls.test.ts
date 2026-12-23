import { AllyTls, TlsPinMismatchError } from 'ally-tls';
import { sha256Hex } from '../src/security/ed25519Auth';
import {
  generateEphemeralSelfSignedCert,
  startLocalPinnedTlsServer,
  type EphemeralTlsCert,
  type RunningTestHttpsServer,
} from './helpers/tlsTestServer';

describe('SPKI-pinned TLS against a real Node self-signed HTTPS server', () => {
  let trustedCert: EphemeralTlsCert;
  let rogueCert: EphemeralTlsCert;
  let server: RunningTestHttpsServer;
  let requestsReachedHttpLayer = 0;
  const binaryFixture = new Uint8Array(64 * 1024);

  beforeAll(async () => {
    for (let i = 0; i < binaryFixture.length; i += 1) {
      binaryFixture[i] = (i * 31 + 7) & 0xff;
    }
    trustedCert = generateEphemeralSelfSignedCert('127.0.0.1');
    rogueCert = generateEphemeralSelfSignedCert('127.0.0.1');

    server = await startLocalPinnedTlsServer(trustedCert, (req, res) => {
      requestsReachedHttpLayer += 1;
      if (req.url === '/api/v1/ping' && req.method === 'GET') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(
          JSON.stringify({
            protocol_version: 1,
            device_id: 'handheld-spki-test',
            device_name: 'ROG Ally X',
            role: 'handheld',
            pair_active: false,
            server_time_ms: Date.now(),
          }),
        );
        return;
      }

      if (req.url === '/upload-chunk' && req.method === 'PUT') {
        const chunks: Buffer[] = [];
        req.on('data', (c: Buffer) => chunks.push(c));
        req.on('end', () => {
          const buf = Buffer.concat(chunks);
          const actualSha = sha256Hex(new Uint8Array(buf));
          const headerSha = String(req.headers['x-chunk-sha256'] ?? '');
          if (actualSha !== headerSha) {
            res.writeHead(422, { 'Content-Type': 'application/json' });
            res.end(JSON.stringify({ error: 'checksum_mismatch' }));
            return;
          }
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ index: 0, received: true, bytes: buf.length }));
        });
        return;
      }

      if (req.url === '/download-range' && req.method === 'GET') {
        const rangeHeader = req.headers.range;
        const fullSha = sha256Hex(binaryFixture);
        if (rangeHeader && rangeHeader.startsWith('bytes=')) {
          const [startStr, endStr] = rangeHeader.replace('bytes=', '').split('-');
          const start = Number(startStr);
          const end = Math.min(
            binaryFixture.byteLength - 1,
            endStr ? Number(endStr) : binaryFixture.byteLength - 1,
          );
          const slice = Buffer.from(binaryFixture.subarray(start, end + 1));
          res.writeHead(206, {
            'Content-Type': 'application/octet-stream',
            'Content-Length': String(slice.byteLength),
            'Content-Range': `bytes ${start}-${end}/${binaryFixture.byteLength}`,
            'X-File-Sha256': fullSha,
          });
          res.end(slice);
          return;
        }
        res.writeHead(200, {
          'Content-Type': 'application/octet-stream',
          'X-File-Sha256': fullSha,
        });
        res.end(Buffer.from(binaryFixture));
        return;
      }

      res.writeHead(404);
      res.end();
    });
  });

  afterAll(async () => {
    await server.close();
    trustedCert.cleanup();
    rogueCert.cleanup();
  });

  beforeEach(() => {
    requestsReachedHttpLayer = 0;
  });

  it('accepts a self-signed certificate whose SPKI SHA-256 matches the pinned fingerprint', async () => {
    const resp = await AllyTls.pinnedRequest({
      url: `${server.url}/api/v1/ping`,
      method: 'GET',
      pinnedSpkiSha256: trustedCert.spkiSha256,
    });

    expect(resp.status).toBe(200);
    expect(resp.peerSpkiSha256).toBe(trustedCert.spkiSha256);
    expect(requestsReachedHttpLayer).toBe(1);
    const parsed = JSON.parse(resp.bodyText) as { device_id: string };
    expect(parsed.device_id).toBe('handheld-spki-test');
  });

  it('rejects a mismatched SPKI certificate before sending any HTTP request headers or payload', async () => {
    await expect(
      AllyTls.pinnedRequest({
        url: `${server.url}/api/v1/ping`,
        method: 'GET',
        pinnedSpkiSha256: rogueCert.spkiSha256,
        headers: {
          'X-Ally-Signature': 'sensitive_signature_must_not_leak',
        },
      }),
    ).rejects.toThrow(TlsPinMismatchError);

    // Server HTTP handler must NEVER be invoked when SPKI verification fails
    expect(requestsReachedHttpLayer).toBe(0);
  });

  it('streams binary chunk uploads and byte-range downloads over SPKI-pinned TLS', async () => {
    const chunk = binaryFixture.subarray(0, 16 * 1024);
    const chunkSha = sha256Hex(chunk);

    const upResp = await AllyTls.uploadChunkPinned({
      url: `${server.url}/upload-chunk`,
      pinnedSpkiSha256: trustedCert.spkiSha256,
      headers: {},
      chunkBytes: chunk,
      expectedChunkSha256Hex: chunkSha,
    });
    expect(upResp.status).toBe(200);

    const dlResp = await AllyTls.downloadRangePinned({
      url: `${server.url}/download-range`,
      pinnedSpkiSha256: trustedCert.spkiSha256,
      headers: {},
      startByte: 1024,
      endByte: 5119,
    });
    expect(dlResp.status).toBe(206);
    expect(dlResp.bytes.byteLength).toBe(4096);
    expect(dlResp.sha256Hex).toBe(sha256Hex(binaryFixture.subarray(1024, 5120)));
  });
});
