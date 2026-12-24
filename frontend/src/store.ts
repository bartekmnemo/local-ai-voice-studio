import { getLang, localize, pick, setLang, T, Tb, type Lang } from "./i18n";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { Boot, Dict, Download, Gen, Job, Kind, Models, Project, Voice } from "./types";

export class ApiError extends Error { constructor(message: string, public kind = "") { super(message); } }
export async function api<T = any>(path: string, body?: unknown, method?: string): Promise<T> {
  const form = body instanceof FormData;
  let r: Response;
  try {
    r = await fetch("/api" + path, { method: method ?? (body === undefined ? "GET" : "POST"), body: body === undefined ? undefined : form ? body : JSON.stringify(body), headers: form || body === undefined ? {} : { "Content-Type": "application/json" } });
  } catch { throw new ApiError(T("The studio backend is not responding."), "offline"); }
  const text = await r.text();
  let data: any = text;
  try { data = JSON.parse(text); } catch { /* plain text */ }
  if (!r.ok) throw new ApiError(typeof data?.detail === "string" ? Tb(data.detail) : T("Request failed ({0})", r.status), data?.kind);
  return data;
}
export const media = (path: string) => `/api/media?path=${encodeURIComponent(path)}`;

export interface Toast { id: number; text: string; tone: "ok" | "error" | "info"; action?: { label: string; run: () => void } }
/** Reported by the desktop window. "off" means this copy was built without an update source. */
export interface Update { status: "off" | "idle" | "checking" | "current" | "available" | "downloading" | "ready" | "installing" | "error"; current: string; version?: string; notes?: string; date?: string; size?: number | null; progress?: number | null; speed?: number; error?: string }
export interface State {
  boot: Boot | null; online: boolean; page: string; args: Dict; voices: Voice[]; jobs: Job[]; paused: boolean; stopAfter: boolean; models: Models | null; projects: Project[];
  engine: Dict; stats: Dict | null; downloads: Download[]; toasts: Toast[]; scan: { running: boolean; folder: string }; genTick: number; modal: string | null; update: Update | null; lang: Lang;
}
let state: State = { boot: null, online: false, page: "dashboard", args: {}, voices: [], jobs: [], paused: false, stopAfter: false, models: null, projects: [], engine: { status: "unloaded" }, stats: null, downloads: [], toasts: [], scan: { running: false, folder: "" }, genTick: 0, modal: null, update: null, lang: "en" };
const subs = new Set<() => void>();
export const get = () => state;
export const set = (p: Partial<State>) => { state = { ...state, ...p }; subs.forEach(f => f()); };
export function use<T>(pick: (s: State) => T): T { return useSyncExternalStore(f => { subs.add(f); return () => subs.delete(f); }, () => pick(state)); }

let toastId = 0;
export function toast(text: string, tone: Toast["tone"] = "info", action?: Toast["action"]) {
  const id = ++toastId;
  set({ toasts: [...state.toasts.slice(-3), { id, text, tone, action }] });
  setTimeout(() => dismiss(id), tone === "error" ? 11000 : action ? 8000 : 4500);
}
export const dismiss = (id: number) => set({ toasts: state.toasts.filter(t => t.id !== id) });
/** Runs an action and shows any failure in plain words. */
export async function attempt<T>(f: () => Promise<T>, done?: string): Promise<T | undefined> {
  try { const r = await f(); if (done) toast(done, "ok"); return r; }
  catch (e: any) { toast(e.message, "error", e.kind === "setup" ? { label: T("Open Models"), run: () => go("models") } : undefined); return undefined; }
}
export const go = (page: string, args: Dict = {}) => { set({ page, args }); persist("page", page); };

const pending: Dict = {}; let timer = 0;
export function persist(key: string, value: unknown) {
  if (!state.boot?.configured) return;
  pending["ui." + key] = value;
  state = { ...state, boot: { ...state.boot, settings: { ...state.boot.settings, ["ui." + key]: value } } };
  clearTimeout(timer);
  timer = window.setTimeout(saveUi, 500);
}
/** Other unsaved work, such as an open script, that has to be written before the window closes. */
export const flushers = new Set<() => Promise<unknown>>();
async function saveUi() { clearTimeout(timer); const b = { ...pending }; for (const k in pending) delete pending[k]; if (Object.keys(b).length) await api("/settings", b, "PUT").catch(() => { for (const k in b) pending[k] ??= b[k]; }); }
export async function flush() { await Promise.all([saveUi(), ...[...flushers].map(f => f().catch(() => { }))]); }
/** State that survives page changes and restarts. Stored in the user's own library, not in the browser. */
export function usePersisted<T>(key: string, initial: T): [T, (v: T | ((p: T) => T)) => void] {
  const start = state.boot?.settings["ui." + key];
  const [v, setV] = useState<T>(start === undefined || start === null ? initial : (typeof initial === "object" && initial && !Array.isArray(initial) ? { ...initial, ...start } : start));
  const ref = useRef(v);
  const update = useCallback((n: T | ((p: T) => T)) => { const next = typeof n === "function" ? (n as (p: T) => T)(ref.current) : n; ref.current = next; setV(next); persist(key, next); }, [key]);
  return [v, update];
}
export async function saveSettings(b: Dict) { const s = await api("/settings", b, "PUT"); if (state.boot) set({ boot: { ...state.boot, settings: s } }); }

let chosen = "auto";
/** Switches the interface language. Before the data folder exists the choice is kept in memory and saved right after setup. */
export async function changeLang(choice: string) { chosen = choice; persist("lang", choice); await flush(); await load.boot(); }
export const load = {
  boot: async () => {
    const boot = await api<Boot>("/bootstrap"), saved = boot.settings?.["ui.lang"], lang = pick(boot.configured && saved ? saved : chosen); setLang(lang);
    const words = (d: Record<string, string>) => Object.fromEntries(Object.entries(d).map(([k, v]) => [k, Tb(v)])), cap = localize(boot.capabilities), cat = localize(boot.catalog);
    set({ lang, boot: { ...boot, problem: Tb(boot.problem), capabilities: { ...cap, classes: words(cap.classes), notes: words(cap.notes) }, catalog: { ...cat, languages: words(cat.languages) }, export: localize(boot.export) }, page: boot.settings["ui.page"] === "emotion" ? "tts" : boot.settings["ui.page"] ?? "dashboard" }); if (boot.configured) { if (!saved && chosen !== "auto") persist("lang", chosen); await Promise.all([load.voices(), load.jobs(), load.models(), load.projects()]); }
  },
  voices: async () => set({ voices: await api("/voices") }),
  jobs: async () => { const j = await api("/jobs"); set({ jobs: j.jobs.map(plain), paused: j.paused, stopAfter: j.stop_after }); },
  models: async () => { const m = localize(await api<Models>("/models")); set({ models: m, downloads: m.downloads }); },
  projects: async () => set({ projects: await api("/projects") }),
};
const jobWaiters = new Map<string, (j: Job) => void>();
export const LIVE = ["pending", "loading", "generating", "processing", "saving"];
/** A job with its progress text and error in the interface language. Its payload is never touched. */
const plain = (j: Job): Job => ({ ...j, stage: Tb(j.stage), error: Tb(j.error) });
function onJob(raw: Job) {
  const j = plain(raw);
  const i = state.jobs.findIndex(x => x.id === j.id);
  set({ jobs: i < 0 ? [j, ...state.jobs] : state.jobs.map(x => x.id === j.id ? j : x) });
  if (!LIVE.includes(j.status)) { jobWaiters.get(j.id)?.(j); jobWaiters.delete(j.id); }
}
/** Lets the player follow backend events without the store having to know about it. */
const listeners: Record<string, ((d: any) => void)[]> = {};
export const onEvent = (type: string, f: (d: any) => void) => { (listeners[type] ??= []).push(f); return () => { listeners[type] = listeners[type].filter(x => x !== f); }; };
/** Starts a job the user is waiting for, so its recording may play by itself. Extra clips and queued work stay silent. */
export async function submit(type: string, payload: Dict, extra: Dict = {}): Promise<Job> {
  const own = !extra.batch && type !== "reference" && (type !== "script" || payload.lines?.length === 1), live = own && (type === "tts" || type === "script") && state.boot?.settings.autoplay !== false;
  const j = await api<Job>("/jobs", { type, payload: live ? { ...payload, live } : payload, ...extra }); if (own) listeners.started?.forEach(f => f(j)); onJob(j); return j;
}
export const gens = async (ids: string[]): Promise<Gen[]> => ids.length ? (await api("/generations?ids=" + ids.join(","))).items.sort((a: Gen, b: Gen) => ids.indexOf(a.id) - ids.indexOf(b.id)) : [];

let retry = 300;
export function connect() {
  const ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onopen = () => { retry = 300; const was = state.online; set({ online: true }); if (!was && state.boot?.configured) { load.jobs(); load.models(); } };
  ws.onclose = () => { set({ online: false }); setTimeout(connect, retry); retry = Math.min(retry * 2, 5000); };
  ws.onmessage = e => {
    const { type, data } = JSON.parse(e.data);
    listeners[type]?.forEach(f => f(data));
    if (type === "job") onJob(data);
    else if (type === "engine") set({ engine: data });
    else if (type === "stats") set({ stats: data });
    else if (type === "downloads") set({ downloads: localize(data) });
    else if (type === "scan") set({ scan: data });
    else if (type === "generation") set({ genTick: state.genTick + 1 });
    else if (type === "voices") load.voices();
    else if (type === "models") load.models();
    else if (type === "projects") load.projects();
    else if (type === "queue") load.jobs();
  };
}
/** Tracks one job by id, following it until it ends. */
export function useJob(id: string | null): Job | undefined { return use(s => id ? s.jobs.find(j => j.id === id) : undefined); }
/** Runs `f` once when the given job finishes. */
export function useJobDone(id: string | null, f: (j: Job) => void) {
  const j = useJob(id), seen = useRef<string | null>(null), cb = useRef(f); cb.current = f;
  useEffect(() => { if (j && !LIVE.includes(j.status) && seen.current !== j.id) { seen.current = j.id; cb.current(j); } }, [j]);
}

declare global { interface Window { studio?: { language?: string; setLanguage?(l: string): Promise<void>; pickFolder(title: string, start?: string): Promise<string | null>; pickFile(title: string, ext: string[]): Promise<string | null>; reveal(path: string): Promise<void>; openExternal(url: string): Promise<void>; attention?(): void; update?: { state(): Promise<Update>; check(auto: boolean): Promise<Update>; download(): Promise<Update>; cancel(): Promise<Update>; install(): Promise<Update>; onChange(f: (u: Update) => void): void } } } }

// ---- Speech draft, shared by Start, Text to speech and Emotions ----
export interface Draft { kind: Kind; voice_id: string | null; speaker: string; language: string; text: string; instruct: string; params: Record<string, Dict>; seed: number | null; candidates: number; limit: number | null; gap_ms: number; crossfade_ms: number; continuity: boolean; all_refs: boolean; ref_id: string | null; raw: boolean; skip_lexicon: boolean; project_id: string | null }
export const EMPTY: Draft = { kind: "drama3", voice_id: null, speaker: "", language: "auto", text: "", instruct: "", params: {}, seed: null, candidates: 1, limit: null, gap_ms: 120, crossfade_ms: 0, continuity: true, all_refs: false, ref_id: null, raw: false, skip_lexicon: false, project_id: null };
export const engineOf = (k: Kind) => k === "drama3" ? "drama3" : "qwen";
export const capKey = (k: Kind) => k === "drama3" ? "drama3" : k === "qwen_base" ? "qwen_base" : "qwen_instruct";
/** The chosen clip, or nothing when it was deleted or belongs to another voice. */
export const clipOf = (voice: string | null, ref?: string | null) => ref && state.voices.find(v => v.id === voice)?.refs.some(r => r.id === ref) ? ref : null;
export const payload = (d: Draft): Dict => ({ ...d, ref_id: clipOf(d.voice_id, d.ref_id), params: d.params[engineOf(d.kind)] ?? {}, voice_id: d.kind === "qwen_custom" ? null : d.voice_id, limit: d.limit || undefined });
export const problem = (d: Draft): string | null => !(d.kind === "qwen_custom" ? d.speaker : d.voice_id) ? T("Choose a voice first.") : !d.text.trim() ? T("Write something to say first.") : null;

// ---- Formatting ----
export const dur = (s: number | null | undefined) => { if (s == null || !isFinite(s)) return "–"; const m = Math.floor(s / 60); return `${m}:${(s - m * 60).toFixed(1).padStart(4, "0")}`; };
export const bytes = (n: number | null | undefined) => n == null ? "–" : n >= 1e9 ? T("{0} GB", (n / 1e9).toFixed(n >= 1e10 ? 0 : 1)) : n >= 1e6 ? T("{0} MB", (n / 1e6).toFixed(0)) : T("{0} KB", Math.max(1, Math.round(n / 1e3)));
export const when = (t: number) => { const d = new Date(t * 1000), today = new Date().toDateString() === d.toDateString(); return today ? d.toLocaleTimeString(getLang(), { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }) : d.toLocaleDateString(getLang(), { day: "numeric", month: "short", ...(d.getFullYear() !== new Date().getFullYear() ? { year: "numeric" } : {}) }); };
export const uid = () => crypto.getRandomValues(new Uint32Array(3)).reduce((a, n) => a + n.toString(16).padStart(8, "0"), "").slice(0, 16);
export const eta = (s: number | null) => s == null ? "" : s > 3600 ? T("{0} h {1} min left", Math.floor(s / 3600), Math.round(s % 3600 / 60)) : s > 90 ? T("{0} min left", Math.round(s / 60)) : T("{0} s left", Math.round(s));
