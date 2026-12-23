import * as http from 'node:http';
import {
  createDemoBrowsableRoots,
  createDemoDoctorReport,
  createDemoGames,
  createDemoModsGames,
  createDemoOverview,
  createDemoPresets,
  createDemoSaveSnapshots,
  createDemoStreamingStatus,
} from '../src/api/demoFixtures';
import { completeQrPairingHandshake } from '../src/api/client';
import { parsePairingQrUri } from '../src/security/ed25519Auth';
import { loadDeviceCredentials } from '../src/security/keychain';
import { useCompanionStore } from '../src/store/companionStore';
import { __resetSecureStoreMock } from './mocks/expoSecureStoreMock';
import {
  generateEphemeralSelfSignedCert,
  startLocalPinnedTlsServer,
  type EphemeralTlsCert,
  type RunningTestHttpsServer,
} from './helpers/tlsTestServer';

describe('useCompanionStore pairing persistence, parallel refresh resilience, and device removal', () => {
  const DEVICE_ID = 'store-handheld-uuid-01';
  const PAIRING_TOKEN = 'store_single_use_pairing_token_998877';
  let cert: EphemeralTlsCert;
  let server: RunningTestHttpsServer;

  beforeAll(async () => {
    cert = generateEphemeralSelfSignedCert('127.0.0.1');
    server = await startLocalPinnedTlsServer(cert, (req: http.IncomingMessage, res: http.ServerResponse) => {
      const url = req.url ?? '/';
      const method = req.method ?? 'GET';
      const sendJson = (code: number, obj: unknown): void => {
        res.writeHead(code, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(obj));
      };

      if (url === '/api/v1/ping' && method === 'GET') {
        sendJson(200, {
          protocol_version: 1,
          device_id: DEVICE_ID,
          device_name: 'ROG Ally X',
          role: 'handheld',
          pair_active: true,
          server_time_ms: Date.now(),
        });
        return;
      }
      if (url === '/api/v1/pair/complete' && method === 'POST') {
        sendJson(200, {
          client_id: 'mob_store_client_1',
          device_id: DEVICE_ID,
          device_name: 'ROG Ally X',
          role: 'handheld',
          endpoints: [{ kind: 'direct_lan', url: server.url }],
        });
        return;
      }
      if (url === '/api/v1/overview') {
        sendJson(200, createDemoOverview());
        return;
      }
      if (url === '/api/v1/storage/games') {
        sendJson(200, { games: createDemoGames() });
        return;
      }
      if (url === '/api/v1/saves/snapshots') {
        const baseSnaps = createDemoSaveSnapshots();
        sendJson(200, {
          snapshots: [
            {
              ...baseSnaps[0],
              engine: 'emudeck_zip',
            },
            {
              ...baseSnaps[1],
              engine: 'ludusavi',
            },
          ],
        });
        return;
      }
      if (url === '/api/v1/mods/games') {
        sendJson(200, createDemoModsGames());
        return;
      }
      if (url === '/api/v1/presets') {
        sendJson(200, createDemoPresets());
        return;
      }
      if (url === '/api/v1/streaming') {
        sendJson(200, createDemoStreamingStatus());
        return;
      }
      if (url === '/api/v1/health/doctor' || url === '/api/v1/doctor') {
        sendJson(200, createDemoDoctorReport());
        return;
      }
      if (url === '/api/v1/files/roots') {
        sendJson(200, { roots: createDemoBrowsableRoots() });
        return;
      }
      if (url === '/api/v1/devices') {
        // Include non-standard platform strings ('ipados' and 'cli') to verify PairedClientSchema resilience
        sendJson(200, {
          devices: [
            {
              client_id: 'mob_store_client_1',
              client_name: 'Paired iPad',
              platform: 'ipados',
              paired_at: '2026-12-22T02:00:00-06:00',
              last_seen_at: '2026-12-22T02:05:00-06:00',
              is_self: true,
            },
            {
              client_id: 'cli_verifier_2',
              client_name: 'Local Verifier',
              platform: 'cli',
              paired_at: '2026-12-22T02:01:00-06:00',
              last_seen_at: '2026-12-22T02:05:00-06:00',
              is_self: false,
            },
          ],
        });
        return;
      }
      sendJson(404, { error: { code: 'NOT_FOUND', message: url, recoverable: false } });
    });
  });

  afterAll(async () => {
    await server.close();
    cert.cleanup();
  });

  beforeEach(() => {
    __resetSecureStoreMock();
    useCompanionStore.setState({
      isDemoMode: false,
      profiles: [],
      activeDeviceId: null,
      connectionState: 'HANDHELD_ASLEEP',
      activeCredentials: null,
      snapshotsByDevice: {},
      lastError: null,
    });
  });

  it('persists QR pairing, refreshes all snapshots even with non-standard PairedClient.platform values, and cleans up on removeDeviceProfile', async () => {
    const qrUri = `allypair://v1?id=${DEVICE_ID}&role=handheld&name=ROG%20Ally%20X&spki=${cert.spkiSha256}&tok=${PAIRING_TOKEN}&ep=${encodeURIComponent(server.url)}`;
    const paired = await completeQrPairingHandshake({
      qr: parsePairingQrUri(qrUri),
      clientName: 'Store Test Tablet',
      platform: 'ios',
    });

    await useCompanionStore.getState().registerPairedDevice(
      {
        deviceId: paired.response.device_id,
        deviceName: paired.response.device_name,
        role: paired.response.role,
        endpoints: paired.endpoints,
        lastSyncedAtMs: null,
      },
      paired.credentials,
    );

    expect(useCompanionStore.getState().activeDeviceId).toBe(DEVICE_ID);
    expect(useCompanionStore.getState().profiles).toHaveLength(1);
    const storedCreds = await loadDeviceCredentials(DEVICE_ID);
    expect(storedCreds?.clientId).toBe('mob_store_client_1');

    await useCompanionStore.getState().probeAndRefreshAll();
    const afterRefresh = useCompanionStore.getState();
    expect(afterRefresh.lastError).toBeNull();
    expect(afterRefresh.connectionState).toBe('ONLINE_DIRECT_LAN');

    const snaps = afterRefresh.getActiveSnapshots();
    expect(snaps.overview?.hardware.friendly_name).toContain('ROG Ally');
    expect(snaps.pairedClients).toHaveLength(2);
    expect(snaps.pairedClients?.[0].platform).toBe('ios');
    expect(snaps.pairedClients?.[1].platform).toBe('mobile');
    expect(snaps.saveSnapshots?.[0].engine).toBe('emudeck_zip');
    expect(snaps.saveSnapshots?.[1].engine).toBe('ludusavi');
    expect(createDemoBrowsableRoots().find((r) => r.id === 'screenshots')?.writable).toBe(true);

    await useCompanionStore.getState().removeDeviceProfile(DEVICE_ID);
    const afterRemove = useCompanionStore.getState();
    expect(afterRemove.profiles).toHaveLength(0);
    expect(afterRemove.activeDeviceId).toBeNull();
    expect(afterRemove.connectionState).toBe('HANDHELD_ASLEEP');
    expect(await loadDeviceCredentials(DEVICE_ID)).toBeNull();
  });
});
