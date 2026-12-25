/** Which words the popups on the page cover. A popup is known by its first word. */
export class TranslationSpanManager {
  private wordToSpan = new Map<number, number>();
  private spans = new Map<number, number[]>();

  clear(): void {
    this.wordToSpan.clear();
    this.spans.clear();
  }

  addSpan(wordIds: number[]): void {
    const [spanId] = wordIds;
    for (const id of wordIds) this.wordToSpan.set(id, spanId);
    this.spans.set(spanId, wordIds);
  }

  removeSpan(spanId: number): void {
    for (const id of this.spans.get(spanId) ?? []) this.wordToSpan.delete(id);
    this.spans.delete(spanId);
  }

  getSpanForWord(wordId: number): number | undefined {
    return this.wordToSpan.get(wordId);
  }

  getSpan(spanId: number): number[] | undefined {
    return this.spans.get(spanId);
  }

  /** The popups over these words and right beside them. `neighbours`: the words before and after. */
  getAffectedSpans(wordIds: number[], neighbours: number[]): Set<number> {
    const spans = [...wordIds, ...neighbours].map((id) => this.wordToSpan.get(id));
    return new Set(spans.filter((id) => id !== undefined));
  }

  /** The words together with those of the affected popups, in the order of the text. */
  getExtendedWordIds(wordIds: number[], neighbours: number[]): number[] {
    const extended = new Set(wordIds);
    for (const spanId of this.getAffectedSpans(wordIds, neighbours))
      for (const id of this.spans.get(spanId) ?? []) extended.add(id);
    return [...extended].sort((a, b) => a - b);
  }
}
