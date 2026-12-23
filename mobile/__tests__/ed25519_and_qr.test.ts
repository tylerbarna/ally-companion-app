import {
  PairingQrValidationError,
  buildCanonicalAuthString,
  bytesToBase64Url,
  csprngBytes,
  deriveManualSetupCode,
  generateEd25519Keypair,
  parsePairingQrUri,
  sha256Hex,
  signCanonicalRequest,
  validateManualPairingCodeInput,
  verifyCanonicalRequestSignature,
} from '../src/security/ed25519Auth';

describe('Ed25519 canonical request signing & QR pairing validation', () => {
  it('formats the 5-line canonical string and verifies Ed25519 signatures cleanly', () => {
    const kp = generateEd25519Keypair();
    const body = JSON.stringify({ appid: '413150', dest_drive: 'D:', dry_run: true });
    const expectedBodySha = sha256Hex(body);
    const nonce = '0123456789abcdef0123456789abcdef';
    const ts = 1766360000123;

    const signed = signCanonicalRequest({
      method: 'post',
      rawPathAndQuery: '/api/v1/storage/move?trace=1',
      clientId: 'client-uuid-001',
      privateKeyHex: kp.privateKeyHex,
      body,
      timestampMs: ts,
      nonceHex: nonce,
    });

    expect(signed.canonicalString).toBe(
      `POST\n/api/v1/storage/move?trace=1\n1766360000123\n${nonce}\n${expectedBodySha}`,
    );
    expect(signed.headers['X-Ally-Client-Id']).toBe('client-uuid-001');
    expect(signed.headers['X-Ally-Timestamp']).toBe(String(ts));
    expect(signed.headers['X-Ally-Nonce']).toBe(nonce);

    expect(
      verifyCanonicalRequestSignature({
        method: 'POST',
        rawPathAndQuery: '/api/v1/storage/move?trace=1',
        timestampHeader: signed.headers['X-Ally-Timestamp'],
        nonceHeader: signed.headers['X-Ally-Nonce'],
        signatureBase64Url: signed.headers['X-Ally-Signature'],
        publicKeyBase64: kp.publicKeyBase64,
        body,
      }),
    ).toBe(true);

    // Rejects tampered HTTP method, query, timestamp, nonce, body, or wrong public key
    expect(
      verifyCanonicalRequestSignature({
        method: 'GET',
        rawPathAndQuery: '/api/v1/storage/move?trace=1',
        timestampHeader: signed.headers['X-Ally-Timestamp'],
        nonceHeader: signed.headers['X-Ally-Nonce'],
        signatureBase64Url: signed.headers['X-Ally-Signature'],
        publicKeyBase64: kp.publicKeyBase64,
        body,
      }),
    ).toBe(false);

    expect(
      verifyCanonicalRequestSignature({
        method: 'POST',
        rawPathAndQuery: '/api/v1/storage/move?trace=2',
        timestampHeader: signed.headers['X-Ally-Timestamp'],
        nonceHeader: signed.headers['X-Ally-Nonce'],
        signatureBase64Url: signed.headers['X-Ally-Signature'],
        publicKeyBase64: kp.publicKeyBase64,
        body,
      }),
    ).toBe(false);

    expect(
      verifyCanonicalRequestSignature({
        method: 'POST',
        rawPathAndQuery: '/api/v1/storage/move?trace=1',
        timestampHeader: String(ts + 1),
        nonceHeader: signed.headers['X-Ally-Nonce'],
        signatureBase64Url: signed.headers['X-Ally-Signature'],
        publicKeyBase64: kp.publicKeyBase64,
        body,
      }),
    ).toBe(false);

    expect(
      verifyCanonicalRequestSignature({
        method: 'POST',
        rawPathAndQuery: '/api/v1/storage/move?trace=1',
        timestampHeader: signed.headers['X-Ally-Timestamp'],
        nonceHeader: signed.headers['X-Ally-Nonce'],
        signatureBase64Url: signed.headers['X-Ally-Signature'],
        publicKeyBase64: kp.publicKeyBase64,
        body: `${body} `,
      }),
    ).toBe(false);

    const otherKeypair = generateEd25519Keypair();
    expect(
      verifyCanonicalRequestSignature({
        method: 'POST',
        rawPathAndQuery: '/api/v1/storage/move?trace=1',
        timestampHeader: signed.headers['X-Ally-Timestamp'],
        nonceHeader: signed.headers['X-Ally-Nonce'],
        signatureBase64Url: signed.headers['X-Ally-Signature'],
        publicKeyBase64: otherKeypair.publicKeyBase64,
        body,
      }),
    ).toBe(false);
  });

  it('uses empty-body SHA-256 digest when signing GET requests', () => {
    const emptySha = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855';
    expect(sha256Hex()).toBe(emptySha);
    const canonical = buildCanonicalAuthString({
      method: 'GET',
      rawPathAndQuery: '/api/v1/overview',
      timestampMs: 1700000000000,
      nonceHex: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
      bodySha256Hex: sha256Hex(),
    });
    expect(canonical.endsWith(`\n${emptySha}`)).toBe(true);
  });

  it('parses valid allypair://v1 QR URIs and rejects malformed or unencrypted endpoints', () => {
    const spki = bytesToBase64Url(csprngBytes(32));
    const token = bytesToBase64Url(csprngBytes(32));
    const uri = `allypair://v1?id=ally-rc72la-01&role=handheld&name=ROG%20Ally%20X&spki=${spki}&tok=${token}&ep=https://192.168.1.50:8766,https://100.64.0.10:8766`;

    const parsed = parsePairingQrUri(uri);
    expect(parsed.version).toBe(1);
    expect(parsed.deviceId).toBe('ally-rc72la-01');
    expect(parsed.role).toBe('handheld');
    expect(parsed.name).toBe('ROG Ally X');
    expect(parsed.spkiSha256).toBe(spki);
    expect(parsed.pairingToken).toBe(token);
    expect(parsed.shortCode).toMatch(/^[A-Z2-9]{4}-[A-Z2-9]{4}$/);
    expect(parsed.endpoints).toEqual([
      'https://192.168.1.50:8766',
      'https://100.64.0.10:8766',
    ]);

    // Reject plaintext http:// endpoint
    expect(() =>
      parsePairingQrUri(
        `allypair://v1?id=ally-01&role=handheld&name=Ally&spki=${spki}&tok=${token}&ep=http://192.168.1.50:8766`,
      ),
    ).toThrow(PairingQrValidationError);

    // Reject unsupported protocol version
    expect(() =>
      parsePairingQrUri(
        `allypair://v2?id=ally-01&role=handheld&name=Ally&spki=${spki}&tok=${token}&ep=https://192.168.1.50:8766`,
      ),
    ).toThrow(PairingQrValidationError);

    // Reject truncated SPKI fingerprint
    expect(() =>
      parsePairingQrUri(
        `allypair://v1?id=ally-01&role=handheld&name=Ally&spki=shortpin&tok=${token}&ep=https://192.168.1.50:8766`,
      ),
    ).toThrow(PairingQrValidationError);

    // Reject invalid role
    expect(() =>
      parsePairingQrUri(
        `allypair://v1?id=ally-01&role=cloud&name=Ally&spki=${spki}&tok=${token}&ep=https://192.168.1.50:8766`,
      ),
    ).toThrow(PairingQrValidationError);
  });

  it('validates 8-character manual setup code fallback inputs', () => {
    const spki = bytesToBase64Url(csprngBytes(32));
    const code = deriveManualSetupCode('sample_pairing_token_value_12345');
    expect(code).toMatch(/^[A-Z2-9]{4}-[A-Z2-9]{4}$/);

    const manual = validateManualPairingCodeInput({
      host: '192.168.1.50',
      port: 8766,
      setupCode: code.replace('-', '').toLowerCase(),
      spkiSha256: spki,
      role: 'handheld',
    });
    expect(manual.shortCode).toBe(code);
    expect(manual.endpoints).toEqual(['https://192.168.1.50:8766']);

    expect(() =>
      validateManualPairingCodeInput({
        host: '192.168.1.50',
        port: 70000,
        setupCode: code,
        spkiSha256: spki,
      }),
    ).toThrow(PairingQrValidationError);
  });
});
