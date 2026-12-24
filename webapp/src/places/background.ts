import { Places } from "./place";

const TAG = /^lexiflux-places:(\d+)$/;

export function syncTag(userId: number): string {
  return `lexiflux-places:${userId}`;
}

export function deviceName(agent = navigator.userAgent, touches = navigator.maxTouchPoints ?? 0): string {
  // An iPad calls itself a Mac.
  if (/iPad|Tablet/.test(agent) || (/Macintosh/.test(agent) && touches > 1)) return "Tablet";
  if (/Android/.test(agent) && !/Mobile/.test(agent)) return "Tablet";
  return /iPhone|Mobile/.test(agent) ? "Phone" : "Computer";
}

/** In the service worker, after the app is closed. Fails while something is unsent: the browser tries again. */
export async function sendPlaces(tag: string): Promise<void> {
  const userId = TAG.exec(tag)?.[1];
  if (!userId) return;
  const places = new Places({ userId: Number(userId), deviceName: deviceName() });
  if (!(await places.sendAll())) throw new Error("some places are not sent yet");
}
