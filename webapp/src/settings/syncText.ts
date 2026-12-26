import { momentText } from "../lastRead";
import type { AnkiState } from "./anki";

/** "last sync today at 14:05" */
export function syncText(sync: AnkiState["sync"]): string {
  if (!sync) return "";
  if (sync.state === "preparing") return "preparing your collection…";
  if (sync.state === "error" || sync.last?.one_way) return "needs your attention";
  const { last } = sync;
  if (!last?.at) return "not synced yet";
  const result = last.result && last.result !== "ok" ? ` (${last.result})` : "";
  return `last sync ${momentText(Date.parse(last.at))}${result}`;
}
