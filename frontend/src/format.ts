const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function parts(iso: string) {
  const [y, m, d] = iso.split('-').map(Number);
  return { y, m: MONTHS[m - 1], d };
}

export const count = (n: number | null | undefined) => (n == null ? '—' : n.toLocaleString('en-US'));

export function longDate(iso: string) {
  const { y, m, d } = parts(iso);
  return `${d} ${m} ${y}`;
}

export function dateRange(start: string, end: string) {
  const a = parts(start);
  const b = parts(end);
  const left = a.y === b.y ? `${a.d} ${a.m}` : `${a.d} ${a.m} ${a.y}`;
  return `${left} – ${b.d} ${b.m} ${b.y}`;
}

export function shortWeek(start: string, end: string) {
  const a = parts(start);
  const b = parts(end);
  return a.m === b.m ? `${a.d}–${b.d} ${b.m}` : `${a.d} ${a.m}–${b.d} ${b.m}`;
}

export const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

export const errorMessage = (err: unknown) => (err instanceof Error ? err.message : String(err));
