import * as ed from '@noble/ed25519';
import { sha256, sha512 } from '@noble/hashes/sha2';
import * as ExpoCrypto from 'expo-crypto';
import type { DeviceRole } from '../api/schemas';

// Wire pure-JS SHA-512 so Ed25519 works identically on Hermes (iOS/Android) and Node without SubtleCrypto
ed.etc.sha512Sync = (...messages: Uint8Array[]) => sha512(ed.etc.concatBytes(...messages));
ed.etc.sha512Async = async (...messages: Uint8Array[]) => sha512(ed.etc.concatBytes(...messages));

export interface Ed25519DeviceKeypair {
  privateKeyHex: string;
  publicKeyHex: string;
  publicKeyBase64: string;
}

export interface SignedRequestHeaders {
  'X-Ally-Client-Id': string;
  'X-Ally-Timestamp': string;
  'X-Ally-Nonce': string;
  'X-Ally-Signature': string;
  /** Present only when the request was signed as user-confirmed. */
  'X-Ally-User-Confirmed'?: 'true';
  /** Second signature, made with the separately stored approval key. */
  'X-Ally-Confirm-Signature'?: string;
}

export interface SignCanonicalRequestInput {
  method: string;
  rawPathAndQuery: string;
  clientId: string;
  privateKeyHex: string;
  body?: string | Uint8Array;
  bodySha256HexOverride?: string;
  timestampMs?: number;
  nonceHex?: string;
  /** Adds the signed `X-Ally-User-Confirmed:true` line and header. */
  userConfirmed?: boolean;
  /** Approval key that co-signs the same bytes. Only valid with `userConfirmed`. */
  confirmPrivateKeyHex?: string;
}

export interface ParsedPairingQrPayload {
  version: 1;
  deviceId: string;
  role: DeviceRole;
  name: string;
  spkiSha256: string;
  pairingToken: string;
  shortCode: string;
  endpoints: string[];
  /** True for typed setup codes, where the real device id is only known after pairing. */
  deviceIdIsPlaceholder?: boolean;
}

export class PairingQrValidationError extends Error {
  public readonly code = 'INVALID_PAIRING_QR' as const;

  constructor(message: string) {
    super(message);
    this.name = 'PairingQrValidationError';
  }
}

export function csprngBytes(length: number): Uint8Array {
  try {
    if (typeof ExpoCrypto.getRandomBytes === 'function') {
      return ExpoCrypto.getRandomBytes(length);
    }
  } catch {
    // Fall back to WebCrypto below in Node/Jest environments
  }
  if (typeof globalThis.crypto?.getRandomValues === 'function') {
    const out = new Uint8Array(length);
    globalThis.crypto.getRandomValues(out);
    return out;
  }
  throw new Error('No CSPRNG available for cryptographic key or nonce generation');
}

export function bytesToHex(bytes: Uint8Array): string {
  return ed.etc.bytesToHex(bytes);
}

export function hexToBytes(hex: string): Uint8Array {
  return ed.etc.hexToBytes(hex);
}

const BASE64_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const BASE64_LOOKUP = (() => {
  const table = new Int16Array(256);
  table.fill(-1);
  for (let i = 0; i < BASE64_ALPHABET.length; i += 1) {
    table[BASE64_ALPHABET.charCodeAt(i)] = i;
  }
  return table;
})();

export function bytesToBase64(bytes: Uint8Array): string {
  let out = '';
  const len = bytes.length;
  let i = 0;
  while (i + 2 < len) {
    const n = (bytes[i] << 16) | (bytes[i + 1] << 8) | bytes[i + 2];
    out +=
      BASE64_ALPHABET[(n >>> 18) & 63] +
      BASE64_ALPHABET[(n >>> 12) & 63] +
      BASE64_ALPHABET[(n >>> 6) & 63] +
      BASE64_ALPHABET[n & 63];
    i += 3;
  }
  const rem = len - i;
  if (rem === 1) {
    const n = bytes[i] << 16;
    out += BASE64_ALPHABET[(n >>> 18) & 63] + BASE64_ALPHABET[(n >>> 12) & 63] + '==';
  } else if (rem === 2) {
    const n = (bytes[i] << 16) | (bytes[i + 1] << 8);
    out +=
      BASE64_ALPHABET[(n >>> 18) & 63] +
      BASE64_ALPHABET[(n >>> 12) & 63] +
      BASE64_ALPHABET[(n >>> 6) & 63] +
      '=';
  }
  return out;
}

export function base64ToBytes(b64: string): Uint8Array {
  const cleaned = b64.replace(/[\r\n\s]/g, '').replace(/-/g, '+').replace(/_/g, '/');
  if (!cleaned) {
    return new Uint8Array(0);
  }
  const noPad = cleaned.replace(/=+$/, '');
  const outLen = Math.floor((noPad.length * 3) / 4);
  const out = new Uint8Array(outLen);
  let outIdx = 0;
  let i = 0;
  while (i < noPad.length) {
    const c0 = BASE64_LOOKUP[noPad.charCodeAt(i) & 0xff];
    const c1 = i + 1 < noPad.length ? BASE64_LOOKUP[noPad.charCodeAt(i + 1) & 0xff] : 0;
    const c2 = i + 2 < noPad.length ? BASE64_LOOKUP[noPad.charCodeAt(i + 2) & 0xff] : -1;
    const c3 = i + 3 < noPad.length ? BASE64_LOOKUP[noPad.charCodeAt(i + 3) & 0xff] : -1;
    if (c0 < 0 || c1 < 0) {
      throw new Error('Invalid Base64 character encountered');
    }
    const triple = (c0 << 18) | (c1 << 12) | ((c2 > 0 ? c2 : 0) << 6) | (c3 > 0 ? c3 : 0);
    if (outIdx < outLen) out[outIdx++] = (triple >>> 16) & 0xff;
    if (c2 >= 0 && outIdx < outLen) out[outIdx++] = (triple >>> 8) & 0xff;
    if (c3 >= 0 && outIdx < outLen) out[outIdx++] = triple & 0xff;
    i += 4;
  }
  return outIdx === outLen ? out : out.subarray(0, outIdx);
}

export function bytesToBase64Url(bytes: Uint8Array): string {
  return bytesToBase64(bytes).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function sha256Hex(payload?: string | Uint8Array): string {
  if (payload === undefined) {
    return bytesToHex(sha256(new Uint8Array(0)));
  }
  const raw = typeof payload === 'string' ? new TextEncoder().encode(payload) : payload;
  return bytesToHex(sha256(raw));
}

export function generateEd25519Keypair(): Ed25519DeviceKeypair {
  const privBytes = csprngBytes(32);
  const pubBytes = ed.getPublicKey(privBytes);
  return {
    privateKeyHex: bytesToHex(privBytes),
    publicKeyHex: bytesToHex(pubBytes),
    publicKeyBase64: bytesToBase64(pubBytes),
  };
}

export function generateNonceHex(byteLength = 16): string {
  return bytesToHex(csprngBytes(byteLength));
}

/**
 * Builds the canonical request string specified by Ally Companion Layer 3 auth:
 * `<HTTP_METHOD>\n<RAW_PATH_AND_QUERY>\n<X-Ally-Timestamp>\n<X-Ally-Nonce>\n<SHA256_HEX_OF_BODY>`
 * plus a trailing `\nX-Ally-User-Confirmed:true` line when the request carries that header, so the
 * confirmation cannot be added to or removed from a signed request.
 */
export function buildCanonicalAuthString(params: {
  method: string;
  rawPathAndQuery: string;
  timestampMs: number | string;
  nonceHex: string;
  bodySha256Hex: string;
  userConfirmed?: boolean;
}): string {
  const upperMethod = params.method.trim().toUpperCase();
  const normalizedPath = params.rawPathAndQuery.startsWith('/')
    ? params.rawPathAndQuery
    : `/${params.rawPathAndQuery}`;
  return [
    upperMethod,
    normalizedPath,
    String(params.timestampMs),
    params.nonceHex,
    params.bodySha256Hex.toLowerCase(),
    ...(params.userConfirmed ? ['X-Ally-User-Confirmed:true'] : []),
  ].join('\n');
}

export function signCanonicalRequest(input: SignCanonicalRequestInput): {
  headers: SignedRequestHeaders;
  canonicalString: string;
  bodySha256Hex: string;
} {
  const timestampMs = input.timestampMs ?? Date.now();
  const nonceHex = input.nonceHex ?? generateNonceHex(16);
  if (!/^[0-9a-f]{32,}$/i.test(nonceHex)) {
    throw new Error('Nonce must be at least 16 random bytes encoded as hex');
  }
  if (input.confirmPrivateKeyHex && !input.userConfirmed) {
    throw new Error('The approval key may only sign user-confirmed requests');
  }

  const bodyDigest = (input.bodySha256HexOverride ?? sha256Hex(input.body)).toLowerCase();
  const canonicalString = buildCanonicalAuthString({
    method: input.method,
    rawPathAndQuery: input.rawPathAndQuery,
    timestampMs,
    nonceHex,
    bodySha256Hex: bodyDigest,
    userConfirmed: input.userConfirmed,
  });

  const messageBytes = new TextEncoder().encode(canonicalString);
  const signatureBytes = ed.sign(messageBytes, hexToBytes(input.privateKeyHex));

  return {
    headers: {
      'X-Ally-Client-Id': input.clientId,
      'X-Ally-Timestamp': String(timestampMs),
      'X-Ally-Nonce': nonceHex,
      'X-Ally-Signature': bytesToBase64Url(signatureBytes),
      ...(input.userConfirmed ? { 'X-Ally-User-Confirmed': 'true' as const } : {}),
      ...(input.confirmPrivateKeyHex
        ? {
            'X-Ally-Confirm-Signature': bytesToBase64Url(
              ed.sign(messageBytes, hexToBytes(input.confirmPrivateKeyHex)),
            ),
          }
        : {}),
    },
    canonicalString,
    bodySha256Hex: bodyDigest,
  };
}

export function verifyCanonicalRequestSignature(params: {
  method: string;
  rawPathAndQuery: string;
  timestampHeader: string;
  nonceHeader: string;
  signatureBase64Url: string;
  publicKeyBase64: string;
  body?: string | Uint8Array;
  bodySha256HexOverride?: string;
  userConfirmed?: boolean;
}): boolean {
  try {
    const bodyDigest = (params.bodySha256HexOverride ?? sha256Hex(params.body)).toLowerCase();
    const canonical = buildCanonicalAuthString({
      method: params.method,
      rawPathAndQuery: params.rawPathAndQuery,
      timestampMs: params.timestampHeader,
      nonceHex: params.nonceHeader,
      bodySha256Hex: bodyDigest,
      userConfirmed: params.userConfirmed,
    });
    const sigBytes = base64ToBytes(params.signatureBase64Url);
    const pubBytes = base64ToBytes(params.publicKeyBase64);
    if (sigBytes.length !== 64 || pubBytes.length !== 32) {
      return false;
    }
    return ed.verify(sigBytes, new TextEncoder().encode(canonical), pubBytes);
  } catch {
    return false;
  }
}

const SHORT_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';

/**
 * Derives an unambiguous 8-character human-readable fallback setup code (`ABCD-EFGH`)
 * from a pairing token for manual entry when a camera is unavailable.
 */
export function deriveManualSetupCode(pairingToken: string): string {
  const digest = sha256(
    new TextEncoder().encode(`allypair-v1-fallback:${pairingToken.trim()}`),
  );
  let chars = '';
  for (let i = 0; i < 8; i += 1) {
    chars += SHORT_CODE_ALPHABET[digest[i] % SHORT_CODE_ALPHABET.length];
  }
  return `${chars.slice(0, 4)}-${chars.slice(4, 8)}`;
}

function validateHttpsEndpointUrl(rawEndpoint: string): string {
  const trimmed = rawEndpoint.trim();
  if (!trimmed) {
    throw new PairingQrValidationError('Endpoint URL cannot be empty');
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new PairingQrValidationError(`Invalid endpoint URL: ${trimmed}`);
  }
  if (parsed.protocol !== 'https:') {
    throw new PairingQrValidationError(
      `Pairing endpoint must use https:// TLS, rejected ${parsed.protocol}`,
    );
  }
  if (parsed.username || parsed.password) {
    throw new PairingQrValidationError('Pairing endpoint URL must not embed credentials');
  }
  if (!parsed.hostname) {
    throw new PairingQrValidationError('Pairing endpoint URL is missing a hostname');
  }
  return parsed.origin;
}

function validateSpkiFingerprint(rawSpki: string): string {
  const cleaned = rawSpki.trim().replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  if (!/^[A-Za-z0-9_-]{43}$/.test(cleaned)) {
    throw new PairingQrValidationError(
      'SPKI fingerprint must be a valid 256-bit base64url SHA-256 digest (43 characters)',
    );
  }
  const decoded = base64ToBytes(cleaned);
  if (decoded.length !== 32) {
    throw new PairingQrValidationError('SPKI fingerprint must decode to 32 bytes');
  }
  return cleaned;
}

/**
 * Parses and validates a QR pairing URI:
 * `allypair://v1?id=<uuid>&role=<handheld|bridge>&name=<label>&spki=<b64url_sha256>&tok=<b64url_token>&ep=<url1,url2>`
 */
export function parsePairingQrUri(rawUri: string): ParsedPairingQrPayload {
  const trimmed = rawUri.trim();
  if (!trimmed.startsWith('allypair://')) {
    throw new PairingQrValidationError('This is not an Ally Companion pairing code');
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new PairingQrValidationError('This pairing code could not be read. Make a new one');
  }

  const versionHost = (parsed.hostname || parsed.pathname.replace(/^\/+/, '')).toLowerCase();
  if (versionHost !== 'v1') {
    throw new PairingQrValidationError(`Unsupported pairing protocol version: ${versionHost || 'none'}`);
  }

  const deviceId = (parsed.searchParams.get('id') ?? '').trim();
  if (!/^[A-Za-z0-9._-]{4,128}$/.test(deviceId)) {
    throw new PairingQrValidationError('Missing or invalid device id in pairing QR code');
  }

  const roleRaw = (parsed.searchParams.get('role') ?? '').trim();
  if (roleRaw !== 'handheld' && roleRaw !== 'bridge') {
    throw new PairingQrValidationError('Pairing role must be "handheld" or "bridge"');
  }

  const name = (parsed.searchParams.get('name') ?? '').trim() || 'Windows Handheld';
  if (name.length > 80) {
    throw new PairingQrValidationError('Device name in QR payload exceeds 80 characters');
  }

  const spkiSha256 = validateSpkiFingerprint(parsed.searchParams.get('spki') ?? '');

  const pairingToken = (parsed.searchParams.get('tok') ?? '').trim();
  if (!/^[A-Za-z0-9_-]{16,256}$/.test(pairingToken)) {
    throw new PairingQrValidationError('Missing or invalid single-use pairing token');
  }

  const epParam = (parsed.searchParams.get('ep') ?? '').trim();
  if (!epParam) {
    throw new PairingQrValidationError('Pairing QR code contains no candidate HTTPS endpoints');
  }

  const endpoints = Array.from(
    new Set(
      epParam
        .split(',')
        .map((item) => item.trim())
        .filter((item) => item.length > 0)
        .map(validateHttpsEndpointUrl),
    ),
  );
  if (endpoints.length === 0) {
    throw new PairingQrValidationError('No valid HTTPS endpoints found in pairing QR code');
  }

  return {
    version: 1,
    deviceId,
    role: roleRaw,
    name,
    spkiSha256,
    pairingToken,
    shortCode: deriveManualSetupCode(pairingToken),
    endpoints,
  };
}

export function validateManualPairingCodeInput(input: {
  host: string;
  port: string | number;
  setupCode: string;
  spkiSha256: string;
  role?: DeviceRole;
  deviceId?: string;
  name?: string;
}): ParsedPairingQrPayload {
  const host = input.host.trim();
  if (!host || /[\s/?#@]/.test(host)) {
    throw new PairingQrValidationError('Enter a valid IP address or hostname');
  }
  const portNum = Number(input.port);
  if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) {
    throw new PairingQrValidationError('Port must be between 1 and 65535');
  }

  const normalizedCode = input.setupCode.trim().toUpperCase().replace(/\s+/g, '');
  if (!/^[A-Z2-9]{4}-?[A-Z2-9]{4}$/.test(normalizedCode)) {
    throw new PairingQrValidationError('Setup code must be 8 characters (for example ABCD-EFGH)');
  }
  const formattedCode = normalizedCode.includes('-')
    ? normalizedCode
    : `${normalizedCode.slice(0, 4)}-${normalizedCode.slice(4, 8)}`;

  const spkiSha256 = validateSpkiFingerprint(input.spkiSha256);
  const formattedHost = host.includes(':') && !host.startsWith('[') ? `[${host}]` : host;
  const endpoint = validateHttpsEndpointUrl(`https://${formattedHost}:${portNum}`);

  return {
    version: 1,
    deviceId: input.deviceId?.trim() || `manual-${formattedCode.toLowerCase()}`,
    role: input.role ?? 'handheld',
    name: input.name?.trim() || `Handheld (${host})`,
    spkiSha256,
    pairingToken: formattedCode,
    shortCode: formattedCode,
    endpoints: [endpoint],
    deviceIdIsPlaceholder: !input.deviceId?.trim(),
  };
}
