/**
 * Phones always use the native AllyTls module. Metro picks this file over nodePinnedHttps.ts, which needs Node's
 * own TLS and exists only for the test suite.
 */
function unavailable(): never {
  throw new Error('Node TLS is not available on a phone.');
}

export const nodePinnedRequest = unavailable;
export const nodeUploadChunkPinned = unavailable;
export const nodeDownloadRangePinned = unavailable;
