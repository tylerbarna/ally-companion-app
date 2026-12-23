import { sha256 } from '@noble/hashes/sha2';
import { AllyTls, TlsPinMismatchError, type AllyTlsTransport } from 'ally-tls';
import * as FileSystem from 'expo-file-system';
import {
  base64ToBytes,
  bytesToHex,
  generateNonceHex,
  sha256Hex,
  signCanonicalRequest,
} from '../security/ed25519Auth';
import type { StoredDeviceCredentials } from '../security/keychain';
import { REPAIR_FOR_APPROVALS_MESSAGE, sendWithConfirmation } from './confirmedRequest';
import type { EndpointResolver, PairedEndpointConfig } from './endpointResolver';
import {
  ApiErrorEnvelopeSchema,
  ChunkPutResponseSchema,
  UploadCompleteResponseSchema,
  UploadInitResponseSchema,
  UploadStatusResponseSchema,
  type BrowsableRoot,
  type UploadCompleteResponse,
} from './schemas';

/** Spec Section 7.5 default chunk size: 4 MiB (4,194,304 bytes). */
export const DEFAULT_CHUNK_SIZE_BYTES = 4 * 1024 * 1024;
/** Spec Section 7.5 cellular/constrained-link fallback chunk size: 1 MiB (1,048,576 bytes). */
export const CONSTRAINED_CHUNK_SIZE_BYTES = 1 * 1024 * 1024;

export interface TransferProgressSnapshot {
  transferId: string;
  direction: 'upload' | 'download';
  fileName: string;
  totalBytes: number;
  transferredBytes: number;
  completedChunks: number;
  totalChunks: number;
  speedBytesPerSec: number;
  routeKind: PairedEndpointConfig['kind'] | 'demo';
  status: 'running' | 'paused' | 'switching_network' | 'verifying_sha256' | 'completed' | 'failed' | 'cancelled';
  sha256Verified: boolean;
  error?: string;
}

export class TransferController {
  private paused = false;
  private cancelled = false;
  private resumeWaiters: Array<() => void> = [];

  public pause(): void {
    this.paused = true;
  }

  public resume(): void {
    this.paused = false;
    const waiters = this.resumeWaiters.splice(0, this.resumeWaiters.length);
    for (const wake of waiters) {
      wake();
    }
  }

  public cancel(): void {
    this.cancelled = true;
    this.resume();
  }

  public get isPaused(): boolean {
    return this.paused;
  }

  public get isCancelled(): boolean {
    return this.cancelled;
  }

  public async waitIfPaused(): Promise<void> {
    if (this.cancelled) {
      throw new Error('Transfer cancelled by user');
    }
    if (!this.paused) {
      return;
    }
    await new Promise<void>((resolve) => {
      this.resumeWaiters.push(resolve);
    });
    if (this.cancelled) {
      throw new Error('Transfer cancelled by user');
    }
  }
}

export interface ResumableUploadOptions {
  root: BrowsableRoot['id'];
  relPath: string;
  payloadBytes?: Uint8Array;
  fileUri?: string;
  totalBytes?: number;
  overwrite?: boolean;
  confirmHeaders?: Record<string, string>;
  chunkSizeBytes?: number;
  maxFailoverAttempts?: number;
  candidates: PairedEndpointConfig[];
  resolver: EndpointResolver;
  credentials: StoredDeviceCredentials;
  tls?: AllyTlsTransport;
  controller?: TransferController;
  onProgress?: (snapshot: TransferProgressSnapshot) => void;
}

export function buildSafeFileUri(baseDirUri: string, relPath: string): string {
  const trimmedBase = baseDirUri.trim();
  const base = trimmedBase.endsWith('/') ? trimmedBase : `${trimmedBase}/`;
  const encodedRel = relPath
    .replace(/\\/g, '/')
    .split('/')
    .filter((seg) => seg.length > 0 && seg !== '.' && seg !== '..')
    .map((seg) => encodeURIComponent(seg))
    .join('/');
  return `${base}${encodedRel}`;
}

export class NonRetryableTransferHttpError extends Error {
  public readonly status: number;
  public readonly code?: string;

  constructor(status: number, message: string, code?: string) {
    super(code ? `${code}: ${message}` : message);
    this.name = 'NonRetryableTransferHttpError';
    this.status = status;
    this.code = code;
  }
}

function isDeterministicClientHttpStatus(status: number): boolean {
  return status >= 400 && status < 500;
}

function buildApiPath(endpoint: PairedEndpointConfig, subPath: string): string {
  const normalized = subPath.startsWith('/') ? subPath : `/${subPath}`;
  if (endpoint.kind === 'pc_bridge' && endpoint.handheld_id) {
    return normalized.replace(/^\/api\/v1\//, `/api/v1/h/${encodeURIComponent(endpoint.handheld_id)}/`);
  }
  return normalized;
}

function parseErrorMessage(bodyText: string, status: number): { code?: string; message: string } {
  try {
    const parsed = ApiErrorEnvelopeSchema.safeParse(JSON.parse(bodyText));
    if (parsed.success) {
      return {
        code: parsed.data.error.code,
        message: parsed.data.error.message,
      };
    }
  } catch {
    // Fall back to status message
  }
  return { message: `Transfer HTTP error ${status}` };
}

async function resolveLocalFileSize(fileUri: string): Promise<number> {
  const info = await FileSystem.getInfoAsync(fileUri);
  if (!info.exists) {
    throw new Error(`Local file does not exist: ${fileUri}`);
  }
  const size = 'size' in info && typeof info.size === 'number' ? info.size : 0;
  return Math.max(0, size);
}

async function readLocalFileSlice(
  fileUri: string,
  position: number,
  length: number,
): Promise<Uint8Array> {
  if (length <= 0) {
    return new Uint8Array(0);
  }
  const b64 = await FileSystem.readAsStringAsync(fileUri, {
    encoding: FileSystem.EncodingType.Base64,
    position,
    length,
  });
  return base64ToBytes(b64);
}

async function computeLocalFileSha256Hex(
  fileUri: string,
  totalBytes: number,
  sliceBytes = DEFAULT_CHUNK_SIZE_BYTES,
): Promise<string> {
  const step = Math.max(64 * 1024, Math.min(DEFAULT_CHUNK_SIZE_BYTES, sliceBytes));
  const hasher = sha256.create();
  let offset = 0;
  while (offset < totalBytes) {
    const readLen = Math.min(step, totalBytes - offset);
    const slice = await readLocalFileSlice(fileUri, offset, readLen);
    if (slice.byteLength === 0) {
      break;
    }
    hasher.update(slice);
    offset += slice.byteLength;
  }
  if (offset !== totalBytes) {
    throw new Error(
      `Local file byte length mismatch while computing SHA-256: expected ${totalBytes}, read ${offset}`,
    );
  }
  return bytesToHex(hasher.digest());
}

/**
 * Uploads a file in verified 4 MiB chunks over SPKI-pinned TLS with Ed25519
 * per-chunk signatures. Automatically fails over across Wi-Fi -> Tailscale -> Bridge
 * on mid-transfer socket drops, querying `GET /api/v1/transfers/uploads/{upload_id}`
 * on the newly resolved route and resuming strictly from unreceived chunks.
 */
export async function uploadFileResumable(
  options: ResumableUploadOptions,
): Promise<UploadCompleteResponse & { upload_id: string }> {
  if (options.payloadBytes === undefined && !options.fileUri) {
    throw new Error('uploadFileResumable requires either payloadBytes or fileUri');
  }
  const tls = options.tls ?? AllyTls;
  const chunkSize = options.chunkSizeBytes ?? DEFAULT_CHUNK_SIZE_BYTES;
  const maxFailovers = options.maxFailoverAttempts ?? 3;
  const controller = options.controller ?? new TransferController();
  const totalBytes =
    options.payloadBytes !== undefined
      ? options.payloadBytes.byteLength
      : options.totalBytes !== undefined && options.totalBytes >= 0
        ? options.totalBytes
        : await resolveLocalFileSize(options.fileUri!);
  const fullSha256 =
    options.payloadBytes !== undefined
      ? sha256Hex(options.payloadBytes)
      : await computeLocalFileSha256Hex(options.fileUri!, totalBytes, chunkSize);
  const idempotencyKey = generateNonceHex(16);
  const fileName = options.relPath.split(/[\\/]/).pop() || options.relPath;
  const startedAtMs = Date.now();

  let activeEndpoint = options.resolver.getActiveEndpoint();
  if (!activeEndpoint) {
    const resolved = await options.resolver.resolve(options.candidates);
    if (!resolved.activeEndpoint) {
      throw new Error('The handheld is asleep or not on Wi-Fi. Wake it, then send the file again.');
    }
    activeEndpoint = resolved.activeEndpoint;
  }

  options.resolver.beginTransfer();
  await tls.startForegroundTransferService(
    'Sending file to handheld',
    `Uploading ${fileName}`,
  );

  try {
    const initEndpoint = activeEndpoint;
    const initPath = buildApiPath(initEndpoint, '/api/v1/transfers/uploads');
    const initBody = JSON.stringify({
      root: options.root,
      rel_path: options.relPath,
      total_bytes: totalBytes,
      sha256: fullSha256,
      chunk_size: chunkSize,
      overwrite: options.overwrite ?? false,
      idempotency_key: idempotencyKey,
    });
    const initResp = await sendWithConfirmation({
      credentials: options.credentials,
      confirmHeaders: options.confirmHeaders,
      send: (signing) =>
        tls.pinnedRequest({
          url: `${initEndpoint.url.replace(/\/+$/, '')}${initPath}`,
          method: 'POST',
          pinnedSpkiSha256: initEndpoint.spkiSha256,
          headers: {
            ...(options.confirmHeaders ?? {}),
            ...signCanonicalRequest({
              method: 'POST',
              rawPathAndQuery: initPath,
              clientId: options.credentials.clientId,
              privateKeyHex: options.credentials.privateKeyHex,
              body: initBody,
              ...signing,
            }).headers,
            'Content-Type': 'application/json',
          },
          bodyText: initBody,
        }),
    });

    if (initResp.status !== 200 && initResp.status !== 201) {
      const errInfo = parseErrorMessage(initResp.bodyText, initResp.status);
      throw new Error(
        errInfo.code === 'CONFIRMATION_KEY_REQUIRED'
          ? REPAIR_FOR_APPROVALS_MESSAGE
          : errInfo.message,
      );
    }

    const initData = UploadInitResponseSchema.parse(JSON.parse(initResp.bodyText));
    const uploadId = initData.upload_id;
    const effectiveChunkSize = initData.chunk_size;
    const totalChunks =
      totalBytes === 0 ? 0 : Math.ceil(totalBytes / effectiveChunkSize);
    const receivedSet = new Set<number>(initData.received_chunks);

    const emitProgress = (
      status: TransferProgressSnapshot['status'],
      sha256Verified = false,
      error?: string,
    ): void => {
      if (!options.onProgress) {
        return;
      }
      const completedChunks = receivedSet.size;
      const transferredBytes = Math.min(totalBytes, completedChunks * effectiveChunkSize);
      const elapsedSec = Math.max(0.05, (Date.now() - startedAtMs) / 1000);
      options.onProgress({
        transferId: uploadId,
        direction: 'upload',
        fileName,
        totalBytes,
        transferredBytes: status === 'completed' ? totalBytes : transferredBytes,
        completedChunks,
        totalChunks,
        speedBytesPerSec: Math.round(transferredBytes / elapsedSec),
        routeKind: activeEndpoint ? activeEndpoint.kind : 'direct_lan',
        status,
        sha256Verified,
        error,
      });
    };

    emitProgress('running');

    let failoverCount = 0;
    let chunkIndex = 0;

    while (chunkIndex < totalChunks) {
      await controller.waitIfPaused();
      if (receivedSet.has(chunkIndex)) {
        chunkIndex += 1;
        continue;
      }

      const startOffset = chunkIndex * effectiveChunkSize;
      const endOffset = Math.min(totalBytes, startOffset + effectiveChunkSize);
      const sliceLength = Math.max(0, endOffset - startOffset);
      const inMemorySlice =
        options.payloadBytes !== undefined
          ? options.payloadBytes.subarray(startOffset, endOffset)
          : undefined;
      const chunkShaHex =
        inMemorySlice !== undefined
          ? sha256Hex(inMemorySlice)
          : sha256Hex(await readLocalFileSlice(options.fileUri!, startOffset, sliceLength));

      const chunkPath = buildApiPath(
        activeEndpoint,
        `/api/v1/transfers/uploads/${encodeURIComponent(uploadId)}/chunks/${chunkIndex}`,
      );
      const signedChunk = signCanonicalRequest({
        method: 'PUT',
        rawPathAndQuery: chunkPath,
        clientId: options.credentials.clientId,
        privateKeyHex: options.credentials.privateKeyHex,
        bodySha256HexOverride: chunkShaHex,
      });

      try {
        const putResp = await tls.uploadChunkPinned({
          url: `${activeEndpoint.url.replace(/\/+$/, '')}${chunkPath}`,
          pinnedSpkiSha256: activeEndpoint.spkiSha256,
          headers: { ...signedChunk.headers },
          ...(inMemorySlice !== undefined
            ? { chunkBytes: inMemorySlice }
            : {
                fileUri: options.fileUri!,
                offsetBytes: startOffset,
                lengthBytes: sliceLength,
              }),
          expectedChunkSha256Hex: chunkShaHex,
        });

        if (putResp.status < 200 || putResp.status >= 300) {
          const errInfo = parseErrorMessage(putResp.bodyText, putResp.status);
          if (isDeterministicClientHttpStatus(putResp.status)) {
            throw new NonRetryableTransferHttpError(putResp.status, errInfo.message, errInfo.code);
          }
          throw new Error(errInfo.code ? `${errInfo.code}: ${errInfo.message}` : errInfo.message);
        }

        ChunkPutResponseSchema.parse(JSON.parse(putResp.bodyText));
        receivedSet.add(chunkIndex);
        chunkIndex += 1;
        emitProgress('running');
      } catch (err) {
        if (err instanceof TlsPinMismatchError || err instanceof NonRetryableTransferHttpError) {
          emitProgress('failed', false, err.message);
          throw err;
        }
        const message = err instanceof Error ? err.message : String(err);
        if (message.includes('TRANSFER_CHECKSUM_MISMATCH') || controller.isCancelled) {
          emitProgress('failed', false, message);
          throw err;
        }

        failoverCount += 1;
        if (failoverCount > maxFailovers) {
          emitProgress('failed', false, message);
          throw new Error(`The connection kept dropping, so the file was not sent. Try again. (${message})`);
        }

        emitProgress('switching_network');
        const nextResolution = await options.resolver.resolve(options.candidates, {
          forceFailoverFromCurrent: true,
        });
        if (!nextResolution.activeEndpoint) {
          emitProgress('failed', false, 'The handheld stopped answering');
          throw new Error('The handheld stopped answering, so the file was not sent. Try again.');
        }
        activeEndpoint = nextResolution.activeEndpoint;

        // Query authoritative received_chunks on the failover endpoint before resuming
        const statusPath = buildApiPath(
          activeEndpoint,
          `/api/v1/transfers/uploads/${encodeURIComponent(uploadId)}`,
        );
        const signedStatus = signCanonicalRequest({
          method: 'GET',
          rawPathAndQuery: statusPath,
          clientId: options.credentials.clientId,
          privateKeyHex: options.credentials.privateKeyHex,
        });
        const statusResp = await tls.pinnedRequest({
          url: `${activeEndpoint.url.replace(/\/+$/, '')}${statusPath}`,
          method: 'GET',
          pinnedSpkiSha256: activeEndpoint.spkiSha256,
          headers: { ...signedStatus.headers },
        });
        if (statusResp.status === 200) {
          const statusData = UploadStatusResponseSchema.parse(JSON.parse(statusResp.bodyText));
          receivedSet.clear();
          for (const idx of statusData.received_chunks) {
            receivedSet.add(idx);
          }
          chunkIndex = 0;
        } else if (isDeterministicClientHttpStatus(statusResp.status)) {
          const errInfo = parseErrorMessage(statusResp.bodyText, statusResp.status);
          const fatalErr = new NonRetryableTransferHttpError(
            statusResp.status,
            errInfo.message,
            errInfo.code,
          );
          emitProgress('failed', false, fatalErr.message);
          throw fatalErr;
        }
      }
    }

    emitProgress('verifying_sha256');
    const completePath = buildApiPath(
      activeEndpoint,
      `/api/v1/transfers/uploads/${encodeURIComponent(uploadId)}/complete`,
    );
    const completeBody = JSON.stringify({ sha256: fullSha256 });
    const signedComplete = signCanonicalRequest({
      method: 'POST',
      rawPathAndQuery: completePath,
      clientId: options.credentials.clientId,
      privateKeyHex: options.credentials.privateKeyHex,
      body: completeBody,
    });

    const completeResp = await tls.pinnedRequest({
      url: `${activeEndpoint.url.replace(/\/+$/, '')}${completePath}`,
      method: 'POST',
      pinnedSpkiSha256: activeEndpoint.spkiSha256,
      headers: {
        ...signedComplete.headers,
        'Content-Type': 'application/json',
      },
      bodyText: completeBody,
    });

    if (completeResp.status < 200 || completeResp.status >= 300) {
      const errInfo = parseErrorMessage(completeResp.bodyText, completeResp.status);
      emitProgress('failed', false, errInfo.message);
      throw new Error(errInfo.code ? `${errInfo.code}: ${errInfo.message}` : errInfo.message);
    }

    const completed = UploadCompleteResponseSchema.parse(JSON.parse(completeResp.bodyText));
    if (completed.sha256.toLowerCase() !== fullSha256.toLowerCase()) {
      throw new Error('Server reported SHA-256 mismatch upon upload completion');
    }
    emitProgress('completed', true);
    return { ...completed, upload_id: completed.upload_id ?? uploadId };
  } finally {
    options.resolver.endTransfer();
    await tls.stopForegroundTransferService();
  }
}

export interface ResumableDownloadOptions {
  root: BrowsableRoot['id'];
  relPath: string;
  expectedTotalBytes?: number;
  expectedSha256Hex?: string;
  chunkSizeBytes?: number;
  maxFailoverAttempts?: number;
  destinationUri?: string;
  candidates: PairedEndpointConfig[];
  resolver: EndpointResolver;
  credentials: StoredDeviceCredentials;
  tls?: AllyTlsTransport;
  controller?: TransferController;
  onProgress?: (snapshot: TransferProgressSnapshot) => void;
}

export async function downloadFileResumable(
  options: ResumableDownloadOptions,
): Promise<{ bytes: Uint8Array; totalBytes: number; sha256Hex: string }> {
  const tls = options.tls ?? AllyTls;
  const chunkSize = options.chunkSizeBytes ?? DEFAULT_CHUNK_SIZE_BYTES;
  const maxFailovers = options.maxFailoverAttempts ?? 3;
  const controller = options.controller ?? new TransferController();
  const transferId = `dl_${generateNonceHex(8)}`;
  const fileName = options.relPath.split(/[\\/]/).pop() || options.relPath;
  const startedAtMs = Date.now();
  const streamToDiskOnly = Boolean(options.destinationUri);

  let activeEndpoint = options.resolver.getActiveEndpoint();
  if (!activeEndpoint) {
    const resolved = await options.resolver.resolve(options.candidates);
    if (!resolved.activeEndpoint) {
      throw new Error('The handheld is asleep or not on Wi-Fi. Wake it, then download the file again.');
    }
    activeEndpoint = resolved.activeEndpoint;
  }

  options.resolver.beginTransfer();
  await tls.startForegroundTransferService('Downloading from handheld', fileName);

  try {
    const collectedChunks: Uint8Array[] = [];
    let completedChunksCount = 0;
    let offset = 0;
    let totalBytes = options.expectedTotalBytes ?? 0;
    let expectedSha = options.expectedSha256Hex?.toLowerCase() ?? '';
    let failoverCount = 0;

    while (true) {
      await controller.waitIfPaused();
      const query = `?root=${encodeURIComponent(options.root)}&path=${encodeURIComponent(options.relPath)}`;
      const dlPath = buildApiPath(activeEndpoint, `/api/v1/transfers/downloads${query}`);
      const signed = signCanonicalRequest({
        method: 'GET',
        rawPathAndQuery: dlPath,
        clientId: options.credentials.clientId,
        privateKeyHex: options.credentials.privateKeyHex,
      });

      const isKnownZeroByte = offset === 0 && options.expectedTotalBytes === 0;
      const endByte = offset + chunkSize - 1;
      try {
        let rangeResp = await tls.downloadRangePinned({
          url: `${activeEndpoint.url.replace(/\/+$/, '')}${dlPath}`,
          pinnedSpkiSha256: activeEndpoint.spkiSha256,
          headers: { ...signed.headers },
          startByte: isKnownZeroByte ? undefined : offset,
          endByte: isKnownZeroByte ? undefined : endByte,
          destinationUri: options.destinationUri,
        });

        if (
          offset === 0 &&
          rangeResp.status === 416 &&
          (rangeResp.headers['content-range'] ?? '').trim() === 'bytes */0'
        ) {
          const retrySigned = signCanonicalRequest({
            method: 'GET',
            rawPathAndQuery: dlPath,
            clientId: options.credentials.clientId,
            privateKeyHex: options.credentials.privateKeyHex,
          });
          rangeResp = await tls.downloadRangePinned({
            url: `${activeEndpoint.url.replace(/\/+$/, '')}${dlPath}`,
            pinnedSpkiSha256: activeEndpoint.spkiSha256,
            headers: { ...retrySigned.headers },
            destinationUri: options.destinationUri,
          });
        }

        if (rangeResp.status !== 200 && rangeResp.status !== 206) {
          const errBodyText =
            rangeResp.bytes.byteLength > 0 ? new TextDecoder().decode(rangeResp.bytes) : '';
          const errInfo = parseErrorMessage(errBodyText, rangeResp.status);
          if (isDeterministicClientHttpStatus(rangeResp.status)) {
            throw new NonRetryableTransferHttpError(
              rangeResp.status,
              errInfo.message,
              errInfo.code,
            );
          }
          throw new Error(errInfo.code ? `${errInfo.code}: ${errInfo.message}` : errInfo.message);
        }

        const chunkLen =
          typeof rangeResp.byteLength === 'number'
            ? rangeResp.byteLength
            : rangeResp.bytes.byteLength;

        if (!expectedSha && rangeResp.headers['x-file-sha256']) {
          expectedSha = rangeResp.headers['x-file-sha256'].trim().toLowerCase();
        }
        const contentRange = rangeResp.headers['content-range'];
        if (contentRange) {
          const slashIdx = contentRange.lastIndexOf('/');
          if (slashIdx > 0) {
            const parsedTotal = Number(contentRange.slice(slashIdx + 1));
            if (Number.isFinite(parsedTotal) && parsedTotal > 0) {
              totalBytes = parsedTotal;
            }
          }
        } else if (rangeResp.status === 200) {
          totalBytes = chunkLen;
        }

        if (rangeResp.status === 200 && offset > 0) {
          collectedChunks.length = 0;
          completedChunksCount = 0;
          offset = 0;
        }

        if (!streamToDiskOnly) {
          collectedChunks.push(rangeResp.bytes);
        }
        completedChunksCount += 1;
        offset += chunkLen;

        if (options.onProgress) {
          const elapsedSec = Math.max(0.05, (Date.now() - startedAtMs) / 1000);
          const totalChunks = totalBytes > 0 ? Math.ceil(totalBytes / chunkSize) : 1;
          options.onProgress({
            transferId,
            direction: 'download',
            fileName,
            totalBytes: Math.max(totalBytes, offset),
            transferredBytes: offset,
            completedChunks: completedChunksCount,
            totalChunks,
            speedBytesPerSec: Math.round(offset / elapsedSec),
            routeKind: activeEndpoint.kind,
            status: 'running',
            sha256Verified: false,
          });
        }

        if (
          rangeResp.status === 200 ||
          chunkLen === 0 ||
          (totalBytes > 0 && offset >= totalBytes)
        ) {
          break;
        }
      } catch (err) {
        if (
          err instanceof TlsPinMismatchError ||
          err instanceof NonRetryableTransferHttpError ||
          controller.isCancelled
        ) {
          throw err;
        }
        failoverCount += 1;
        if (failoverCount > maxFailovers) {
          throw err;
        }
        const nextResolution = await options.resolver.resolve(options.candidates, {
          forceFailoverFromCurrent: true,
        });
        if (!nextResolution.activeEndpoint) {
          throw new Error('The handheld stopped answering, so the file was not downloaded. Try again.');
        }
        activeEndpoint = nextResolution.activeEndpoint;
      }
    }

    let fullBuffer: Uint8Array;
    let computedSha: string;

    if (streamToDiskOnly && options.destinationUri) {
      const diskSize = await resolveLocalFileSize(options.destinationUri);
      if (diskSize !== offset) {
        throw new Error(
          `Downloaded file size mismatch on disk: expected ${offset} bytes, found ${diskSize} bytes`,
        );
      }
      computedSha = await computeLocalFileSha256Hex(
        options.destinationUri,
        diskSize,
        chunkSize,
      );
      fullBuffer = new Uint8Array(0);
    } else {
      fullBuffer = new Uint8Array(offset);
      let cursor = 0;
      for (const part of collectedChunks) {
        fullBuffer.set(part, cursor);
        cursor += part.byteLength;
      }
      computedSha = sha256Hex(fullBuffer);
    }

    if (expectedSha && computedSha.toLowerCase() !== expectedSha) {
      throw new Error(
        `Downloaded file SHA-256 mismatch: expected ${expectedSha}, computed ${computedSha}`,
      );
    }

    if (options.onProgress) {
      options.onProgress({
        transferId,
        direction: 'download',
        fileName,
        totalBytes: offset,
        transferredBytes: offset,
        completedChunks: completedChunksCount,
        totalChunks: Math.max(1, completedChunksCount),
        speedBytesPerSec: offset,
        routeKind: activeEndpoint.kind,
        status: 'completed',
        sha256Verified: true,
      });
    }

    return { bytes: fullBuffer, totalBytes: offset, sha256Hex: computedSha };
  } finally {
    options.resolver.endTransfer();
    await tls.stopForegroundTransferService();
  }
}
