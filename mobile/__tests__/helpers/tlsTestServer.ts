import { execFileSync } from 'node:child_process';
import * as fs from 'node:fs';
import * as http from 'node:http';
import * as https from 'node:https';
import type { AddressInfo } from 'node:net';
import * as os from 'node:os';
import * as path from 'node:path';
import { computeX509SpkiSha256Base64Url } from '../../modules/ally-tls/src/nodePinnedHttps';

export interface EphemeralTlsCert {
  keyPem: string;
  certPem: string;
  spkiSha256: string;
  cleanup: () => void;
}

export function generateEphemeralSelfSignedCert(commonName = '127.0.0.1'): EphemeralTlsCert {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ally_tls_test_'));
  const keyPath = path.join(tmpDir, 'key.pem');
  const certPath = path.join(tmpDir, 'cert.pem');

  execFileSync(
    'openssl',
    [
      'req',
      '-x509',
      '-newkey',
      'ec',
      '-pkeyopt',
      'ec_paramgen_curve:prime256v1',
      '-nodes',
      '-keyout',
      keyPath,
      '-out',
      certPath,
      '-days',
      '1',
      '-subj',
      `/CN=${commonName}`,
    ],
    { stdio: 'pipe' },
  );

  const keyPem = fs.readFileSync(keyPath, 'utf8');
  const certPem = fs.readFileSync(certPath, 'utf8');
  const spkiSha256 = computeX509SpkiSha256Base64Url(certPem);

  return {
    keyPem,
    certPem,
    spkiSha256,
    cleanup: () => {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    },
  };
}

export interface RunningTestHttpsServer {
  url: string;
  port: number;
  spkiSha256: string;
  server: https.Server;
  close: () => Promise<void>;
}

export async function startLocalPinnedTlsServer(
  cert: EphemeralTlsCert,
  handler: (req: http.IncomingMessage, res: http.ServerResponse) => void,
): Promise<RunningTestHttpsServer> {
  const sockets = new Set<import('node:stream').Duplex>();
  const server = https.createServer(
    {
      key: cert.keyPem,
      cert: cert.certPem,
    },
    handler,
  );

  server.on('connection', (sock) => {
    sockets.add(sock);
    sock.on('close', () => sockets.delete(sock));
  });

  await new Promise<void>((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => resolve());
  });

  const addr = server.address() as AddressInfo;
  const port = addr.port;

  return {
    url: `https://127.0.0.1:${port}`,
    port,
    spkiSha256: cert.spkiSha256,
    server,
    close: () =>
      new Promise<void>((resolve) => {
        for (const sock of sockets) {
          sock.destroy();
        }
        server.close(() => resolve());
      }),
  };
}
