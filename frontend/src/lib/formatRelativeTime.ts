const UNITS: { unit: Intl.RelativeTimeFormatUnit; ms: number }[] = [
  { unit: "year", ms: 1000 * 60 * 60 * 24 * 365 },
  { unit: "month", ms: 1000 * 60 * 60 * 24 * 30 },
  { unit: "week", ms: 1000 * 60 * 60 * 24 * 7 },
  { unit: "day", ms: 1000 * 60 * 60 * 24 },
  { unit: "hour", ms: 1000 * 60 * 60 },
  { unit: "minute", ms: 1000 * 60 },
  { unit: "second", ms: 1000 },
];

let rtf: Intl.RelativeTimeFormat | null = null;

function getRtf(): Intl.RelativeTimeFormat {
  if (!rtf) {
    rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  }
  return rtf;
}

/** ISO timestamp → "2 min ago" style string. */
export function formatRelativeTime(iso: string): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return iso;
  const now = Date.now();
  const diff = then - now;
  const abs = Math.abs(diff);
  for (const { unit, ms } of UNITS) {
    if (abs >= ms) {
      return getRtf().format(Math.round(diff / ms), unit);
    }
  }
  return getRtf().format(Math.round(diff / 1000), "second");
}
