import { Buffer as NodeBuffer } from 'node:buffer';
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';

function resolveMockFileUri(fileUri: string): string {
  if (fileUri.startsWith('file://')) {
    const sanitized = fileUri.replace(/#/g, '%23').replace(/\?/g, '%3F');
    try {
      return fileURLToPath(sanitized);
    } catch {
      const stripped = fileUri.replace(/^file:\/\//, '');
      try {
        return decodeURIComponent(stripped);
      } catch {
        return stripped;
      }
    }
  }
  return fileUri;
}

export const cacheDirectory = `file://${path.join(os.tmpdir(), 'ally_expo_cache')}/`;

export enum EncodingType {
  UTF8 = 'utf8',
  Base64 = 'base64',
}

let maxSliceReadBytesObserved = 0;

export function __resetFileSystemReadTelemetry(): void {
  maxSliceReadBytesObserved = 0;
}

export function __getMaxSliceReadBytesObserved(): number {
  return maxSliceReadBytesObserved;
}

export async function getInfoAsync(
  fileUri: string,
): Promise<{ exists: boolean; uri: string; size?: number; isDirectory?: boolean }> {
  const localPath = resolveMockFileUri(fileUri);
  try {
    const st = fs.statSync(localPath);
    return {
      exists: true,
      uri: fileUri,
      size: st.size,
      isDirectory: st.isDirectory(),
    };
  } catch {
    return { exists: false, uri: fileUri };
  }
}

export async function readAsStringAsync(
  fileUri: string,
  options?: { encoding?: EncodingType; position?: number; length?: number },
): Promise<string> {
  const localPath = resolveMockFileUri(fileUri);
  let buf: NodeBuffer;
  if (options?.position !== undefined || options?.length !== undefined) {
    const pos = Math.max(0, options?.position ?? 0);
    const fd = fs.openSync(localPath, 'r');
    try {
      const st = fs.fstatSync(fd);
      const reqLen =
        options?.length !== undefined
          ? Math.max(0, options.length)
          : Math.max(0, st.size - pos);
      buf = NodeBuffer.alloc(reqLen);
      const read = fs.readSync(fd, buf, 0, reqLen, pos);
      buf = buf.subarray(0, read);
    } finally {
      fs.closeSync(fd);
    }
  } else {
    buf = fs.readFileSync(localPath);
  }
  if (buf.byteLength > maxSliceReadBytesObserved) {
    maxSliceReadBytesObserved = buf.byteLength;
  }
  if (options?.encoding === EncodingType.Base64) {
    return buf.toString('base64');
  }
  return buf.toString('utf8');
}

export async function writeAsStringAsync(
  fileUri: string,
  contents: string,
  options?: { encoding?: EncodingType },
): Promise<void> {
  const localPath = resolveMockFileUri(fileUri);
  fs.mkdirSync(path.dirname(localPath), { recursive: true });
  if (options?.encoding === EncodingType.Base64) {
    fs.writeFileSync(localPath, NodeBuffer.from(contents, 'base64'));
  } else {
    fs.writeFileSync(localPath, contents, 'utf8');
  }
}
