/**
 * Relative-time formatting via Intl.RelativeTimeFormat (built-in to all modern
 * browsers; no dep). Used for credential validation timestamps.
 *
 * Falls back to an absolute date string once the delta exceeds ~30 days, since
 * "3 months ago" is less useful than the actual date at that range.
 */
const RTF = new Intl.RelativeTimeFormat('en', { numeric: 'auto' });

export function relativeTimeFromIso(iso: string, now: Date = new Date()): string {
  const then = new Date(iso);
  const diffMs = then.getTime() - now.getTime();
  const diffSec = Math.round(diffMs / 1000);

  if (Math.abs(diffSec) < 60) return RTF.format(diffSec, 'second');
  const diffMin = Math.round(diffSec / 60);
  if (Math.abs(diffMin) < 60) return RTF.format(diffMin, 'minute');
  const diffHr = Math.round(diffMin / 60);
  if (Math.abs(diffHr) < 24) return RTF.format(diffHr, 'hour');
  const diffDay = Math.round(diffHr / 24);
  if (Math.abs(diffDay) < 30) return RTF.format(diffDay, 'day');
  return new Date(iso).toLocaleDateString();
}
