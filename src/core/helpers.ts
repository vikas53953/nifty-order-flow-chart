const IST_OFFSET_MS = (5 * 60 + 30) * 60 * 1000;

function pad2(n: number): string {
  return n < 10 ? `0${n}` : String(n);
}

export function formatIstTime(utcMs: number): string {
  const d = new Date(utcMs + IST_OFFSET_MS);
  const hh = pad2(d.getUTCHours());
  const mm = pad2(d.getUTCMinutes());
  const ss = pad2(d.getUTCSeconds());
  return `${hh}:${mm}:${ss}`;
}

export function getIstBarStartUtcMs(
  utcMs: number,
  barDurationSeconds: number
): number {
  const barDurationMs = barDurationSeconds * 1000;
  const istMs = utcMs + IST_OFFSET_MS;
  return Math.floor(istMs / barDurationMs) * barDurationMs - IST_OFFSET_MS;
}

export function convertUnitsToLots(units: number, lotSizeUnits: number): number {
  if (lotSizeUnits <= 0) {
    throw new RangeError("lotSizeUnits must be greater than 0");
  }
  return units / lotSizeUnits;
}

export function formatNumber(n: number): string {
  return n.toLocaleString("en-US");
}
