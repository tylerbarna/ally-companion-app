import * as nodeCrypto from 'node:crypto';

export function getRandomBytes(byteCount: number): Uint8Array {
  return new Uint8Array(nodeCrypto.randomBytes(byteCount));
}
