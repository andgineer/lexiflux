/** The settings of the books in one language, or the menu of all settings. */
export function settingsUrl(language: string | null | undefined): string {
  return language ? `/settings/language/${encodeURIComponent(language)}` : "/settings";
}
