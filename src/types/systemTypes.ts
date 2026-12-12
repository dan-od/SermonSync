// ---------------------------------------------------------------------------
// System configuration
// ---------------------------------------------------------------------------

export type UiTheme = "dark" | "light";

export interface BibleVersionSummary {
  abbreviation: string;
  name: string;
  verse_count: number;
  available: boolean;
}

export type ModelProviderId = "groq" | "openai" | "anthropic" | "gemini";

/**
 * SS-081: what a single click on a verse row or a suggestion card does.
 *
 * "preview" (the default) puts it in preview and leaves double-click or Enter
 * to send it live. "live" sends it straight to the screen on one click, for
 * operators who would rather not double-click during a service. One setting
 * covers both the scripture panel and the deck, so there is a single rule to
 * learn rather than one per surface.
 */
export type SlideClickAction = "preview" | "live";

export interface SystemConfig {
  unitId: string;
  unitName: string;
  bibleVersion: string;
  bibleVersions: BibleVersionSummary[];
  theme: UiTheme;
  slideClickAction: SlideClickAction;
  groqApiKey: string | null;
  groqEnabled: boolean;
  /** API keys for non-Groq providers; Groq keeps its own dedicated fields above. */
  modelProviderKeys: Partial<Record<Exclude<ModelProviderId, "groq">, string>>;
  defaultModelProvider: ModelProviderId | null;
}
