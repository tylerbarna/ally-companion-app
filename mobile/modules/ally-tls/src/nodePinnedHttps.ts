import { Buffer as NodeBuffer } from 'node:buffer';
import * as crypto from 'node:crypto';
import * as fs from 'node:fs';
import * as http from 'node:http';
import * as tls from 'node:tls';
import { URL, fileURLToPath } from 'node:url';
import {
  TlsPinMismatchError,
  normalizeSpkiBase64Url,
  type PinnedChunkUploadOptions,
  type PinnedHttpRequestOptions,
  type PinnedHttpResponse,
  type PinnedRangeDownloadOptions,
  type PinnedRangeDownloadResult,
} from './AllyTlsModule';

export function computeX509SpkiSha256Base64Url(
  certPemOrDer: string | NodeBuffer | Uint8Array,
): string {
  const x509 = new crypto.X509Certificate(certPemOrDer);
  const spkiDer = x509.publicKey.export({ type: 'spki', format: 'der' });
  return crypto.createHash('sha256').update(spkiDer).digest('base64url');
}

function timingSafePinMatches(expectedPin: string, actualPin: string): boolean {
  const expectedBuf = NodeBuffer.from(normalizeSpkiBase64Url(expectedPin), 'utf8');
  const actualBuf = NodeBuffer.from(normalizeSpkiBase64Url(actualPin), 'utf8');
  if (expectedBuf.length === 0 || expectedBuf.length !== actualBuf.length) {
    return false;
  }
  return crypto.timingSafeEqual(expectedBuf, actualBuf);
}

/**
 * Establishes a TLS connection and validates the server certificate's
 * SubjectPublicKeyInfo (SPKI) SHA-256 fingerprint before any HTTP headers or
 * request payload bytes leave the client.
 */
function connectVerifiedTlsSocket(
  parsedUrl: URL,
  expectedSpkiSha256: string,
  timeoutMs: number,
): Promise<{ socket: tls.TLSSocket; peerSpkiSha256: string }> {
  return new Promise((resolve, reject) => {
    if (parsedUrl.protocol !== 'https:') {
      reject(new Error(`Pinned TLS requires an https:// URL, received ${parsedUrl.protocol}`));
      return;
    }

    const host = parsedUrl.hostname.replace(/^\[|\]$/g, '');
    const port = parsedUrl.port ? Number(parsedUrl.port) : 443;
    const isIpLiteral =
      /^\d{1,3}(\.\d{1,3}){3}$/.test(host) || host.includes(':');

    let settled = false;
    const finishError = (err: Error, sock?: tls.TLSSocket): void => {
      if (settled) {
        return;
      }
      settled = true;
      if (sock && !sock.destroyed) {
        sock.destroy();
      }
      reject(err);
    };

    const tlsSocket = tls.connect({
      host,
      port,
      servername: isIpLiteral ? undefined : host,
      rejectUnauthorized: false,
      ALPNProtocols: ['http/1.1'],
    });

    const timer = setTimeout(() => {
      finishError(new Error(`TLS handshake timed out after ${timeoutMs}ms`), tlsSocket);
    }, timeoutMs);

    tlsSocket.once('error', (err) => {
      clearTimeout(timer);
      finishError(err instanceof Error ? err : new Error(String(err)), tlsSocket);
    });

    tlsSocket.once('secureConnect', () => {
      clearTimeout(timer);
      if (settled) {
        return;
      }
      try {
        const peerX509 = tlsSocket.getPeerX509Certificate();
        if (!peerX509) {
          finishError(
            new TlsPinMismatchError(
              'TLS_PIN_MISMATCH: Server did not present an X.509 certificate',
              expectedSpkiSha256,
              '',
            ),
            tlsSocket,
          );
          return;
        }

        const spkiDer = peerX509.publicKey.export({ type: 'spki', format: 'der' });
        const actualPin = crypto.createHash('sha256').update(spkiDer).digest('base64url');
        if (!timingSafePinMatches(expectedSpkiSha256, actualPin)) {
          finishError(
            new TlsPinMismatchError(
              `TLS_PIN_MISMATCH: Certificate SPKI SHA-256 ${actualPin} did not match pinned ${expectedSpkiSha256}`,
              expectedSpkiSha256,
              actualPin,
            ),
            tlsSocket,
          );
          return;
        }

        tlsSocket.pause();
        settled = true;
        resolve({ socket: tlsSocket, peerSpkiSha256: actualPin });
      } catch (err) {
        finishError(err instanceof Error ? err : new Error(String(err)), tlsSocket);
      }
    });
  });
}

export async function nodePinnedRequest(
  options: PinnedHttpRequestOptions,
): Promise<PinnedHttpResponse> {
  const parsedUrl = new URL(options.url);
  const timeoutMs = options.timeoutMs ?? 15_000;
  const expectedPin = normalizeSpkiBase64Url(options.pinnedSpkiSha256);
  if (!expectedPin) {
    throw new TlsPinMismatchError('TLS_PIN_MISMATCH: Empty expected SPKI pin', '', '');
  }

  const { socket, peerSpkiSha256 } = await connectVerifiedTlsSocket(
    parsedUrl,
    expectedPin,
    timeoutMs,
  );

  const bodyBuffer =
    options.bodyBytes !== undefined
      ? NodeBuffer.from(options.bodyBytes)
      : options.bodyText !== undefined
        ? NodeBuffer.from(options.bodyText, 'utf8')
        : undefined;

  const headers: Record<string, string> = {
    Connection: 'close',
    ...(options.headers ?? {}),
  };
  if (bodyBuffer !== undefined && headers['Content-Length'] === undefined) {
    headers['Content-Length'] = String(bodyBuffer.byteLength);
  }

  return new Promise<PinnedHttpResponse>((resolve, reject) => {
    let settledReq = false;
    const rejectOnce = (err: Error): void => {
      if (settledReq) return;
      settledReq = true;
      if (!socket.destroyed) {
        socket.destroy();
      }
      reject(err);
    };
    socket.on('error', (err) => {
      rejectOnce(err instanceof Error ? err : new Error(String(err)));
    });

    const req = http.request(
      {
        host: parsedUrl.hostname,
        port: parsedUrl.port ? Number(parsedUrl.port) : 443,
        path: `${parsedUrl.pathname}${parsedUrl.search}`,
        method: options.method,
        headers,
        createConnection: () => {
          socket.resume();
          return socket;
        },
      },
      (res) => {
        const chunks: NodeBuffer[] = [];
        res.on('data', (chunk: NodeBuffer) => {
          chunks.push(NodeBuffer.isBuffer(chunk) ? chunk : NodeBuffer.from(chunk));
        });
        res.on('aborted', () => {
          rejectOnce(new Error('HTTP response aborted mid-stream'));
        });
        res.on('close', () => {
          if (!settledReq && !res.complete) {
            rejectOnce(new Error('Connection closed before HTTP response body completed'));
          }
        });
        res.on('end', () => {
          if (settledReq) return;
          if (!res.complete) {
            rejectOnce(new Error('Incomplete HTTP response body'));
            return;
          }
          settledReq = true;
          const full = NodeBuffer.concat(chunks);
          const normalizedHeaders: Record<string, string> = {};
          for (const [key, val] of Object.entries(res.headers)) {
            if (Array.isArray(val)) {
              normalizedHeaders[key.toLowerCase()] = val.join(', ');
            } else if (typeof val === 'string') {
              normalizedHeaders[key.toLowerCase()] = val;
            }
          }
          resolve({
            status: res.statusCode ?? 0,
            headers: normalizedHeaders,
            bodyText: full.toString('utf8'),
            bodyBytes: new Uint8Array(full),
            peerSpkiSha256,
          });
        });
        res.on('error', (err) => {
          rejectOnce(err instanceof Error ? err : new Error(String(err)));
        });
      },
    );

    req.setTimeout(timeoutMs, () => {
      rejectOnce(new Error(`Pinned HTTP request timed out after ${timeoutMs}ms`));
      req.destroy();
    });
    req.on('error', (err) => {
      rejectOnce(err instanceof Error ? err : new Error(String(err)));
    });

    if (bodyBuffer !== undefined) {
      req.write(bodyBuffer);
    }
    req.end();
  });
}

export function resolveLocalPathFromUri(uriOrPath: string): string {
  if (uriOrPath.startsWith('file://')) {
    const sanitized = uriOrPath.replace(/#/g, '%23').replace(/\?/g, '%3F');
    try {
      return fileURLToPath(sanitized);
    } catch {
      const stripped = uriOrPath.replace(/^file:\/\//, '');
      try {
        return decodeURIComponent(stripped);
      } catch {
        return stripped;
      }
    }
  }
  return uriOrPath;
}

export async function nodeUploadChunkPinned(
  options: PinnedChunkUploadOptions,
): Promise<PinnedHttpResponse> {
  let payload: Uint8Array;
  if (options.chunkBytes) {
    payload = options.chunkBytes;
  } else if (options.fileUri) {
    const filePath = resolveLocalPathFromUri(options.fileUri);
    const offset = options.offsetBytes ?? 0;
    const fd = fs.openSync(filePath, 'r');
    try {
      const stat = fs.fstatSync(fd);
      const length = options.lengthBytes ?? Math.max(0, stat.size - offset);
      const buf = NodeBuffer.alloc(length);
      const bytesRead = fs.readSync(fd, buf, 0, length, offset);
      payload = new Uint8Array(buf.subarray(0, bytesRead));
    } finally {
      fs.closeSync(fd);
    }
  } else {
    throw new Error('uploadChunkPinned requires either chunkBytes or fileUri');
  }

  const computedHash = crypto.createHash('sha256').update(payload).digest('hex');
  if (computedHash.toLowerCase() !== options.expectedChunkSha256Hex.toLowerCase()) {
    throw new Error(
      `Local chunk SHA-256 mismatch: expected ${options.expectedChunkSha256Hex}, computed ${computedHash}`,
    );
  }

  return nodePinnedRequest({
    url: options.url,
    method: 'PUT',
    pinnedSpkiSha256: options.pinnedSpkiSha256,
    headers: {
      ...options.headers,
      'Content-Type': 'application/octet-stream',
      'X-Chunk-Sha256': options.expectedChunkSha256Hex,
    },
    bodyBytes: payload,
    timeoutMs: options.timeoutMs ?? 60_000,
  });
}

export async function nodeDownloadRangePinned(
  options: PinnedRangeDownloadOptions,
): Promise<PinnedRangeDownloadResult> {
  const headers: Record<string, string> = { ...options.headers };
  if (options.startByte !== undefined) {
    const endPart = options.endByte !== undefined ? String(options.endByte) : '';
    headers.Range = `bytes=${options.startByte}-${endPart}`;
  }

  const response = await nodePinnedRequest({
    url: options.url,
    method: 'GET',
    pinnedSpkiSha256: options.pinnedSpkiSha256,
    headers,
    timeoutMs: options.timeoutMs ?? 60_000,
  });

  const sha256Hex = crypto.createHash('sha256').update(response.bodyBytes).digest('hex');
  const byteLength = response.bodyBytes.byteLength;

  if (options.destinationUri && (response.status === 200 || response.status === 206)) {
    const targetPath = resolveLocalPathFromUri(options.destinationUri);
    const parentDir = targetPath.replace(/[/\\][^/\\]+$/, '');
    if (parentDir && parentDir !== targetPath) {
      fs.mkdirSync(parentDir, { recursive: true });
    }
    const writeOffset =
      response.status === 206 && options.startByte !== undefined && options.startByte > 0
        ? options.startByte
        : 0;
    const openMode = writeOffset > 0 && fs.existsSync(targetPath) ? 'r+' : 'w';
    const fd = fs.openSync(targetPath, openMode);
    try {
      fs.ftruncateSync(fd, writeOffset);
      const rawBuf = NodeBuffer.from(
        response.bodyBytes.buffer,
        response.bodyBytes.byteOffset,
        response.bodyBytes.byteLength,
      );
      fs.writeSync(fd, rawBuf, 0, rawBuf.byteLength, writeOffset);
    } finally {
      fs.closeSync(fd);
    }
    return {
      status: response.status,
      headers: response.headers,
      bytes: new Uint8Array(0),
      byteLength,
      sha256Hex,
      peerSpkiSha256: response.peerSpkiSha256,
    };
  }

  return {
    status: response.status,
    headers: response.headers,
    bytes: response.bodyBytes,
    byteLength,
    sha256Hex,
    peerSpkiSha256: response.peerSpkiSha256,
  };
}
