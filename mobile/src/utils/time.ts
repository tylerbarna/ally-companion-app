/**
 * Formats epoch milliseconds or ISO timestamps in the device's local timezone
 * with timezone abbreviation or UTC offset. Never emits bare UTC strings.
 */
export function formatLocalTimestamp(input: number | string | Date): string {
  const date = input instanceof Date ? input : new Date(input);
  if (Number.isNaN(date.getTime())) {
    return 'Unknown time';
  }

  try {
    const formatter = new Intl.DateTimeFormat(undefined, {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
      timeZoneName: 'short',
    });
    return formatter.format(date);
  } catch {
    const offsetMinutes = -date.getTimezoneOffset();
    const sign = offsetMinutes >= 0 ? '+' : '-';
    const abs = Math.abs(offsetMinutes);
    const hh = String(Math.floor(abs / 60)).padStart(2, '0');
    const mm = String(abs % 60).padStart(2, '0');
    const pad = (n: number): string => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())} UTC${sign}${hh}:${mm}`;
  }
}

export function formatRelativeAge(epochMs: number | null | undefined, nowMs = Date.now()): string {
  if (!epochMs || epochMs <= 0) {
    return 'never';
  }
  const deltaSec = Math.max(0, Math.floor((nowMs - epochMs) / 1000));
  if (deltaSec < 60) {
    return 'just now';
  }
  const deltaMin = Math.floor(deltaSec / 60);
  if (deltaMin < 60) {
    return `${deltaMin}m ago`;
  }
  const deltaHr = Math.floor(deltaMin / 60);
  if (deltaHr < 24) {
    return `${deltaHr}h ago`;
  }
  const deltaDays = Math.floor(deltaHr / 24);
  return `${deltaDays}d ago`;
}

export function formatGiB(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return '0.00 GiB';
  }
  return `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
}

export function formatMiB(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return '0.0 MiB';
  }
  return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
}
