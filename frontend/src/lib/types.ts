export type FieldState = {
  status: string;
  reason: string;
  targetLanguage: string;
  sourceLanguage: string | null;
  ruleId: string | null;
};

export type FieldMap = Record<string, Record<string, FieldState>>;

export type Episode = {
  id: number | null;
  season: number;
  episode: number;
  title: string | null;
  overview: string | null;
  airDate: string;
  hasFile: boolean;
  tvdbId: number | null;
  monitored: boolean | null;
  fieldStatus?: FieldMap;
};

export type Season = {
  seasonNumber: number;
  episodeCount: number;
  episodes: Episode[];
};

export type Series = {
  id: number;
  title: string;
  overview: string | null;
  year: number | null;
  network: string;
  status: string;
  tvdbId: number | null;
  originalLanguage: string;
  seasons: Season[];
  episodeCount: number;
  targetLanguages: string[];
  targetLanguagesOverride: boolean;
  fieldStatus: FieldMap;
};

export type Inventory = {
  series: Series[];
  seriesTotal: number;
  fetched: string | null;
  targetLanguages: string[];
};

export type Ticket = {
  id: number;
  seriesId: number;
  seriesTitle: string;
  season: number;
  language: string;
  status: string;
  tvdbNumber: number | null;
  tvdbStatus: string | null;
  itemCount: number;
  created: number | string | null;
  updated: number | string | null;
};

export type TicketItem = {
  suggestionId: number | null;
  season: number;
  episode: number;
  title: string;
};

export type TicketDetail = {
  id: number;
  seriesId: number;
  seriesTitle: string;
  tvdbId: number | null;
  season: number;
  language: string;
  status: string;
  subject: string;
  body: string;
  tvdbNumber: number | null;
  tvdbStatus: string | null;
  items: TicketItem[];
};

export type SourceInfo = {
  id: string;
  name: string;
  enabled: boolean;
  languages: string[];
  includeInNightly: boolean;
  hosts: string[];
  credentialsConfigured: boolean;
  nightlyCapable: boolean;
};

export type ActionInfo = {
  id: string;
  enabled: boolean;
  credentialsConfigured: boolean;
  requiresPreview: boolean;
  requiresConfirmation: boolean;
  idempotencyProtected: boolean;
};

export type RuleInfo = {
  id: string;
  field: string;
  language: string | null;
  kind: "empty" | "exact" | "regex";
  pattern: string;
  enabled: boolean;
  origin: string;
  editable: boolean;
};

export type SearchResult = {
  seriesId: number;
  count?: unknown;
  note?: string;
  sources?: { id: string; count: unknown; note?: string }[];
};

export type Msg = { tone: "ok" | "warn" | "error"; text: string };

export type MappingEntry = {
  field: string;
  language: string;
  from: string;
  transform: (string | { op: string; [key: string]: unknown })[];
};

export type DeclDefinition = {
  schemaVersion: number;
  name: string;
  description: string;
  languages: string[];
  request: {
    method: string;
    url: string;
    query: { name: string; value: string }[];
    headers: { name: string; value: string }[];
    body: { type: string; content: string };
  };
  auth: { type: string; name?: string; username?: string };
  pagination: {
    type: string;
    param?: string;
    start?: number;
    sizeParam?: string;
    size?: number;
    nextPath?: string;
    maxPages?: number;
  };
  parse: { format: string; records: string };
  mapping: MappingEntry[];
  match: { by: string[] };
  limits: { timeoutSeconds: number; maxBytes: number; minIntervalSeconds: number };
};

export type EditorMeta = {
  schemaVersion: number;
  placeholders: string[];
  mappingFields: string[];
  matchBy: string[];
  authTypes: string[];
  paginationTypes: string[];
  parseFormats: string[];
  bodyTypes: string[];
  methods: string[];
  languages: string[];
  transforms: string[];
  limits: Record<string, [number, number]>;
  defaultLimits: Record<string, number>;
  maxPages: number;
  maxRecordsPerPage: number;
  maxTotalRecords: number;
  previewRecords: number;
};

export type EditorView = {
  id: string;
  name: string;
  enabled: boolean;
  definition: DeclDefinition;
  warnings: string[];
  grants: { allowExternal: boolean; allowPrivate: boolean; hosts: string[]; host: string };
  secretStatus: { slot: string; required: boolean; configured: boolean };
  writesExternal: boolean;
};

export type ProbeResult = {
  ok: boolean;
  message?: string;
  writesExternal: boolean;
  warnings: string[];
  httpStatus?: number;
  durationMs?: number;
  bytes?: number;
  pages?: number;
  headers?: Record<string, string>;
  recordsFound?: number;
  records?: { index: number; fields: Record<string, Record<string, string>> }[];
  fieldHints?: string[];
  fieldsMapped?: Record<string, number>;
};

export type OrphanItem = { sourceId: string; count: number; label: string };

