export type Format = "ad" | "short" | "series" | "film";
export const formats: Record<
  Format,
  { label: string; min: number; max: number; initial: number }
> = {
  ad: { label: "Advertisement", min: 10, max: 60, initial: 30 },
  short: { label: "Short episode", min: 60, max: 300, initial: 90 },
  series: { label: "Episode / series", min: 600, max: 2700, initial: 600 },
  film: { label: "Feature film", min: 2700, max: 7200, initial: 2700 },
};
export type Language = "en" | "tr";
export type Aspect = "16:9" | "9:16";
export type ProjectInfo = {
  id: string;
  title: string;
  format: Format;
  duration: number;
  version: number;
};
export type Entity = {
  id: string;
  name: string;
  kind: string;
  description: string;
  asset_ids?: string[];
};
export type Asset = {
  id: string;
  name: string;
  kind: string;
  rights: string;
  media_type: string;
  provenance?: { shot?: string; review_iteration?: number; [key: string]: unknown };
  url: string;
  [key: string]: unknown;
};
export type Shot = {
  id: string;
  title: string;
  description: string;
  duration: number;
  asset_id?: string | null;
  aspect_assets?: Partial<Record<Aspect, string>>;
  camera_move?: "static" | "push-in" | "pull-back";
  approved: boolean;
  voiceover: Partial<Record<Language, string>>;
  overlay?: Partial<Record<Language, string>>;
  composition?: Partial<Record<Aspect, string>>;
  [key: string]: unknown;
};
export const pictureFor = (shot: Shot, aspect: Aspect) =>
  shot.aspect_assets?.[aspect] || shot.asset_id;
export type Unit = {
  id: string;
  title: string;
  kind: "episode" | "sequence" | "act" | "reel";
  description: string;
  assignee?: string;
  notes?: string;
  locked?: boolean;
  shot_ids: string[];
};
export type Production = {
  series_bible: string;
  continuity: string;
  units: Unit[];
};
export type RenderJob = {
  result?: {
    conformance?:
      | "unconfigured"
      | "preview_only"
      | "passed"
      | "manual_pending"
      | "failed";
  };
  id: string;
  status: string;
  mode: string;
  language: string;
  aspect: string;
  files?: Record<string, string>;
  error?: string | null;
};
export type Project = ProjectInfo & {
  template?: "product" | "blank" | "cafe" | null;
  brief: string;
  script: string;
  languages: Language[];
  entities: Entity[];
  shots: Shot[];
  assets: Asset[];
  timeline: Record<string, unknown>;
  approvals: unknown;
  deliverables: RenderJob[];
  production?: Production;
};
export type Proposal = {
  id: string;
  target: string;
  before: unknown;
  after: unknown;
  instruction?: string;
  status?: string;
  provider?: string;
};
export type Provider = {
  id: string;
  label: string;
  configured: boolean;
  capabilities: string[];
  env_var?: string;
  [key: string]: unknown;
};
export type QC = {
  ready: boolean;
  checks: { id: string; label: string; ok: boolean; detail: string }[];
};
export type ProjectTools = {
  p: Project;
  busy: boolean;
  save: (changes: Partial<Project>, message?: string) => Promise<boolean>;
  run: (fn: () => Promise<void>, message?: string) => Promise<boolean>;
  reload: () => Promise<void>;
};
export const clock = (s: number) => {
  const seconds = Math.round(Number(s) || 0);
  return [Math.floor(seconds / 60), seconds % 60]
    .map((x) => String(x).padStart(2, "0"))
    .join(":");
};
export function uid() {
  return crypto.randomUUID();
}
export function titleOf(s: string) {
  return s.replace(/[_-]/g, " ").replace(/^./, (c) => c.toUpperCase());
}
export async function api<T>(
  route: string,
  method = "GET",
  data?: unknown,
): Promise<T> {
  const form = data instanceof FormData;
  const response = await fetch("/api" + route, {
    method,
    headers: data && !form ? { "Content-Type": "application/json" } : undefined,
    body: form ? data : data === undefined ? undefined : JSON.stringify(data),
  });
  const type = response.headers.get("Content-Type") || "";
  if (!response.ok) {
    const body = type.includes("json") ? await response.json() : null;
    const detail = body?.detail || body?.error || response.statusText;
    throw new Error(
      Array.isArray(detail)
        ? detail.map((d) => d.msg || JSON.stringify(d)).join(". ")
        : typeof detail === "string"
          ? detail
          : JSON.stringify(detail),
    );
  }
  return (
    response.status === 204
      ? undefined
      : type.includes("json")
        ? await response.json()
        : undefined
  ) as T;
}
export const projectPath = (p: Project, suffix: string) =>
  "/projects/" + encodeURIComponent(p.id) + suffix;
