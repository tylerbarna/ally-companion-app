import { AllyTls, TlsPinMismatchError } from 'ally-tls';

interface MockNativeBridgeCalls {
  pinnedRequest: Array<Record<string, unknown>>;
  uploadChunkPinned: Array<Record<string, unknown>>;
  downloadRangePinned: Array<Record<string, unknown>>;
  foregroundEvents: string[];
}

describe('AllyTls React Native native-module bridge wrapper (mocked NativeAllyTlsBridge)', () => {
  const g = globalThis as Record<string, unknown>;
  let calls: MockNativeBridgeCalls;
  let shouldThrowPinMismatch = false;
  let simulatedDownloadBytes = new Uint8Array([0xde, 0xad, 0xbe, 0xef, 0x42]);
  let simulatedResponseJson = '{"ok":true,"device_name":"ROG Ally X"}';

  function encodeAsciiBase64(bytes: Uint8Array): string {
    const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
    let out = '';
    let i = 0;
    while (i + 2 < bytes.length) {
      const n = (bytes[i] << 16) | (bytes[i + 1] << 8) | bytes[i + 2];
      out +=
        chars[(n >>> 18) & 63] +
        chars[(n >>> 12) & 63] +
        chars[(n >>> 6) & 63] +
        chars[n & 63];
      i += 3;
    }
    const rem = bytes.length - i;
    if (rem === 1) {
      const n = bytes[i] << 16;
      out += chars[(n >>> 18) & 63] + chars[(n >>> 12) & 63] + '==';
    } else if (rem === 2) {
      const n = (bytes[i] << 16) | (bytes[i + 1] << 8);
      out +=
        chars[(n >>> 18) & 63] +
        chars[(n >>> 12) & 63] +
        chars[(n >>> 6) & 63] +
        '=';
    }
    return out;
  }

  beforeEach(() => {
    calls = {
      pinnedRequest: [],
      uploadChunkPinned: [],
      downloadRangePinned: [],
      foregroundEvents: [],
    };
    shouldThrowPinMismatch = false;
    simulatedDownloadBytes = new Uint8Array([0xde, 0xad, 0xbe, 0xef, 0x42]);
    simulatedResponseJson = '{"ok":true,"device_name":"ROG Ally X"}';

    g.expo = { modules: {} };
    jest.doMock('expo-modules-core', () => ({
      requireOptionalNativeModule: (name: string) => {
        if (name !== 'AllyTls') {
          return null;
        }
        return {
          pinnedRequest: async (opts: Record<string, unknown>) => {
            calls.pinnedRequest.push(opts);
            if (shouldThrowPinMismatch) {
              throw new Error('TLS_PIN_MISMATCH: SPKI digest did not match pinned certificate');
            }
            const respBytes = new TextEncoder().encode(simulatedResponseJson);
            return {
              status: 200,
              headers: { 'content-type': 'application/json' },
              bodyBase64: encodeAsciiBase64(respBytes),
              peerSpkiSha256: String(opts.pinnedSpkiSha256 ?? ''),
            };
          },
          uploadChunkPinned: async (opts: Record<string, unknown>) => {
            calls.uploadChunkPinned.push(opts);
            if (shouldThrowPinMismatch) {
              throw new Error('TLS_PIN_MISMATCH: untrusted peer SPKI on upload');
            }
            return {
              status: 200,
              headers: { 'content-type': 'application/json' },
              bodyText: '{"ok":true,"index":0,"received":true}',
              peerSpkiSha256: String(opts.pinnedSpkiSha256 ?? ''),
            };
          },
          downloadRangePinned: async (opts: Record<string, unknown>) => {
            calls.downloadRangePinned.push(opts);
            if (shouldThrowPinMismatch) {
              throw new Error('TLS_PIN_MISMATCH: untrusted peer SPKI on download');
            }
            const hasDest = Boolean(opts.destinationUri);
            return {
              status: 206,
              headers: {
                'content-range': `bytes 0-${simulatedDownloadBytes.length - 1}/${simulatedDownloadBytes.length}`,
              },
              bodyBase64: hasDest ? '' : encodeAsciiBase64(simulatedDownloadBytes),
              bytesWritten: simulatedDownloadBytes.length,
              sha256Hex: 'a'.repeat(64),
              peerSpkiSha256: String(opts.pinnedSpkiSha256 ?? ''),
            };
          },
          startForegroundTransferService: async (title: string, msg: string) => {
            calls.foregroundEvents.push(`start:${title}:${msg}`);
            return { active: true, platform: 'ios' as const };
          },
          stopForegroundTransferService: async () => {
            calls.foregroundEvents.push('stop');
            return { active: false, platform: 'ios' as const };
          },
        };
      },
    }), { virtual: true });
  });

  afterEach(() => {
    delete g.expo;
    jest.dontMock('expo-modules-core');
    jest.resetModules();
  });

  it('encodes/decodes arbitrary Base64 payloads via pure-JS typed-array helpers across 0, 1, and 2 padding remainders', async () => {
    for (const payloadLen of [0, 1, 2, 3, 4, 5, 31, 32, 33]) {
      const sample = new Uint8Array(payloadLen);
      for (let i = 0; i < payloadLen; i += 1) {
        sample[i] = (i * 53 + 19) & 0xff;
      }
      const resp = await AllyTls.pinnedRequest({
        url: 'https://192.168.1.50:8766/api/v1/echo',
        method: 'POST',
        pinnedSpkiSha256: 'abc+def/123===',
        bodyBytes: sample,
      });
      expect(resp.status).toBe(200);
      expect(resp.peerSpkiSha256).toBe('abc-def_123');
      expect(resp.bodyText).toBe(simulatedResponseJson);
    }
    expect(calls.pinnedRequest.length).toBe(9);
    // First call had 0-byte bodyBytes -> empty string Base64, non-empty calls had valid Base64
    expect(calls.pinnedRequest[1].bodyBase64).toBe(encodeAsciiBase64(new Uint8Array([19])));
  });

  it('forwards X-Chunk-Sha256 headers on uploadChunkPinned and handles destinationUri streaming bytesWritten on downloadRangePinned', async () => {
    const upRes = await AllyTls.uploadChunkPinned({
      url: 'https://192.168.1.50:8766/api/v1/transfers/uploads/up_1/chunks/0',
      pinnedSpkiSha256: 'pin_base64url_value',
      headers: { 'X-Ally-Client-Id': 'mob_1' },
      fileUri: 'file:///var/mobile/Containers/Data/Mod%20%231.zip',
      offsetBytes: 4096,
      lengthBytes: 2048,
      expectedChunkSha256Hex: 'f00dbabe'.repeat(8),
    });
    expect(upRes.status).toBe(200);
    expect(calls.uploadChunkPinned).toHaveLength(1);
    const forwardedHeaders = calls.uploadChunkPinned[0].headers as Record<string, string>;
    expect(forwardedHeaders['X-Chunk-Sha256']).toBe('f00dbabe'.repeat(8));
    expect(forwardedHeaders['Content-Type']).toBe('application/octet-stream');
    expect(calls.uploadChunkPinned[0].fileUri).toBe(
      'file:///var/mobile/Containers/Data/Mod%20%231.zip',
    );
    expect(calls.uploadChunkPinned[0].offsetBytes).toBe(4096);
    expect(calls.uploadChunkPinned[0].lengthBytes).toBe(2048);

    // Streaming destinationUri path: bodyBase64 is empty while bytesWritten carries exact byte count
    const dlStreamRes = await AllyTls.downloadRangePinned({
      url: 'https://192.168.1.50:8766/api/v1/transfers/downloads?root=save_backups&path=s.zip',
      pinnedSpkiSha256: 'pin_base64url_value',
      headers: {},
      startByte: 0,
      endByte: 4,
      destinationUri: 'file:///var/mobile/Caches/Save%20%231.zip',
    });
    expect(dlStreamRes.status).toBe(206);
    expect(dlStreamRes.bytes.byteLength).toBe(0);
    expect(dlStreamRes.byteLength).toBe(simulatedDownloadBytes.length);

    // In-memory range download path: bodyBase64 is decoded into bytes
    const dlMemRes = await AllyTls.downloadRangePinned({
      url: 'https://192.168.1.50:8766/api/v1/transfers/downloads?root=save_backups&path=s.zip',
      pinnedSpkiSha256: 'pin_base64url_value',
      headers: {},
    });
    expect(Array.from(dlMemRes.bytes)).toEqual(Array.from(simulatedDownloadBytes));
    expect(dlMemRes.byteLength).toBe(simulatedDownloadBytes.length);

    const fgStart = await AllyTls.startForegroundTransferService('Uploading', 'Mod.zip');
    expect(fgStart.active).toBe(true);
    const fgStop = await AllyTls.stopForegroundTransferService();
    expect(fgStop.active).toBe(false);
    expect(calls.foregroundEvents).toEqual(['start:Uploading:Mod.zip', 'stop']);
  });

  it('translates native TLS_PIN_MISMATCH rejections into TlsPinMismatchError across request, upload, and download', async () => {
    shouldThrowPinMismatch = true;

    await expect(
      AllyTls.pinnedRequest({
        url: 'https://192.168.1.50:8766/api/v1/ping',
        method: 'GET',
        pinnedSpkiSha256: 'expected_spki_pin',
      }),
    ).rejects.toThrow(TlsPinMismatchError);

    await expect(
      AllyTls.uploadChunkPinned({
        url: 'https://192.168.1.50:8766/api/v1/transfers/uploads/up_1/chunks/0',
        pinnedSpkiSha256: 'expected_spki_pin',
        headers: {},
        chunkBytes: new Uint8Array([1, 2, 3]),
        expectedChunkSha256Hex: 'b'.repeat(64),
      }),
    ).rejects.toThrow(TlsPinMismatchError);

    await expect(
      AllyTls.downloadRangePinned({
        url: 'https://192.168.1.50:8766/api/v1/transfers/downloads',
        pinnedSpkiSha256: 'expected_spki_pin',
        headers: {},
      }),
    ).rejects.toThrow(TlsPinMismatchError);
  });
});
