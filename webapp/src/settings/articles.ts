export interface Article {
  id: number;
  title: string;
  type: string;
  parameters: Record<string, unknown>;
}

interface Model {
  key: string;
  title: string;
  suffix: string;
  hint: string;
  efforts: string[];
  tiers: string[];
  defaults: { effort?: string; tier?: string };
}

interface Translator {
  value: string;
  label: string;
  hint: string;
}

export interface LanguageSettings {
  code: string;
  name: string;
  user_language: string | null;
  inline: { type: string; parameters: Record<string, unknown> };
  articles: Article[];
  /** Why the language cannot be deleted; empty when it can. */
  kept_because: string;
  anki_connected: boolean;
  anki_instant: boolean;
  anki_deck: string;
  languages: { code: string; name: string }[];
  types: string[];
  models: Model[];
  default_model: string;
  translators: Translator[];
}

/** What the form of an article holds, whatever its type is. */
export interface ArticleForm {
  title: string;
  type: string;
  model: string;
  effort: string;
  tier: string;
  prompt: string;
  dictionary: string;
  url: string;
  window: boolean;
}

export const DICTIONARY = "Dictionary";
export const SITE = "Site";
export const OWN_PROMPT = "AI";

const TYPE_LABELS: Record<string, string> = { [OWN_PROMPT]: "My own prompt", [SITE]: "Website" };
const TYPE_ORDER = [
  "In depth",
  "AI dictionary",
  "Origin",
  "Sentence",
  "Explain",
  "Translate",
  "Lexical",
  OWN_PROMPT,
  DICTIONARY,
  SITE,
];

export const WEBSITES = [
  "https://glosbe.com/{langCode}/{toLangCode}/{term}",
  "https://www.wordreference.com/{langCode}{toLangCode}/{term}",
  "https://translate.google.com/?sl={langCode}&tl={toLangCode}&text={term}&op=translate",
  "https://www.linguee.com/{lang}-{toLang}/search?source=auto&query={term}",
  "https://en.bab.la/dictionary/{lang}-{toLang}/{term}",
  "https://dictionary.reverso.net/{lang}-{toLang}/{term}",
  "https://en.pons.com/translate?q={term}&l={langCode}{toLangCode}&in=&lf=en&qnac=",
  "https://www.multitran.com/m.exe?ll1=114&ll2=2&s={term}",
  "https://recnici.lingea.rs/{toLangLingea}-srpski/{termLatin}",
];

export const PROMPT_EXAMPLE = `Enter AI chat prompt here. For example:

The word "{word}" is in {text_language}; it stands in the sentence "{sentence}".
Give me synonyms and antonyms of the word as it is used in that sentence.
Add to each its translation to {user_language}.`;

export function isAi(type: string): boolean {
  return type !== DICTIONARY && type !== SITE;
}

export function typeLabel(type: string): string {
  return TYPE_LABELS[type] ?? type;
}

export function sorted(types: string[]): string[] {
  const place = (type: string) => (TYPE_ORDER.indexOf(type) + 1 || TYPE_ORDER.length + 1);
  return [...types].sort((a, b) => place(a) - place(b));
}

/** The line under the article in the list. */
export function summary({ type, parameters }: Pick<Article, "type" | "parameters">, settings: LanguageSettings): string {
  if (type === SITE) {
    const how = parameters.window === false ? "opens with a button" : "opens in a new window";
    return `Website, ${how}`;
  }
  if (type === DICTIONARY)
    return `Dictionary, ${translatorLabel(String(parameters.dictionary), settings.translators)}`;
  const model = settings.models.find(({ key }) => key === parameters.model);
  if (!model) return `${String(parameters.model)}, no longer offered`;
  const { effort, tier } = parameters as { effort?: string; tier?: string };
  const isUsual =
    (effort ?? "") === (model.defaults.effort ?? "") && (tier ?? "") === (model.defaults.tier ?? "");
  if (isUsual) return model.title;
  const knobs = [
    model.efforts.length ? `${knobLabel(effort ?? "").toLowerCase()} reasoning` : "",
    model.tiers.length ? `${knobLabel(tier ?? "").toLowerCase()} processing` : "",
  ];
  return [model.title, ...knobs.filter(Boolean)].join(", ");
}

function translatorLabel(value: string, translators: Translator[]): string {
  return translators.find((translator) => translator.value === value)?.label ?? value;
}

/** Empty: nothing is sent, and the provider decides. */
export function knobLabel(value: string): string {
  return value ? value[0].toUpperCase() + value.slice(1) : "Model default";
}

export function formOf(
  { title = "", type, parameters }: Pick<Article, "type" | "parameters"> & { title?: string },
  settings: LanguageSettings,
): ArticleForm {
  const text = (name: string) => String(parameters[name] ?? "");
  const model = isAi(type) ? text("model") : settings.default_model;
  const knobs = isAi(type) ? { effort: text("effort"), tier: text("tier") } : knobsOf(model, settings);
  return {
    title,
    type,
    model,
    ...knobs,
    prompt: text("prompt"),
    dictionary: text("dictionary") || settings.translators[0]?.value,
    url: text("url"),
    window: parameters.window !== false,
  };
}

export function newForm(settings: LanguageSettings): ArticleForm {
  const model = settings.default_model;
  return formOf({ type: "In depth", parameters: { model, ...knobsOf(model, settings) } }, settings);
}

export function knobsOf(model: string, { models }: LanguageSettings): { effort: string; tier: string } {
  const { effort = "", tier = "" } = models.find(({ key }) => key === model)?.defaults ?? {};
  return { effort, tier };
}

export function parametersOf(form: ArticleForm): Record<string, unknown> {
  if (form.type === SITE) return { url: form.url, window: form.window };
  if (form.type === DICTIONARY) return { dictionary: form.dictionary };
  const { model, effort, tier, prompt } = form;
  return { model, effort, tier, ...(form.type === OWN_PROMPT ? { prompt } : {}) };
}

/** A name for the button by what it shows, unlike those of the other articles. */
export function titleFor(form: ArticleForm, settings: LanguageSettings): string {
  let title = typeLabel(form.type);
  if (form.type === SITE) title = siteName(form.url) || title;
  else if (form.type === DICTIONARY) title = translatorLabel(form.dictionary, settings.translators);
  else {
    const suffix = settings.models.find(({ key }) => key === form.model)?.suffix;
    if (suffix) title = `${title} ${suffix}`;
  }
  const taken = new Set(settings.articles.map((article) => article.title));
  let unique = title;
  for (let i = 1; taken.has(unique); i++) unique = `${title} ${i}`;
  return unique;
}

export function siteName(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "").replace(/\.com$/, "");
  } catch {
    return url;
  }
}
