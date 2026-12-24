import { T, Tb } from "./i18n";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { BookOpen, ChevronDown, Copy, Download, FolderInput, Pause, PenLine, Play, RefreshCw, Scissors, Star, Trash2, UserPlus, Volume2, X } from "lucide-react";
import { api, attempt, bytes, capKey, dur, engineOf, get, go, load, submit, toast, use, usePersisted, when } from "./store";
import type { Dict, Draft } from "./store-types";
import { player, usePlayer, usePlaying, type Track } from "./player";
import type { Cap, Gen, Kind, Voice } from "./types";
import { Avatar, Badge, Btn, Check, Confirm, Modal, Note, Num, PathField, Reveal, Select, Seg, Text } from "./ui";

// ---- Waveform ----
interface Peaks { duration: number; per_second: number; max: number[]; min: number[] }
const peakCache = new Map<string, Promise<Peaks>>();
export function usePeaks(path: string | null) {
  const [p, setP] = useState<Peaks | null>(null);
  useEffect(() => { if (!path) return setP(null); let on = true; let q = peakCache.get(path); if (!q) { q = api<Peaks>("/peaks?path=" + encodeURIComponent(path)); peakCache.set(path, q); q.catch(() => peakCache.delete(path)); if (peakCache.size > 200) peakCache.delete(peakCache.keys().next().value!); } q.then(x => on && setP(x), () => on && setP(null)); return () => { on = false; }; }, [path]);
  return p;
}
export function Waveform({ track, height = 44, view, onView, sel, onSel, ruler }: { track: Track; height?: number; view?: [number, number]; onView?: (v: [number, number]) => void; sel?: [number, number] | null; onSel?: (s: [number, number] | null) => void; ruler?: boolean }) {
  const peaks = usePeaks(track.path), cv = useRef<HTMLCanvasElement>(null), box = useRef<HTMLDivElement>(null), pl = usePlayer(), [w, setW] = useState(0);
  const mine = pl.track?.path === track.path, total = peaks?.duration ?? 0, [a, b] = view ?? [0, total], time = mine ? pl.time : 0;
  useLayoutEffect(() => { const o = new ResizeObserver(() => setW(box.current?.clientWidth ?? 0)); o.observe(box.current!); return () => o.disconnect(); }, []);
  useEffect(() => {
    const c = cv.current; if (!c || !w) return; const r = devicePixelRatio || 1; c.width = w * r; c.height = height * r; const g = c.getContext("2d")!; g.scale(r, r);
    const css = getComputedStyle(document.documentElement), wave = css.getPropertyValue("--wave"), top = ruler ? 16 : 0, h = height - top, mid = top + h / 2;
    if (!peaks || b <= a) { g.fillStyle = css.getPropertyValue("--line"); g.fillRect(0, mid, w, 1); return; }
    const x = (t: number) => (t - a) / (b - a) * w;
    if (ruler) { const raw = (b - a) / (w / 80), step = [.05, .1, .25, .5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600].find(s => s >= raw) ?? 1200; g.fillStyle = css.getPropertyValue("--dim"); g.font = "10px Segoe UI"; for (let t = Math.ceil(a / step) * step; t < b; t += step) { g.fillRect(x(t), 11, 1, 4); g.fillText(step < 1 ? t.toFixed(2) : dur(t).replace(/\.0$/, ""), x(t) + 3, 10); } }
    if (sel) { g.fillStyle = "#e3a85730"; g.fillRect(x(sel[0]), top, Math.max(1, x(sel[1]) - x(sel[0])), h); }
    for (let i = 0; i < w; i++) {
      const s = Math.floor((a + i / w * (b - a)) * peaks.per_second), e = Math.max(s + 1, Math.floor((a + (i + 1) / w * (b - a)) * peaks.per_second)); let hi = 0, lo = 0;
      for (let k = s; k < e && k < peaks.max.length; k++) { if (peaks.max[k] > hi) hi = peaks.max[k]; if (peaks.min[k] < lo) lo = peaks.min[k]; }
      const t = a + i / w * (b - a); g.globalAlpha = mine && t <= time ? 1 : .5; g.fillStyle = hi >= .999 || lo <= -.999 ? "#e97b6c" : wave; const y1 = mid - Math.min(1, hi) * (h / 2 - 1), y2 = mid - Math.max(-1, lo) * (h / 2 - 1); g.fillRect(i, y1, 1, Math.max(1, y2 - y1));
    }
    g.globalAlpha = 1; if (mine && time >= a && time <= b) { g.fillStyle = "#fff"; g.fillRect(x(time), top, 1.5, h); }
  }, [peaks, w, height, a, b, sel, mine, time, ruler]);
  const at = (e: { clientX: number }) => { const r = box.current!.getBoundingClientRect(); return Math.max(0, Math.min(total, a + (e.clientX - r.left) / r.width * (b - a))); };
  useEffect(() => { const el = box.current; if (!el || !onView || !total) return; const f = (e: WheelEvent) => { e.preventDefault(); const span = b - a; if (e.ctrlKey || !e.shiftKey && Math.abs(e.deltaY) > Math.abs(e.deltaX)) { const t = at(e), n = Math.max(.05, Math.min(total, span * (e.deltaY > 0 ? 1.25 : .8))), s = Math.max(0, Math.min(total - n, t - (t - a) / span * n)); onView([s, s + n]); } else { const d = (e.deltaX || e.deltaY) / 600 * span, s = Math.max(0, Math.min(total - span, a + d)); onView([s, s + span]); } }; el.addEventListener("wheel", f, { passive: false }); return () => el.removeEventListener("wheel", f); });
  return <div className="wave" ref={box} style={{ height }} role="slider" tabIndex={0} aria-label={T("Position in {0}", track.title)} aria-valuemin={0} aria-valuemax={Math.round(total * 10) / 10} aria-valuenow={Math.round(time * 10) / 10}
    onKeyDown={e => { if (mine && (e.key === "ArrowLeft" || e.key === "ArrowRight")) { e.preventDefault(); player.seek(pl.time + (e.key === "ArrowLeft" ? -1 : 1) * (e.shiftKey ? .1 : 1)); } }}
    onPointerDown={e => { if (e.button) return; const s = at(e), el = e.currentTarget; el.setPointerCapture(e.pointerId); let moved = false; const m = (q: PointerEvent) => { const t = at(q); if (onSel && Math.abs(q.clientX - e.clientX) > 4) { moved = true; onSel([Math.min(s, t), Math.max(s, t)]); } }; const u = () => { el.removeEventListener("pointermove", m); if (!moved) { onSel?.(null); player.clearRange(); if (mine) player.seek(s); else player.toggle(track, s); } }; el.addEventListener("pointermove", m); el.addEventListener("pointerup", u, { once: true }); }}><canvas ref={cv} /></div>;
}
export function PlayBtn({ track, small }: { track: Track; small?: boolean }) {
  const on = usePlaying(track.path);
  return <button type="button" className={"play" + (on ? " on" : "") + (small ? " s" : "")} aria-label={on ? T("Pause {0}", track.title) : T("Play {0}", track.title)} onClick={() => player.toggle(track)}>{on ? <Pause size={small ? 12 : 15} /> : <Play size={small ? 12 : 15} style={{ marginLeft: 1 }} />}</button>;
}
export function Transport() {
  const p = usePlayer(); if (!p.track) return null;
  return <div className="transport"><PlayBtn track={p.track} /><div style={{ width: 170 }}><div className="clip">{p.track.title}</div><div className="clip dim sm">{p.track.sub}</div></div><div className="grow">{p.live ? <div className="row"><span className="livebar" role="progressbar" aria-label={T("Playing while the rest is being made")}><i style={{ width: `${Math.min(100, p.time / Math.max(.1, p.duration) * 100)}%` }} /></span><span className="mu sm" style={{ whiteSpace: "nowrap" }}>{T("Playing while the rest is being made")}</span></div> : <Waveform track={p.track} height={34} />}</div><span className="num mu sm" style={{ width: 92, textAlign: "right" }}>{dur(p.time)} / {dur(p.duration)}</span>
    <select aria-label={T("Playback speed")} style={{ width: 68 }} value={p.rate} onChange={e => player.rate(+e.target.value)}>{[.5, .75, .9, 1, 1.1, 1.25, 1.5, 2].map(r => <option key={r} value={r}>{r}×</option>)}</select>
    <span className="row gap4" style={{ width: 96 }}><Volume2 size={14} className="mu" /><input type="range" aria-label={T("Volume")} min={0} max={1} step={.02} value={p.volume} onChange={e => player.volume(+e.target.value)} /></span><Btn ghost small icon title={T("Close player")} onClick={() => player.stop()}><X size={14} /></Btn></div>;
}

// ---- Voice picker ----
export const CLIP_LABEL: Record<string, string> = { neutral: "Neutral conversation", story: "Storytelling", qa: "Questions and answers", everyday: "Everyday speech", phonetic: "Phonetically diverse", numbers: "Numbers, dates and names", range: "Emotional range", calm: "Calm", excited: "Excitement", humor: "Humour", whisper: "Whispering", soft: "Soft speech", laugh: "Laughter" };
/** The guide lives next to the source code, in both languages of the app. */
export const GuideButton = () => { const url = `https://github.com/bartekmnemo/local-ai-voice-studio/blob/main/docs/guide.${use(s => s.lang) === "pl" ? "pl" : "en"}.md`; return <Btn title={T("Opens in your web browser")} onClick={() => window.studio ? window.studio.openExternal(url) : window.open(url, "_blank", "noreferrer")}><BookOpen size={14} />{T("Short guide")}</Btn>; };
export const TYPE_LABEL: Record<string, string> = { designed: "Created", cloned: "Cloned", imported: "Imported", preset: "Preset" };
export const clean = (v: Voice) => v.refs.filter(r => r.kind === "clean");
export const master = (v: Voice) => clean(v).find(r => r.is_master) ?? clean(v)[0];
export function fits(v: Voice): Kind[] { if (v.type === "preset") return ["qwen_custom"]; const m = master(v); return !m ? [] : m.transcript.trim() ? ["qwen_base", "drama3"] : ["qwen_base"]; }
const ENGINE_BADGE: Record<string, string> = { qwen_base: "Qwen3", drama3: "Drama 3", qwen_custom: "Qwen3 preset" };
export const EngineBadges = ({ voice }: { voice: Voice }) => fits(voice).length ? <>{fits(voice).map(k => <Badge key={k}>{T(ENGINE_BADGE[k])}</Badge>)}</> : <Badge tone="warn">{T("Needs a recording")}</Badge>;
export function VoicePicker({ value, speaker, onChange, presets = true, compact, only }: { value: string | null; speaker?: string; onChange: (p: { voice?: Voice; speaker?: string }) => void; presets?: boolean; compact?: boolean; only?: Kind }) {
  const voices = use(s => s.voices), boot = use(s => s.boot)!, models = use(s => s.models), [open, setOpen] = useState(false), [q, setQ] = useState(""), [fav, setFav] = useState(false), [type, setType] = useState(""), [side, setSide] = useState({ right: false, up: false }), box = useRef<HTMLDivElement>(null);
  const cur = voices.find(v => v.id === value), sp = boot.catalog.speakers.find(s => s.id === speaker);
  useEffect(() => { if (!open) return; const f = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); }; document.addEventListener("mousedown", f); return () => document.removeEventListener("mousedown", f); }, [open]);
  const list = voices.filter(v => !v.archived && (!fav || v.favorite) && (!type || v.type === type) && (!only || fits(v).includes(only)) && (!q || [v.name, v.description, ...v.tags].join(" ").toLowerCase().includes(q.toLowerCase())));
  return <div ref={box} style={{ position: "relative" }} onKeyDown={e => { if (e.key === "Escape" && open) { e.stopPropagation(); setOpen(false); } }}>
    <button type="button" className="btn" aria-haspopup="listbox" aria-expanded={open} style={{ width: "100%", height: compact ? 32 : 50, justifyContent: "flex-start", gap: 10, padding: "0 10px" }} onClick={() => { const r = box.current!.getBoundingClientRect(); setSide({ right: r.left + 380 > innerWidth, up: r.bottom + 420 > innerHeight && r.top > 420 }); setOpen(!open); }}>
      {cur ? <Avatar voice={cur} size={compact ? 22 : 34} /> : sp ? <Avatar name={sp.label} id={sp.id} size={compact ? 22 : 34} /> : null}
      <span className="grow" style={{ textAlign: "left" }}><span className="clip" style={{ display: "block" }}>{cur?.name ?? sp?.label ?? <span className="mu">{T("Choose a voice")}</span>}</span>{!compact && (cur || sp) && <span className="dim sm clip" style={{ display: "block", lineHeight: 1.2 }}>{cur ? cur.description || T(TYPE_LABEL[cur.type]) : sp!.about}</span>}</span><ChevronDown size={15} className="mu" /></button>
    {open && <div className="pop" role="listbox" style={{ [side.up ? "bottom" : "top"]: "calc(100% + 4px)", [side.right ? "right" : "left"]: 0, width: "max(100%, 360px)", padding: 6 }}>
      <div className="row" style={{ padding: "2px 2px 6px" }}><input autoFocus type="search" placeholder={T("Search name, description or tag")} aria-label={T("Search voices")} value={q} onChange={e => setQ(e.target.value)} /><Btn icon on={fav} title={T("Favourites only")} aria-pressed={fav} onClick={() => setFav(!fav)}><Star size={14} /></Btn><select aria-label={T("Voice type")} style={{ width: 150 }} value={type} onChange={e => setType(e.target.value)}><option value="">{T("All types")}</option>{Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{T(v)}</option>)}</select></div>
      <div style={{ maxHeight: 330, overflow: "auto" }}>{list.map(v => { const m = master(v); return <div key={v.id} className="row gap4"><button type="button" role="option" aria-selected={v.id === value} className={"opt" + (v.id === value ? " on" : "")} disabled={!fits(v).length} onClick={() => { onChange({ voice: v }); setOpen(false); }}><Avatar voice={v} /><span className="grow"><span className="row gap4"><span className="clip">{v.name}</span>{v.favorite && <Star size={11} fill="currentColor" className="warnc" />}</span><span className="row gap4" style={{ marginTop: 2 }}><Badge>{T(TYPE_LABEL[v.type])}</Badge><EngineBadges voice={v} /></span></span></button>{m && <PlayBtn small track={{ path: m.path, title: v.name, sub: T("Main recording") }} />}</div>; })}
        {!list.length && <p className="mu sm" style={{ padding: 12 }}>{voices.length ? T("No voice matches this search.") : T("There are no voices yet. Create or clone one first.")}</p>}
        {presets && !fav && (!type || type === "preset") && (!only || only === "qwen_custom") && <><p className="dim sm" style={{ padding: "9px 10px 3px" }}>{T("Official Qwen3 preset speakers{0}", !models?.active.qwen_custom && T(" (needs the CustomVoice model)"))}</p>{boot.catalog.speakers.filter(s => !q || (s.label + s.about).toLowerCase().includes(q.toLowerCase())).map(s => <button type="button" key={s.id} role="option" aria-selected={s.id === speaker} className={"opt" + (s.id === speaker && !cur ? " on" : "")} disabled={!models?.active.qwen_custom} onClick={() => { onChange({ speaker: s.id }); setOpen(false); }}><Avatar name={s.label} id={s.id} size={28} /><span className="grow"><span>{s.label}</span><span className="dim sm clip" style={{ display: "block" }}>{s.about}</span></span></button>)}</>}
      </div></div>}</div>;
}
export function pickInto(d: Draft, p: { voice?: Voice; speaker?: string }): Draft {
  if (p.speaker) return { ...d, ref_id: null, kind: "qwen_custom", speaker: p.speaker, voice_id: null };
  const v = p.voice!, ok = fits(v), have = get().models?.active ?? {};
  if (v.type === "preset") return { ...d, ref_id: null, kind: "qwen_custom", speaker: v.preset_speaker, voice_id: null };
  const want = (v.engine as Kind) || d.kind, kind = ok.includes(want) && have[want] ? want : ok.find(k => have[k]) ?? ok[0];
  return { ...d, ref_id: d.voice_id === v.id ? d.ref_id : null, voice_id: v.id, speaker: "", kind, language: v.language in get().boot!.catalog.languages || kind === "drama3" ? v.language || "auto" : "auto", params: { ...d.params, ...(Object.keys(v.params).length ? { [engineOf(kind)]: v.params } : {}) } };
}
/** Extra clips of a voice, by mood. A clip chosen here is what the model listens to instead of the main recording. */
export function moods(v?: Voice | null): { id: string; label: string; off: boolean }[] {
  const main = v && master(v), seen: Record<string, number> = {};
  return !v || !main ? [] : v.refs.filter(r => r.id !== main.id).map(r => { const l = T(CLIP_LABEL[r.style] ?? r.style), n = seen[l] = (seen[l] ?? 0) + 1; return { id: r.id, label: n > 1 ? `${l} ${n}` : l, off: !r.transcript.trim() }; });
}
export function MoodPicker({ voice, kind, value, onChange }: { voice?: Voice | null; kind: Kind; value: string | null; onChange: (id: string | null) => void }) {
  const list = moods(voice); if (!list.some(m => m.id === value)) value = null; if (!list.length || kind === "qwen_custom") return null;
  return <div className="col gap4"><span className="lab">{T("Mood")}</span><div className="row wrap gap4" role="group" aria-label={T("Mood")}><button type="button" className={"chip" + (!value ? " on" : "")} aria-pressed={!value} onClick={() => onChange(null)}>{T("Normal")}</button>{list.map(m => { const off = m.off && kind === "drama3"; return <button type="button" key={m.id} className={"chip" + (value === m.id ? " on" : "")} aria-pressed={value === m.id} disabled={off} title={off ? T("Drama 3 needs the transcript of this clip") : undefined} onClick={() => onChange(m.id)}>{m.label}</button>; })}</div></div>;
}
export function EngineSelect({ draft, onChange }: { draft: Draft; onChange: (d: Draft) => void }) {
  const boot = use(s => s.boot)!, models = use(s => s.models), stats = use(s => s.stats), v = use(s => s.voices.find(x => x.id === draft.voice_id)), eng = use(s => s.engine);
  const ok = v ? fits(v) : draft.speaker ? ["qwen_custom"] : ["qwen_base", "drama3", "qwen_custom"], kinds: Kind[] = ["drama3", "qwen_base", "qwen_custom"];
  const inst = models?.installs.find(i => i.id === models.active[draft.kind]), comp = models?.components.find(c => c.id === inst?.detail.package) as Dict | undefined, need = comp?.vram_gb ?? (draft.kind === "drama3" ? 13.4 : 3), free = stats?.gpu ? stats.gpu.free_mb / 1024 : null, loaded = eng.kind === draft.kind;
  return <div className="col" style={{ gap: 8 }}><Select label={T("Model")} value={draft.kind} onChange={k => onChange({ ...draft, kind: k as Kind })} options={kinds.filter(k => ok.includes(k)).map(k => [k, boot.catalog.kinds[k].label + (models?.active[k] ? "" : T(" (not installed)"))])} />
    {!models?.active[draft.kind] ? <Note tone="warn">{T("This model is not installed.")} <button type="button" className="btn small" style={{ marginLeft: 6 }} onClick={() => go("models")}>{T("Open Models")}</button></Note>
      : stats && !stats.gpu ? null : <p className="help">{T("Uses about {0} GB of GPU memory{1}", need, loaded ? T("; it is loaded now.") : free != null ? T("; {0} GB is free{1}", free.toFixed(1), eng.kind ? T(", plus what the current model releases.") : ".") : ".")}</p>}
    {!loaded && !eng.kind && free != null && models?.active[draft.kind] && free < need * .85 && <Note tone="warn">{T("Other programs are using much of the GPU memory. Loading may fail until they are closed.")}</Note>}</div>;
}
export function LanguageSelect({ draft, onChange }: { draft: Draft; onChange: (d: Draft) => void }) {
  const boot = use(s => s.boot)!;
  if (draft.kind === "drama3") return <Select label={T("Language")} value="auto" disabled options={{ auto: T("Detected from the text") }} onChange={() => { }} help={T("Drama 3 has no language setting. It reads the language from the script.")} />;
  return <Select label={T("Language")} value={draft.language in boot.catalog.languages ? draft.language : "auto"} onChange={language => onChange({ ...draft, language })} options={boot.catalog.languages} help={T("Qwen3-TTS supports these 10 languages. For others, use Drama 3.")} />;
}

// ---- Script editor ----
const TOKEN = /(\[[^\[\]\n]{1,300}\])|(<\/?(?:whisper|emphasis|soft|fast|slow|stress|forceful|french|spanish|german|japanese|chinese|korean|italian)>)|(\{pause\s+[\d.]+\s*m?s\})|(<\|[^|<>]{1,40}\|>)/gi;
export function highlight(t: string, tags = true): ReactNode[] {
  const out: ReactNode[] = []; let i = 0;
  for (const m of t.matchAll(TOKEN)) { out.push(t.slice(i, m.index)); const c = m[1] ? "t-dir" : m[2] ? "t-pair" : m[3] ? "t-app" : "t-tok"; out.push(<span key={m.index} className={c + (!tags && !m[3] ? " t-off" : "")}>{m[0]}</span>); i = m.index! + m[0].length; }
  out.push(t.slice(i)); return out;
}
export interface EditorApi { insert(cap: Pick<Cap, "mode" | "insert">): void; replace(t: string): void; focus(): void; selection(): string; range(): [number, number] }
export function ScriptEditor({ value, onChange, kind, raw, height, placeholder, api: apiRef, label = T("Script"), onRun, rows }: { value: string; onChange: (v: string) => void; kind: Kind; raw?: boolean; height?: number; placeholder?: string; api?: React.MutableRefObject<EditorApi | null>; label?: string; onRun?: () => void; rows?: number }) {
  const ta = useRef<HTMLTextAreaElement>(null), pre = useRef<HTMLPreElement>(null);
  // insertText keeps the browser's own undo history, so Ctrl+Z and Ctrl+Y cover tags too.
  const type = (t: string) => { if (!document.execCommand("insertText", false, t)) { const e = ta.current!; e.setRangeText(t, e.selectionStart, e.selectionEnd, "end"); onChange(e.value); } };
  useEffect(() => { if (apiRef) apiRef.current = {
    insert(c) { const e = ta.current!; e.focus(); const { selectionStart: s, selectionEnd: n } = e; if (c.mode === "pair") { const [a, z] = c.insert.split("|"), body = value.slice(s, n); type(a + body + z); if (!body) e.setSelectionRange(s + a.length, s + a.length); } else { const at = s; e.setSelectionRange(at, at); const before = at && !/\s/.test(value[at - 1]) ? " " : "", after = value[at] && /\s/.test(value[at]) ? "" : " "; type(before + c.insert + after); } },
    replace(t) { const e = ta.current!; e.focus(); e.select(); type(t); }, focus() { ta.current?.focus(); }, selection: () => value.slice(ta.current?.selectionStart, ta.current?.selectionEnd), range: () => [ta.current?.selectionStart ?? 0, ta.current?.selectionEnd ?? 0] }; });
  return <div className={"editor" + (raw ? " raw" : "")} style={{ "--h": (height ?? 190) + "px" } as CSSProperties}><pre ref={pre} aria-hidden>{raw ? value : highlight(value, kind === "drama3")}{"\n"}</pre>
    <textarea ref={ta} aria-label={label} value={value} rows={rows} spellCheck={!raw} placeholder={placeholder} onChange={e => onChange(e.target.value)} onScroll={e => { pre.current!.scrollTop = e.currentTarget.scrollTop; }} onKeyDown={e => { if (e.key === "Enter" && e.ctrlKey) { e.preventDefault(); onRun?.(); } }} /></div>;
}
export const CLASS_TONE: Record<string, string> = { native: "ok", instruction: "info", processing: "", experimental: "warn", unsupported: "bad" };
export function usePreview(body: Dict | null): { data: Dict | null; error: string | null } {
  const [r, setR] = useState<{ data: Dict | null; error: string | null }>({ data: null, error: null }), key = JSON.stringify(body);
  useEffect(() => { if (!body) return setR({ data: null, error: null }); let on = true; const t = setTimeout(() => api("/preview", JSON.parse(key)).then(data => on && setR({ data, error: null }), e => on && setR({ data: null, error: e.message })), 250); return () => { on = false; clearTimeout(t); }; }, [key]);
  return r;
}

// ---- Export ----
export function ExportOptions({ value, onChange }: { value: Dict; onChange: (v: Dict) => void }) {
  const boot = use(s => s.boot)!, p = (x: Dict) => onChange({ ...value, ...x }), lossy = ["mp3", "m4a", "opus"].includes(value.format);
  return <><div className="col gap4"><span className="lab">{T("What is it for?")}</span><div className="row wrap" role="group" aria-label={T("What is it for?")}>{boot.export.presets.map(x => <button type="button" key={x.id} className="chip" title={x.about} onClick={() => onChange({ template: value.template, metadata: value.metadata, ...x.options })}>{x.label}</button>)}</div></div>
    <Select label={T("Format")} value={value.format} onChange={format => p({ format })} options={Object.entries(boot.export.formats).map(([k, v]) => [k, v.label])} />
    <details><summary>{T("Detailed settings")}</summary><div className="two"><Select label={T("Sample rate")} value={String(value.sample_rate ?? "")} onChange={v => p({ sample_rate: v ? +v : undefined })} options={[["", T("Same as the recording")], ...[16000, 22050, 24000, 44100, 48000, 96000].map(r => [String(r), T("{0} kHz", r / 1000)] as [string, string])]} />
      {lossy ? <Select label={T("Bitrate")} value={String(value.bitrate ?? (value.format === "opus" ? 64 : 192))} onChange={v => p({ bitrate: +v })} options={[32, 48, 64, 96, 128, 192, 256, 320].map(r => [String(r), T("{0} kbps", r)])} /> : <Select label={T("Bit depth")} value={String(value.bit_depth ?? 16)} onChange={v => p({ bit_depth: +v })} options={[["16", "16-bit"], ["24", "24-bit"], ...(value.format === "wav" ? [["32", T("32-bit float")] as [string, string]] : [])]} />}
      <Select label={T("Channels")} value={String(value.channels ?? "")} onChange={v => p({ channels: v ? +v : undefined })} options={{ "": T("Same as the recording"), 1: T("Mono"), 2: T("Stereo") }} />
      <Num label={T("Loudness target")} unit="LUFS" empty={T("Unchanged")} value={value.lufs ?? null} min={-40} max={-5} onChange={lufs => p({ lufs: lufs ?? undefined, peak_db: undefined })} />
      <Num label={T("True peak limit")} unit="dBTP" value={value.true_peak ?? -1} min={-20} max={0} step={.5} onChange={true_peak => p({ true_peak })} help={value.lufs == null ? T("Used with a loudness target.") : undefined} /></div></details></>;
}
export function SpecLine({ s }: { s: Dict }) { return <span className="num">{T("{0} · {1} · {2} kHz{3} · {4} · peak {5} dBFS · {6} · {7}", dur(s.duration), String(s.codec).replace(/^pcm_.*/, "pcm").toUpperCase(), s.sample_rate / 1000, s.bit_depth ? T(" · {0}-bit", s.bit_depth) : s.bit_rate ? T(" · {0} kbps", Math.round(s.bit_rate / 1000)) : "", s.channels === 1 ? T("mono") : T("stereo"), s.peak_db ?? "–", s.lufs != null ? T("{0} LUFS", s.lufs) : T("loudness not measurable"), bytes(s.size))}</span>; }
export function ExportDialog({ gens, path, name: given, dialogue, onClose }: { gens?: Gen[]; path?: string; name?: string; dialogue?: boolean; onClose: () => void }) {
  const boot = use(s => s.boot)!, projects = use(s => s.projects), [o, setO] = usePersisted<Dict>("export", boot.settings.export), pr = projects.find(p => p.id === gens?.[0]?.project_id), [folder, setFolder] = useState(pr ? pr.folder + "\\exports" : boot.settings["ui.export_folder"] || ""), [name, setName] = useState(given ?? ""), [busy, setBusy] = useState(false), [done, setDone] = useState<Dict | null>(null), [stems, setStems] = useState(true), [lines, setLines] = useState(true), [srt, setSrt] = usePersisted("export.srt", false), separate = !!gens?.[0]?.segments.length;
  const run = async () => { setBusy(true); const r = await attempt(() => dialogue ? api(`/generations/${gens![0].id}/export-dialogue`, { folder: folder || undefined, name: name || undefined, options: o, stems, lines }) : api("/export", { generation_ids: gens?.map(g => g.id), path, folder: folder || undefined, name: name || undefined, options: o, subtitles: !!gens && srt })); setBusy(false); if (r) setDone(r); };
  if (done) { const files: any[] = done.files, first = typeof files[0] === "string" ? files[0] : files[0].file; return <Modal title={T("File saved")} onClose={onClose} footer={<><Reveal path={first} label={T("Show in Explorer")} /><Btn pri onClick={onClose}>{T("Done")}</Btn></>}>{files.slice(0, 40).map((f, i) => typeof f === "string" ? <div key={i} className="mono sel pre">{f}</div> : <div key={i}><div className="mono sel pre">{f.file}</div><div className="mu sm"><SpecLine s={f} /></div>{f.notes.map((n: string) => <div key={n} className="warnc sm">{Tb(n)}</div>)}</div>)}</Modal>; }
  return <Modal title={dialogue ? T("Save this dialogue") : gens && gens.length > 1 ? T("Save {0} recordings", gens.length) : T("Save as a file")} onClose={onClose} width={620} footer={<><Btn onClick={onClose}>{T("Cancel")}</Btn><Btn pri disabled={busy} onClick={run}>{busy ? T("Saving…") : T("Save")}</Btn></>}>
    <ExportOptions value={o} onChange={setO} /><PathField label={T("Save to")} value={folder} onChange={setFolder} help={folder ? undefined : T("Left empty, the file goes to the exports folder of this app.")} />
    {dialogue ? <><Text label={T("Folder name")} value={name} onChange={setName} placeholder={T("Dialogue with date and time")} />{separate ? <div className="col gap4"><Check label={T("Separate track for each speaker")} checked={stems} onChange={setStems} /><Check label={T("Every line as its own file")} checked={lines} onChange={setLines} /><p className="help">{T("The transcript, subtitles (SRT) and timing data (JSON) are always included.")}</p></div> : <Note>{T("This scene was made in one piece, so only the full audio and transcript can be exported.")}</Note>}</>
      : gens && gens.length > 1 ? <Text label={T("File names")} value={o.template ?? ""} onChange={template => setO({ ...o, template })} help={T("Placeholders: {voice} {date} {time} {engine} {seed} {text} {index}")} /> : <Text label={T("File name")} value={name} onChange={setName} placeholder={gens?.[0]?.voice_name ? T("{0} with date and time", gens[0].voice_name) : T("Chosen automatically")} />}
    {!dialogue && !!gens && <Check label={T("Also subtitles (SRT)")} checked={srt} onChange={setSrt} />}
    <details><summary>{T("Metadata")}</summary><div className="two">{(["title", "artist", "album", "comment"] as const).map(k => <Text key={k} label={k[0].toUpperCase() + k.slice(1)} value={o.metadata?.[k] ?? ""} onChange={v => setO({ ...o, metadata: { ...o.metadata, [k]: v } })} />)}</div></details></Modal>;
}

// ---- One recording ----
export const draftFrom = (g: Gen): Partial<Draft> => { const p = g.params; return { kind: p.kind, voice_id: p.voice_id ?? null, speaker: p.speaker ?? "", language: p.language ?? "auto", text: g.clean_text, instruct: p.instruct ?? "", params: { [engineOf(p.kind)]: p.params ?? {} }, seed: g.seed, limit: p.limit ?? null, gap_ms: p.gap_ms ?? 120, crossfade_ms: p.crossfade_ms ?? 0, continuity: !!p.continuity, all_refs: !!p.all_refs, ref_id: p.ref_id ?? null, raw: !!p.raw, skip_lexicon: !!p.skip_lexicon, project_id: g.project_id }; };
export function GenCard({ gen, onChange, onSaveVoice, extra, label }: { gen: Gen; onChange?: (g: Gen | null) => void; onSaveVoice?: () => void; extra?: ReactNode; label?: string }) {
  const [exp, setExp] = useState(false), [del, setDel] = useState(false), [parts, setParts] = useState(false), [proj, setProj] = useState(false), pl = usePlayer();
  const title = label ?? (gen.voice_name || (gen.kind === "design" ? T("New voice") : T("Recording"))), track = { path: gen.file, title, sub: gen.clean_text.slice(0, 90) }, hit = gen.params.reached_limit || gen.segments.some(s => s.reached_limit);
  return <div className={"take" + (pl.track?.path === gen.file ? " cur" : "")}><PlayBtn track={track} /><div style={{ minWidth: 0 }}><Waveform track={track} height={40} /></div><span className="num mu sm">{dur(gen.duration)}</span>
    <div className="foot"><span className="grow" style={{ minWidth: 200, flexBasis: 200 }}><span className="clip" style={{ display: "block" }} title={gen.clean_text}><b style={{ fontWeight: 600 }}>{title}</b> <span className="mu">{gen.clean_text}</span></span><span className="dim sm clip num" style={{ display: "block" }} title={[gen.model_file?.replace(/\.gguf/g, ""), gen.seed != null && T("seed {0}", gen.seed)].filter(Boolean).join(" · ") || undefined}>{when(gen.created)}{gen.model_file && ` · ${gen.engine === "drama3" ? "Drama 3" : "Qwen3-TTS"}`}</span></span>
      {hit && <Badge tone="warn" title={T("The model reached its length limit. The end may be cut off or contain extra sound.")}>{T("Length limit reached")}</Badge>}{gen.missing && <Badge tone="bad">{T("File missing")}</Badge>}{extra}
      <span className="row gap4"><Btn ghost small icon on={gen.favorite} title={gen.favorite ? T("Remove from favourites") : T("Add to favourites")} onClick={async () => { const g = await attempt(() => api(`/generations/${gen.id}`, { favorite: gen.favorite ? 0 : 1 }, "PATCH")); if (g) onChange?.(g); }}><Star size={14} fill={gen.favorite ? "currentColor" : "none"} /></Btn>
        {onSaveVoice && <Btn small pri onClick={onSaveVoice}><UserPlus size={13} />{T("Save voice")}</Btn>}{gen.segments.length > 0 && <Btn ghost small onClick={() => setParts(!parts)} aria-expanded={parts} title={T("Fix a single word, change the text or make it again")}><PenLine size={13} />{(n => n === 1 ? T("Fix") : gen.kind === "dialogue" ? T("Fix ({0} lines)", n) : T("Fix ({0} parts)", n))(gen.segments.filter(s => s.file).length)}</Btn>}
        {gen.kind === "tts" && <Btn ghost small icon title={T("Use this text and its settings again")} onClick={() => go("tts", { draft: draftFrom(gen) })}><RefreshCw size={14} /></Btn>}<Btn ghost small icon title={T("Trim or edit")} onClick={() => go("editor", { gen })}><Scissors size={14} /></Btn><Btn ghost small icon title={T("Add to a project")} onClick={() => setProj(true)}><FolderInput size={14} /></Btn><Btn small onClick={() => setExp(true)}><Download size={13} />{T("Save file")}</Btn><Btn ghost small icon title={T("Delete")} onClick={() => setDel(true)}><Trash2 size={14} /></Btn></span></div>
    {parts && <div style={{ gridColumn: "1/4" }}><Parts gen={gen} onChange={onChange} /></div>}
    {exp && <ExportDialog gens={[gen]} dialogue={gen.kind === "dialogue"} onClose={() => setExp(false)} />}{proj && <ProjectDialog gens={[gen]} onClose={() => setProj(false)} onDone={onChange} />}
    {del && <Confirm title={T("Delete this recording?")} action={T("Delete")} danger onClose={() => setDel(false)} onYes={async () => { if (pl.track?.path === gen.file) player.stop(); if (await attempt(() => api(`/generations/${gen.id}`, undefined, "DELETE"))) onChange?.(null); }}><p>{T("The audio file and its parts will be permanently deleted.")}</p></Confirm>}</div>;
}
export function ProjectDialog({ gens, onClose, onDone }: { gens: Gen[]; onClose: () => void; onDone?: (g: Gen) => void }) {
  const projects = use(s => s.projects), [name, setName] = useState("");
  const put = (project_id: string | null) => attempt(async () => { for (const g of gens) onDone?.(await api(`/generations/${g.id}`, { project_id }, "PATCH")); load.projects(); onClose(); }, project_id ? T("Added to the project.") : T("Removed from the project."));
  return <Modal title={T("Add to a project")} onClose={onClose} width={420}>{projects.map(p => <Btn key={p.id} style={{ justifyContent: "flex-start" }} on={gens[0].project_id === p.id} onClick={() => put(p.id)}><span className="clip">{p.name}</span></Btn>)}{gens[0].project_id && <Btn ghost onClick={() => put(null)}>{T("Remove from its project")}</Btn>}<div className="row" style={{ alignItems: "flex-end" }}><div className="grow"><Text label={T("New project")} value={name} onChange={setName} placeholder={T("Project name")} /></div><Btn disabled={!name.trim()} onClick={async () => { const p = await attempt(() => api("/projects", { name })); if (p) put(p.id); }}>{T("Create")}</Btn></div></Modal>;
}
interface Spot { part: number; a: number; b: number; text: string }
/** The text of one part with every word clickable. Drag, or hold Shift, to take several words. */
function Words({ text, spot, onPick }: { text: string; spot: Spot | null; onPick: (a: number, b: number) => void }) {
  const words = useMemo(() => { const out: { a: number; b: number; word: boolean; tag?: ReactNode }[] = []; let at = 0;
    const plain = (t: string, from: number) => { for (const x of new Intl.Segmenter(undefined, { granularity: "word" }).segment(t)) { const last = out[out.length - 1], a = from + x.index; if (x.isWordLike) out.push({ a, b: a + x.segment.length, word: true }); else if (last && !last.word && !last.tag) last.b = a + x.segment.length; else out.push({ a, b: a + x.segment.length, word: false }); } };
    for (const m of text.matchAll(TOKEN)) { plain(text.slice(at, m.index), at); out.push({ a: m.index!, b: m.index! + m[0].length, word: false, tag: highlight(m[0]) }); at = m.index! + m[0].length; } plain(text.slice(at), at); return out; }, [text]);
  const from = useRef<{ a: number; b: number } | null>(null), take = (w: { a: number; b: number }) => { const f = from.current ?? w; onPick(Math.min(f.a, w.a), Math.max(f.b, w.b)); };
  useEffect(() => { const up = () => { from.current = null; }; addEventListener("pointerup", up); return () => removeEventListener("pointerup", up); }, []);
  return <div className="words">{words.map(w => w.word ? <button type="button" key={w.a} className={spot && w.a >= spot.a && w.b <= spot.b ? "on" : ""} aria-pressed={!!spot && w.a >= spot.a && w.b <= spot.b}
    onPointerDown={e => { if (e.button) return; from.current = e.shiftKey && spot ? { a: spot.a, b: spot.b } : w; take(w); }} onPointerEnter={e => { if (e.buttons === 1 && from.current) take(w); }} onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); from.current = e.shiftKey && spot ? { a: spot.a, b: spot.b } : w; take(w); from.current = null; } }}>{text.slice(w.a, w.b)}</button> : <span key={w.a}>{w.tag ?? text.slice(w.a, w.b)}</span>)}</div>;
}
function FixBox({ spot, onText, onFix, onClose }: { spot: Spot; onText: (t: string) => void; onFix: () => void; onClose: () => void }) {
  const box = useRef<HTMLDivElement>(null); useEffect(() => { box.current?.scrollIntoView({ block: "nearest" }); }, []);
  return <div className="fixbox" ref={box}><label className="grow col gap4"><span className="lab">{T("It should say")}</span><input type="text" value={spot.text} onChange={e => onText(e.target.value)} onKeyDown={e => { if (e.key === "Enter") onFix(); if (e.key === "Escape") onClose(); }} /></label><Btn pri onClick={onFix}>{T("Fix it")}</Btn><Btn onClick={onClose}>{T("Cancel")}</Btn><p className="help">{T("Write another word, or leave it to hear the same one said again. If a name is read wrongly, write it the way it sounds. Drag across the text to take several words.")}</p></div>;
}
export function Parts({ gen, onChange }: { gen: Gen; onChange?: (g: Gen) => void }) {
  const jobs = use(s => s.jobs), [edit, setEdit] = useState<number | null>(null), [text, setText] = useState(""), [spot, setSpot] = useState<Spot | null>(null);
  const fix = async () => { const { part, a, b, text: t } = spot!; if (await attempt(() => submit("segment", { generation_id: gen.id, index: part, fix: { start: a, end: b, text: t.trim() } }, { title: T("Fix: {0}", t.trim() || gen.segments[part].text.slice(a, b)) }))) setSpot(null); };
  const running = (i: number) => jobs.find(j => j.type === "segment" && j.payload.generation_id === gen.id && j.payload.index === i && ["pending", "loading", "generating", "processing", "saving"].includes(j.status));
  const key = jobs.filter(j => j.type === "segment" && j.payload.generation_id === gen.id && j.status === "completed").length, first = useRef(key);
  useEffect(() => { if (key !== first.current) { first.current = key; api(`/generations?ids=${gen.id}`).then(r => r.items[0] && onChange?.(r.items[0])); } }, [key]);
  const redo = (i: number, t?: string) => attempt(() => submit("segment", { generation_id: gen.id, index: i, text: t }, { title: T("Redo part {0}", i + 1) }));
  return <div className="list"><p className="help" style={{ padding: "4px 0" }}>{T("Click the word that sounds wrong. Only that place is said again, and the rest stays as it is.")}</p>{gen.segments.map((s, i) => s.file && <div className="item" key={i} style={{ alignItems: "flex-start" }}><PlayBtn small track={{ path: s.file, title: T("Part {0}", i + 1), sub: s.text.slice(0, 80) }} /><div className="grow col gap4">{edit === i ? <><textarea aria-label={T("Text of this part")} rows={3} value={text} onChange={e => setText(e.target.value)} /><span className="row"><Btn small pri disabled={!text.trim()} onClick={() => { redo(i, text); setEdit(null); }}>{T("Generate")}</Btn><Btn small onClick={() => setEdit(null)}>{T("Cancel")}</Btn></span></> : <div>{s.voice_name && <b style={{ fontWeight: 600 }}>{s.voice_name}: </b>}<Words text={s.text} spot={spot?.part === i ? spot : null} onPick={(a, b) => !running(i) && setSpot({ part: i, a, b, text: s.text.slice(a, b) })} /></div>}
    {spot?.part === i && edit !== i && !running(i) && <FixBox spot={spot} onText={text => setSpot({ ...spot, text })} onFix={fix} onClose={() => setSpot(null)} />}
    <span className="row wrap dim sm num">{T("{0}–{1} · seed {2}", dur(s.start), dur(s.end), s.seed)}{s.reached_limit && <Badge tone="warn">{T("Length limit reached")}</Badge>}{s.takes.length > 1 && s.takes.map((t, k) => <button type="button" key={k} className={"chip" + (t.file === s.file ? " on" : "")} style={{ height: 20 }} onClick={async () => { const g = await attempt(() => api(`/generations/${gen.id}/take`, { index: i, take: k })); if (g) onChange?.(g); }}>{T("Take {0}", k + 1)}</button>)}</span></div>
    {running(i) ? <Badge tone="info">{running(i)!.stage || T("Working…")}</Badge> : <span className="row gap4"><Btn ghost small onClick={() => { setSpot(null); setEdit(i); setText(s.text); }} title={T("Change the whole text of this part")}>{T("Edit")}</Btn><Btn small onClick={() => redo(i)} title={T("Generates only this part again with a new seed")}><RefreshCw size={12} />{T("Redo")}</Btn></span>}</div>)}</div>;
}
export function useGens(initial: Gen[] = []) {
  const [list, setList] = useState<Gen[]>(initial);
  const patch = useCallback((id: string) => (g: Gen | null) => setList(l => g ? l.map(x => x.id === id ? { ...x, ...g } : x) : l.filter(x => x.id !== id)), []);
  return { list, setList, patch };
}
export const copy = (t: string) => navigator.clipboard.writeText(t).then(() => toast(T("Copied."), "ok"), () => toast(T("Copying is blocked."), "error"));
export function InputPreview({ draft }: { draft: Draft }) {
  const body = useMemo(() => draft.text.trim() ? { ...draft, params: undefined, limit: draft.limit || undefined, voice_id: draft.kind === "qwen_custom" ? null : draft.voice_id } : null, [draft]), { data, error } = usePreview(body);
  if (!body) return <p className="dim sm">{T("Write a script to see exactly what the model will receive.")}</p>;
  if (error) return <Note tone="bad">{error}</Note>; if (!data) return <p className="dim sm">{T("Preparing…")}</p>;
  return <div className="col" style={{ gap: 8 }}>{data.warnings.map((w: string) => <Note key={w} tone="warn">{Tb(w)}</Note>)}{data.instruct && <div><span className="lab">{T("Instruction")}</span><div className="mono pre sel">{data.instruct}</div></div>}
    {data.segments.map((s: Dict, i: number) => <div key={i} className="mono pre sel" style={{ background: "var(--bg)", padding: "7px 10px", borderRadius: 5 }}>{data.segments.length > 1 && <span className="dim">{i + 1}  </span>}{highlight(s.text)}{s.pause_after > 0 && <span className="t-app"> {T("+ {0} ms silence", s.pause_after)}</span>}</div>)}
    {data.changes.length > 0 && <p className="help">{T("Pronunciation: {0}", data.changes.join("; "))}</p>}{data.removed.length > 0 && <p className="help">{T("Left out: {0}", data.removed.join(" "))}</p>}<div><Btn ghost small onClick={() => copy(data.segments.map((s: Dict) => s.text).join("\n"))}><Copy size={12} />{T("Copy")}</Btn></div></div>;
}
export function Estimate({ draft }: { draft: Draft }) {
  const t = draft.text.replace(TOKEN, " ").replace(/\s+/g, " ").trim(), cjk = (t.match(/[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]/g) ?? []).length, sec = cjk / 4.6 + (t.length - cjk) / 14.5;
  if (!t) return <span />;
  return <span className="dim sm num">{T("{0} characters · {1} words · about {2}", t.length, t.split(" ").length, sec < 60 ? `${Math.round(sec)} s` : dur(sec).split(".")[0] + " min")}</span>;
}
export const Seeds = ({ draft, onChange }: { draft: { seed: number | null }; onChange: (seed: number | null) => void }) => <div className="row" style={{ alignItems: "flex-end" }}><div><span className="lab" style={{ display: "block", marginBottom: 4 }}>{T("Seed")}</span><Seg label={T("Seed mode")} value={draft.seed == null ? "random" : "fixed"} onChange={v => onChange(v === "random" ? null : Math.floor(Math.random() * 2 ** 31))} options={[{ id: "random", label: T("Random") }, { id: "fixed", label: T("Fixed") }]} /></div>{draft.seed != null && <div className="grow"><Num label={T("Seed value")} value={draft.seed} min={0} max={2147483647} onChange={v => onChange(v ?? 0)} /></div>}</div>;
export const capSupport = (c: Cap, k: Kind) => c.support[capKey(k)];
