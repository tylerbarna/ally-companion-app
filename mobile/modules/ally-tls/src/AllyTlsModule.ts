export interface PinnedHttpRequestOptions {
  url: string;
  method: 'GET' | 'POST' | 'PUT' | 'DELETE';
  pinnedSpkiSha256: string;
  headers?: Record<string, string>;
  bodyText?: string;
  bodyBytes?: Uint8Array;
  timeoutMs?: number;
}

export interface PinnedHttpResponse {
  status: number;
  headers: Record<string, string>;
  bodyText: string;
  bodyBytes: Uint8Array;
  peerSpkiSha256: string;
}

export interface PinnedChunkUploadOptions {
  url: string;
  pinnedSpkiSha256: string;
  headers: Record<string, string>;
  chunkBytes?: Uint8Array;
  fileUri?: string;
  offsetBytes?: number;
  lengthBytes?: number;
  expectedChunkSha256Hex: string;
  timeoutMs?: number;
  useBackgroundSession?: boolean;
}

export interface PinnedRangeDownloadOptions {
  url: string;
  pinnedSpkiSha256: string;
  headers: Record<string, string>;
  startByte?: number;
  endByte?: number;
  destinationUri?: string;
  timeoutMs?: number;
}

export interface PinnedRangeDownloadResult {
  status: number;
  headers: Record<string, string>;
  bytes: Uint8Array;
  byteLength: number;
  sha256Hex: string;
  peerSpkiSha256: string;
}

export interface ForegroundServiceStatus {
  active: boolean;
  platform: 'ios' | 'android' | 'node';
}

export class TlsPinMismatchError extends Error {
  public readonly code = 'TLS_PIN_MISMATCH' as const;
  public readonly expectedSpkiSha256: string;
  public readonly actualSpkiSha256: string;

  constructor(message: string, expectedSpkiSha256: string, actualSpkiSha256: string) {
    super(message);
    this.name = 'TlsPinMismatchError';
    this.expectedSpkiSha256 = expectedSpkiSha256;
    this.actualSpkiSha256 = actualSpkiSha256;
  }
}

export function normalizeSpkiBase64Url(pin: string): string {
  return pin.trim().replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

interface NativeAllyTlsBridge {
  pinnedRequest(options: {
    url: string;
    method: string;
    pinnedSpkiSha256: string;
    headers: Record<string, string>;
    bodyBase64?: string;
    timeoutMs: number;
  }): Promise<{
    status: number;
    headers: Record<string, string>;
    bodyBase64: string;
    peerSpkiSha256: string;
  }>;
  uploadChunkPinned(options: {
    url: string;
    pinnedSpkiSha256: string;
    headers: Record<string, string>;
    chunkBase64?: string;
    fileUri?: string;
    offsetBytes?: number;
    lengthBytes?: number;
    expectedChunkSha256Hex: string;
    timeoutMs: number;
    useBackgroundSession: boolean;
  }): Promise<{
    status: number;
    headers: Record<string, string>;
    bodyText: string;
    peerSpkiSha256: string;
  }>;
  downloadRangePinned(options: {
    url: string;
    pinnedSpkiSha256: string;
    headers: Record<string, string>;
    startByte?: number;
    endByte?: number;
    destinationUri?: string;
    timeoutMs: number;
  }): Promise<{
    status: number;
    headers: Record<string, string>;
    bodyBase64?: string;
    bytesWritten?: number;
    sha256Hex: string;
    peerSpkiSha256: string;
  }>;
  startForegroundTransferService(title: string, message: string): Promise<ForegroundServiceStatus>;
  stopForegroundTransferService(): Promise<ForegroundServiceStatus>;
}

function resolveNativeModule(): NativeAllyTlsBridge | null {
  const g = globalThis as Record<string, unknown>;
  if (isNodeRuntime() && g.expo === undefined) {
    return null;
  }
  try {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const expoCore = require('expo-modules-core') as {
      requireOptionalNativeModule?: <T>(name: string) => T | null;
    };
    if (typeof expoCore.requireOptionalNativeModule === 'function') {
      return expoCore.requireOptionalNativeModule<NativeAllyTlsBridge>('AllyTls');
    }
  } catch {
    return null;
  }
  return null;
}

function isNodeRuntime(): boolean {
  return (
    typeof process !== 'undefined' &&
    typeof process.versions === 'object' &&
    process.versions !== null &&
    typeof process.versions.node === 'string'
  );
}

const BASE64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const BASE64_DEC = (() => {
  const tbl = new Int16Array(256);
  tbl.fill(-1);
  for (let i = 0; i < BASE64_CHARS.length; i += 1) {
    tbl[BASE64_CHARS.charCodeAt(i)] = i;
  }
  return tbl;
})();

function bytesToBase64(bytes: Uint8Array): string {
  let out = '';
  const len = bytes.length;
  let i = 0;
  while (i + 2 < len) {
    const n = (bytes[i] << 16) | (bytes[i + 1] << 8) | bytes[i + 2];
    out +=
      BASE64_CHARS[(n >>> 18) & 63] +
      BASE64_CHARS[(n >>> 12) & 63] +
      BASE64_CHARS[(n >>> 6) & 63] +
      BASE64_CHARS[n & 63];
    i += 3;
  }
  const rem = len - i;
  if (rem === 1) {
    const n = bytes[i] << 16;
    out += BASE64_CHARS[(n >>> 18) & 63] + BASE64_CHARS[(n >>> 12) & 63] + '==';
  } else if (rem === 2) {
    const n = (bytes[i] << 16) | (bytes[i + 1] << 8);
    out +=
      BASE64_CHARS[(n >>> 18) & 63] +
      BASE64_CHARS[(n >>> 12) & 63] +
      BASE64_CHARS[(n >>> 6) & 63] +
      '=';
  }
  return out;
}

function base64ToBytes(b64?: string): Uint8Array {
  if (!b64) {
    return new Uint8Array(0);
  }
  const cleaned = b64.replace(/[\r\n\s]/g, '').replace(/-/g, '+').replace(/_/g, '/');
  const noPad = cleaned.replace(/=+$/, '');
  if (!noPad) {
    return new Uint8Array(0);
  }
  const outLen = Math.floor((noPad.length * 3) / 4);
  const out = new Uint8Array(outLen);
  let outIdx = 0;
  let i = 0;
  while (i < noPad.length) {
    const c0 = BASE64_DEC[noPad.charCodeAt(i) & 0xff];
    const c1 = i + 1 < noPad.length ? BASE64_DEC[noPad.charCodeAt(i + 1) & 0xff] : 0;
    const c2 = i + 2 < noPad.length ? BASE64_DEC[noPad.charCodeAt(i + 2) & 0xff] : -1;
    const c3 = i + 3 < noPad.length ? BASE64_DEC[noPad.charCodeAt(i + 3) & 0xff] : -1;
    if (c0 < 0 || c1 < 0) {
      throw new Error('Invalid Base64 payload');
    }
    const triple = (c0 << 18) | (c1 << 12) | ((c2 > 0 ? c2 : 0) << 6) | (c3 > 0 ? c3 : 0);
    if (outIdx < outLen) out[outIdx++] = (triple >>> 16) & 0xff;
    if (c2 >= 0 && outIdx < outLen) out[outIdx++] = (triple >>> 8) & 0xff;
    if (c3 >= 0 && outIdx < outLen) out[outIdx++] = triple & 0xff;
    i += 4;
  }
  return outIdx === outLen ? out : out.subarray(0, outIdx);
}

export interface AllyTlsTransport {
  pinnedRequest(options: PinnedHttpRequestOptions): Promise<PinnedHttpResponse>;
  uploadChunkPinned(options: PinnedChunkUploadOptions): Promise<PinnedHttpResponse>;
  downloadRangePinned(options: PinnedRangeDownloadOptions): Promise<PinnedRangeDownloadResult>;
  startForegroundTransferService(title: string, message: string): Promise<ForegroundServiceStatus>;
  stopForegroundTransferService(): Promise<ForegroundServiceStatus>;
}

class DefaultAllyTlsTransport implements AllyTlsTransport {
  async pinnedRequest(options: PinnedHttpRequestOptions): Promise<PinnedHttpResponse> {
    const normalizedPin = normalizeSpkiBase64Url(options.pinnedSpkiSha256);
    if (!normalizedPin) {
      throw new TlsPinMismatchError('Pinned SPKI SHA-256 cannot be empty', '', '');
    }

    const nativeMod = resolveNativeModule();
    if (nativeMod) {
      const encoder = new TextEncoder();
      const rawBytes =
        options.bodyBytes ??
        (options.bodyText !== undefined ? encoder.encode(options.bodyText) : undefined);
      try {
        const res = await nativeMod.pinnedRequest({
          url: options.url,
          method: options.method,
          pinnedSpkiSha256: normalizedPin,
          headers: options.headers ?? {},
          bodyBase64: rawBytes ? bytesToBase64(rawBytes) : undefined,
          timeoutMs: options.timeoutMs ?? 15_000,
        });
        const decoded = base64ToBytes(res.bodyBase64);
        return {
          status: res.status,
          headers: res.headers,
          bodyText: new TextDecoder().decode(decoded),
          bodyBytes: decoded,
          peerSpkiSha256: res.peerSpkiSha256,
        };
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        if (msg.includes('TLS_PIN_MISMATCH')) {
          throw new TlsPinMismatchError(msg, normalizedPin, 'untrusted');
        }
        throw err;
      }
    }

    if (isNodeRuntime()) {
      // eslint-disable-next-line @typescript-eslint/no-require-imports
      const nodeHttps = require('./nodePinnedHttps') as typeof import('./nodePinnedHttps');
      return nodeHttps.nodePinnedRequest({
        ...options,
        pinnedSpkiSha256: normalizedPin,
      });
    }

    throw new Error(
      'Native AllyTls module is required on iOS/Android dev builds to enforce SPKI certificate pinning.',
    );
  }

  async uploadChunkPinned(options: PinnedChunkUploadOptions): Promise<PinnedHttpResponse> {
    const normalizedPin = normalizeSpkiBase64Url(options.pinnedSpkiSha256);
    const nativeMod = resolveNativeModule();
    if (nativeMod) {
      try {
        const res = await nativeMod.uploadChunkPinned({
          url: options.url,
          pinnedSpkiSha256: normalizedPin,
          headers: {
            ...options.headers,
            'Content-Type': 'application/octet-stream',
            'X-Chunk-Sha256': options.expectedChunkSha256Hex,
          },
          chunkBase64: options.chunkBytes ? bytesToBase64(options.chunkBytes) : undefined,
          fileUri: options.fileUri,
          offsetBytes: options.offsetBytes,
          lengthBytes: options.lengthBytes,
          expectedChunkSha256Hex: options.expectedChunkSha256Hex,
          timeoutMs: options.timeoutMs ?? 60_000,
          useBackgroundSession: options.useBackgroundSession ?? true,
        });
        return {
          status: res.status,
          headers: res.headers,
          bodyText: res.bodyText,
          bodyBytes: new TextEncoder().encode(res.bodyText),
          peerSpkiSha256: res.peerSpkiSha256,
        };
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        if (msg.includes('TLS_PIN_MISMATCH')) {
          throw new TlsPinMismatchError(msg, normalizedPin, 'untrusted');
        }
        throw err;
      }
    }

    if (isNodeRuntime()) {
      // eslint-disable-next-line @typescript-eslint/no-require-imports
      const nodeHttps = require('./nodePinnedHttps') as typeof import('./nodePinnedHttps');
      return nodeHttps.nodeUploadChunkPinned({
        ...options,
        pinnedSpkiSha256: normalizedPin,
      });
    }

    throw new Error('Native AllyTls module is required for SPKI-pinned chunked uploads.');
  }

  async downloadRangePinned(
    options: PinnedRangeDownloadOptions,
  ): Promise<PinnedRangeDownloadResult> {
    const normalizedPin = normalizeSpkiBase64Url(options.pinnedSpkiSha256);
    const nativeMod = resolveNativeModule();
    if (nativeMod) {
      try {
        const res = await nativeMod.downloadRangePinned({
          url: options.url,
          pinnedSpkiSha256: normalizedPin,
          headers: options.headers,
          startByte: options.startByte,
          endByte: options.endByte,
          destinationUri: options.destinationUri,
          timeoutMs: options.timeoutMs ?? 60_000,
        });
        const decoded = base64ToBytes(res.bodyBase64);
        const byteLen =
          typeof res.bytesWritten === 'number' ? res.bytesWritten : decoded.byteLength;
        return {
          status: res.status,
          headers: res.headers,
          bytes: decoded,
          byteLength: byteLen,
          sha256Hex: res.sha256Hex,
          peerSpkiSha256: res.peerSpkiSha256,
        };
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        if (msg.includes('TLS_PIN_MISMATCH')) {
          throw new TlsPinMismatchError(msg, normalizedPin, 'untrusted');
        }
        throw err;
      }
    }

    if (isNodeRuntime()) {
      // eslint-disable-next-line @typescript-eslint/no-require-imports
      const nodeHttps = require('./nodePinnedHttps') as typeof import('./nodePinnedHttps');
      return nodeHttps.nodeDownloadRangePinned({
        ...options,
        pinnedSpkiSha256: normalizedPin,
      });
    }

    throw new Error('Native AllyTls module is required for SPKI-pinned downloads.');
  }

  async startForegroundTransferService(
    title: string,
    message: string,
  ): Promise<ForegroundServiceStatus> {
    const nativeMod = resolveNativeModule();
    if (nativeMod) {
      return nativeMod.startForegroundTransferService(title, message);
    }
    return { active: false, platform: 'node' };
  }

  async stopForegroundTransferService(): Promise<ForegroundServiceStatus> {
    const nativeMod = resolveNativeModule();
    if (nativeMod) {
      return nativeMod.stopForegroundTransferService();
    }
    return { active: false, platform: 'node' };
  }
}

export const AllyTls: AllyTlsTransport = new DefaultAllyTlsTransport();
