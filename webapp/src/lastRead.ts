const DAY_MS = 24 * 3600 * 1000;

/** By the days of the calendar here: "today", "yesterday", "18 December". */
export function lastReadText(moment: number | null, now = Date.now()): string {
  if (moment === null) return "not started";
  const date = new Date(moment);
  const today = new Date(now);
  // Rounded, because a day is 23 or 25 hours long when the clock changes.
  const days = Math.round((midnight(today) - midnight(date)) / DAY_MS);
  if (days <= 0) return "today";
  if (days === 1) return "yesterday";
  const year = date.getFullYear() === today.getFullYear() ? undefined : "numeric";
  return date.toLocaleDateString("en-GB", { day: "numeric", month: "long", year });
}

/** "yesterday at 22:40" */
export function momentText(moment: number, now = Date.now()): string {
  const time = new Date(moment).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  const day = lastReadText(moment, now);
  return `${/^\d/.test(day) ? `on ${day}` : day} at ${time}`;
}

function midnight(date: Date): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}
