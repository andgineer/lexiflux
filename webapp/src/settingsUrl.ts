/** The dictionary and AI settings, open at one language of books. */
export function settingsUrl(language: string | null | undefined): string {
  const query = language ? `?language=${encodeURIComponent(language)}` : "";
  return `/language-preferences/${query}`;
}
