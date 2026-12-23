import { AllyTls, TlsPinMismatchError, type AllyTlsTransport } from 'ally-tls';
import { PingResponseSchema, type EndpointCandidate } from './schemas';

export type ConnectionState =
  | 'ONLINE_DIRECT_LAN'
  | 'ONLINE_DIRECT_TAILSCALE'
  | 'ONLINE_VIA_BRIDGE'
  | 'HANDHELD_ASLEEP'
  | 'NETWORK_UNAVAILABLE'
  | 'PREVIEW_DEMO';

export interface EndpointTimeoutsConfig {
  /** Spec Section 3 probe window for direct home Wi-Fi LAN endpoints (default 1200 ms). */
  directLanMs: number;
  /** Spec Section 3 probe window for direct Tailscale endpoints (default 2500 ms). */
  directTailscaleMs: number;
  /** Spec Section 3 probe window for PC Bridge endpoints (default 1800 ms). */
  pcBridgeMs: number;
  /** Spec Section 3 mDNS browse window for `_ally-companion._tcp.local.` (default 1500 ms). */
  mdnsBrowseMs: number;
}

export const DEFAULT_ENDPOINT_TIMEOUTS: EndpointTimeoutsConfig = {
  directLanMs: 1200,
  directTailscaleMs: 2500,
  pcBridgeMs: 1800,
  mdnsBrowseMs: 1500,
};

export interface PairedEndpointConfig extends EndpointCandidate {
  spkiSha256: string;
  expectedDeviceId: string;
}

export interface ResolvedEndpointResult {
  state: ConnectionState;
  activeEndpoint: PairedEndpointConfig | null;
  latencyMs: number | null;
  serverTimeMs: number | null;
  pinMismatchWarning?: string;
  checkedAtMs: number;
}

export interface MdnsDiscoveredService {
  host: string;
  port: number;
  deviceId: string;
  role: 'handheld' | 'bridge';
  fpPrefix?: string;
}

export type MdnsBrowserFn = (timeoutMs: number) => Promise<MdnsDiscoveredService[]>;

const PRIORITY_ORDER: Record<EndpointCandidate['kind'], number> = {
  direct_lan: 0,
  direct_tailscale: 1,
  pc_bridge: 2,
};

export function classifyEndpointUrl(url: string, role: 'handheld' | 'bridge'): EndpointCandidate['kind'] {
  if (role === 'bridge') {
    return 'pc_bridge';
  }
  try {
    const parsed = new URL(url);
    const host = parsed.hostname.toLowerCase().replace(/^\[|\]$/g, '');
    if (
      host.endsWith('.ts.net') ||
      host.startsWith('fd7a:115c:a1e0:') ||
      isTailscaleCgnatIpv4(host)
    ) {
      return 'direct_tailscale';
    }
  } catch {
    // Fall through to direct_lan
  }
  return 'direct_lan';
}

function isTailscaleCgnatIpv4(host: string): boolean {
  const parts = host.split('.');
  if (parts.length !== 4) {
    return false;
  }
  const nums = parts.map((p) => Number(p));
  if (nums.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) {
    return false;
  }
  // RFC 6598 100.64.0.0/10
  return nums[0] === 100 && nums[1] >= 64 && nums[1] <= 127;
}

export interface EndpointResolverOptions {
  tls?: AllyTlsTransport;
  timeouts?: Partial<EndpointTimeoutsConfig>;
  mdnsBrowse?: MdnsBrowserFn;
  isNetworkConnected?: () => Promise<boolean>;
  onEndpointSwitched?: (
    previous: PairedEndpointConfig | null,
    next: PairedEndpointConfig,
  ) => void;
}

/**
 * Probes candidate endpoints concurrently over SPKI-pinned TLS, enforcing
 * `direct_lan > direct_tailscale > pc_bridge` priority, `device_id` identity
 * verification, active-transfer hysteresis, and graceful `HANDHELD_ASLEEP` fallback.
 */
export class EndpointResolver {
  private readonly tls: AllyTlsTransport;
  private readonly timeouts: EndpointTimeoutsConfig;
  private readonly mdnsBrowse?: MdnsBrowserFn;
  private readonly isNetworkConnected?: () => Promise<boolean>;
  private readonly onEndpointSwitched?: (
    previous: PairedEndpointConfig | null,
    next: PairedEndpointConfig,
  ) => void;

  private currentEndpoint: PairedEndpointConfig | null = null;
  private activeTransferCount = 0;

  constructor(options: EndpointResolverOptions = {}) {
    this.tls = options.tls ?? AllyTls;
    this.timeouts = { ...DEFAULT_ENDPOINT_TIMEOUTS, ...(options.timeouts ?? {}) };
    this.mdnsBrowse = options.mdnsBrowse;
    this.isNetworkConnected = options.isNetworkConnected;
    this.onEndpointSwitched = options.onEndpointSwitched;
  }

  public beginTransfer(): void {
    this.activeTransferCount += 1;
  }

  public endTransfer(): void {
    this.activeTransferCount = Math.max(0, this.activeTransferCount - 1);
  }

  public get hasActiveTransfer(): boolean {
    return this.activeTransferCount > 0;
  }

  public getActiveEndpoint(): PairedEndpointConfig | null {
    return this.currentEndpoint;
  }

  public clearActiveEndpoint(): void {
    this.currentEndpoint = null;
  }

  private timeoutForKind(kind: EndpointCandidate['kind']): number {
    switch (kind) {
      case 'direct_lan':
        return this.timeouts.directLanMs;
      case 'direct_tailscale':
        return this.timeouts.directTailscaleMs;
      case 'pc_bridge':
        return this.timeouts.pcBridgeMs;
    }
  }

  private stateForKind(kind: EndpointCandidate['kind']): ConnectionState {
    switch (kind) {
      case 'direct_lan':
        return 'ONLINE_DIRECT_LAN';
      case 'direct_tailscale':
        return 'ONLINE_DIRECT_TAILSCALE';
      case 'pc_bridge':
        return 'ONLINE_VIA_BRIDGE';
    }
  }

  private async probeSingleCandidate(candidate: PairedEndpointConfig): Promise<{
    candidate: PairedEndpointConfig;
    ok: boolean;
    handheldReachable: boolean;
    latencyMs: number;
    serverTimeMs: number | null;
    pinMismatchError?: string;
  }> {
    const startMs = Date.now();
    const cleanBase = candidate.url.replace(/\/+$/, '');
    const pingPath =
      candidate.kind === 'pc_bridge' && candidate.handheld_id
        ? `/api/v1/h/${encodeURIComponent(candidate.handheld_id)}/ping`
        : '/api/v1/ping';
    const pingUrl = `${cleanBase}${pingPath}`;
    try {
      const resp = await this.tls.pinnedRequest({
        url: pingUrl,
        method: 'GET',
        pinnedSpkiSha256: candidate.spkiSha256,
        timeoutMs: this.timeoutForKind(candidate.kind),
      });
      const latencyMs = Math.max(1, Date.now() - startMs);
      if (resp.status !== 200) {
        return {
          candidate,
          ok: false,
          handheldReachable: false,
          latencyMs,
          serverTimeMs: null,
        };
      }

      const parsedJson: unknown = JSON.parse(resp.bodyText);
      const ping = PingResponseSchema.safeParse(parsedJson);
      if (!ping.success) {
        return {
          candidate,
          ok: false,
          handheldReachable: false,
          latencyMs,
          serverTimeMs: null,
        };
      }

      if (ping.data.device_id !== candidate.expectedDeviceId) {
        return {
          candidate,
          ok: false,
          handheldReachable: false,
          latencyMs,
          serverTimeMs: null,
          pinMismatchError: `Endpoint returned unexpected device_id ${ping.data.device_id}`,
        };
      }

      const handheldReachable =
        ping.data.role === 'bridge' ? (ping.data.handheld_reachable ?? true) : true;

      return {
        candidate,
        ok: handheldReachable,
        handheldReachable,
        latencyMs,
        serverTimeMs: ping.data.server_time_ms,
      };
    } catch (err) {
      const latencyMs = Math.max(1, Date.now() - startMs);
      if (err instanceof TlsPinMismatchError) {
        return {
          candidate,
          ok: false,
          handheldReachable: false,
          latencyMs,
          serverTimeMs: null,
          pinMismatchError: err.message,
        };
      }
      return {
        candidate,
        ok: false,
        handheldReachable: false,
        latencyMs,
        serverTimeMs: null,
      };
    }
  }

  public async resolve(
    candidates: PairedEndpointConfig[],
    options: { forceFailoverFromCurrent?: boolean } = {},
  ): Promise<ResolvedEndpointResult> {
    const now = Date.now();
    if (this.isNetworkConnected) {
      const online = await this.isNetworkConnected();
      if (!online) {
        this.currentEndpoint = null;
        return {
          state: 'NETWORK_UNAVAILABLE',
          activeEndpoint: null,
          latencyMs: null,
          serverTimeMs: null,
          checkedAtMs: now,
        };
      }
    }

    // Active-transfer hysteresis: stay pinned to the current healthy route during an upload/download
    if (
      this.hasActiveTransfer &&
      this.currentEndpoint &&
      !options.forceFailoverFromCurrent
    ) {
      const activeCheck = await this.probeSingleCandidate(this.currentEndpoint);
      if (activeCheck.ok) {
        return {
          state: this.stateForKind(this.currentEndpoint.kind),
          activeEndpoint: this.currentEndpoint,
          latencyMs: activeCheck.latencyMs,
          serverTimeMs: activeCheck.serverTimeMs,
          checkedAtMs: Date.now(),
        };
      }
    }

    let mergedCandidates = [...candidates];
    if (this.mdnsBrowse && candidates.length > 0) {
      try {
        const discovered = await this.mdnsBrowse(this.timeouts.mdnsBrowseMs);
        for (const svc of discovered) {
          const matching = candidates.find((c) => c.expectedDeviceId === svc.deviceId);
          if (matching) {
            const hostPart = svc.host.includes(':') && !svc.host.startsWith('[')
              ? `[${svc.host}]`
              : svc.host;
            const mdnsUrl = `https://${hostPart}:${svc.port}`;
            if (!mergedCandidates.some((c) => c.url === mdnsUrl)) {
              mergedCandidates.unshift({
                kind: svc.role === 'bridge' ? 'pc_bridge' : 'direct_lan',
                url: mdnsUrl,
                spkiSha256: matching.spkiSha256,
                expectedDeviceId: matching.expectedDeviceId,
                handheld_id: matching.handheld_id,
              });
            }
          }
        }
      } catch {
        // Ignore mDNS browse errors and probe stored endpoints directly
      }
    }

    const failedUrl =
      options.forceFailoverFromCurrent && this.currentEndpoint
        ? this.currentEndpoint.url
        : null;
    if (failedUrl) {
      mergedCandidates = [
        ...mergedCandidates.filter((c) => c.url !== failedUrl),
        ...mergedCandidates.filter((c) => c.url === failedUrl),
      ];
    }

    const probeResults = await Promise.all(
      mergedCandidates.map((candidate) => this.probeSingleCandidate(candidate)),
    );

    const pinWarnings = probeResults
      .map((r) => r.pinMismatchError)
      .filter((msg): msg is string => Boolean(msg));

    const healthy = probeResults
      .filter((r) => r.ok)
      .sort((a, b) => {
        if (failedUrl) {
          const aFailed = a.candidate.url === failedUrl ? 1 : 0;
          const bFailed = b.candidate.url === failedUrl ? 1 : 0;
          if (aFailed !== bFailed) {
            return aFailed - bFailed;
          }
        }
        const prioDiff = PRIORITY_ORDER[a.candidate.kind] - PRIORITY_ORDER[b.candidate.kind];
        if (prioDiff !== 0) {
          return prioDiff;
        }
        return a.latencyMs - b.latencyMs;
      });

    if (healthy.length > 0) {
      const winner = healthy[0];
      const previous = this.currentEndpoint;
      this.currentEndpoint = winner.candidate;
      if (previous?.url !== winner.candidate.url && this.onEndpointSwitched) {
        this.onEndpointSwitched(previous, winner.candidate);
      }
      return {
        state: this.stateForKind(winner.candidate.kind),
        activeEndpoint: winner.candidate,
        latencyMs: winner.latencyMs,
        serverTimeMs: winner.serverTimeMs,
        pinMismatchWarning: pinWarnings[0],
        checkedAtMs: Date.now(),
      };
    }

    this.currentEndpoint = null;
    return {
      state: 'HANDHELD_ASLEEP',
      activeEndpoint: null,
      latencyMs: null,
      serverTimeMs: null,
      pinMismatchWarning: pinWarnings[0],
      checkedAtMs: Date.now(),
    };
  }
}
