import { N, T } from "../i18n";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent as PE } from "react";
import { ArrowLeft, ArrowRight, ClipboardPaste, Copy, CopyPlus, Download, Magnet, Maximize2, Mic2, Pause, Play, Plus, Redo2, Save, Scissors, SplitSquareHorizontal, Trash2, Undo2, Upload, Volume2, X, ZoomIn, ZoomOut } from "lucide-react";
import { api, attempt, dur, flushers, go, toast, uid, use, usePersisted, when } from "../store";
import type { Dict, Gen } from "../types";
import { ExportDialog, PlayBtn } from "../components";
import { endOf, fades, len, mixer, spoken, type Clip, type TrackRow } from "../mixer";
import { addFx, cutRange, dropFx, inside, makeRoom, removeClips, settle, shift, shortenPauses, splitAt, TINY, trimQuiet, type Peaks } from "../cuts";
import { usePlayer } from "../player";
import { Btn, Check, Confirm, Empty, Head, Modal, Note, Select, Slider } from "../ui";

interface Origin { kind: "gen" | "script" | "book"; id: string; chapter?: string; name?: string }
interface Doc { id: string; name: string; project_id: string | null; tracks: TrackRow[]; clips: Clip[]; known?: string[]; origin?: Origin }
type Shot = Pick<Doc, "tracks" | "clips">;
interface Range { a: number; b: number; rows: [number, number] }

const TINTS = ["#74b9a9", "#8fa9dc", "#d3a35f", "#c593c4", "#aab567", "#d58f78", "#6fb3cf", "#a79be0"], RULER = 24, HEADW = 176, BAR = 17;
const tint = (i: number) => TINTS[i % TINTS.length];
const trackName = (t: TrackRow, i: number, o?: Origin) => t.name === "?" ? T("Unknown person") : t.name === "+" ? T("Other characters") : t.name || (o && o.kind !== "gen" && !i ? T("Narrator") : T("Track {0}", i + 1));
const db = (x: number) => T("{0}{1} dB", x > 0 ? "+" : "", x), clock = (t: number) => { const h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), s = (t % 60).toFixed(2).padStart(5, "0"); return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`; };

// ---- Effects a user can choose ----
interface Knob { k: string; label: string; min: number; max: number; step: number; at: number; show: (v: number) => string }
interface Fx { op: string; label: string; help: string; knobs: Knob[] }
const pct = (v: number) => `${Math.round(v * 100)}%`, secs = (v: number) => `${v} s`, times = (v: number) => `${v.toFixed(2)}×`;
const FX: Fx[] = [
  { op: "denoise", label: "Noise reduction", help: "Takes away steady hiss and hum.", knobs: [{ k: "db", label: "Strength", min: 3, max: 40, step: 1, at: 12, show: v => T("{0} dB", v) }] },
  { op: "highpass", label: "Remove rumble", help: "Cuts very low sounds, such as knocks on a table.", knobs: [{ k: "hz", label: "Below", min: 20, max: 300, step: 5, at: 80, show: v => T("{0} Hz", v) }] },
  { op: "deess", label: "Softer “s” sounds", help: "For a voice that hisses on s and sh.", knobs: [{ k: "amount", label: "Strength", min: .1, max: 1, step: .05, at: .5, show: pct }] },
  { op: "compress", label: "Even and close", help: "Quiet words get louder and loud ones softer, like on the radio.", knobs: [{ k: "amount", label: "Strength", min: 1, max: 10, step: .5, at: 4, show: v => String(v) }] },
  { op: "bass", label: "Low tones", help: "More makes a voice warmer.", knobs: [{ k: "db", label: "Change", min: -12, max: 12, step: .5, at: 4, show: db }] },
  { op: "treble", label: "High tones", help: "More makes a voice clearer.", knobs: [{ k: "db", label: "Change", min: -12, max: 12, step: .5, at: 3, show: db }] },
  { op: "reverb", label: "Echo of a room", help: "From a small room to a church.", knobs: [{ k: "amount", label: "Strength", min: .05, max: 1, step: .05, at: .25, show: pct }, { k: "seconds", label: "Size", min: .2, max: 6, step: .1, at: 1, show: secs }] },
  { op: "echo", label: "Repeating echo", help: "Words come back, as in the mountains.", knobs: [{ k: "amount", label: "Strength", min: .05, max: .9, step: .05, at: .35, show: pct }, { k: "seconds", label: "Time between repeats", min: .05, max: 2, step: .05, at: .35, show: secs }] },
  { op: "phone", label: "Telephone", help: "As if from a phone or an old radio.", knobs: [] },
  { op: "lowpass", label: "Behind a wall", help: "Dull and muffled.", knobs: [{ k: "hz", label: "Above", min: 300, max: 8000, step: 100, at: 900, show: v => T("{0} Hz", v) }] },
  { op: "stretch", label: "Pace", help: "Faster or slower. The voice stays the same.", knobs: [{ k: "ratio", label: "Speed", min: .5, max: 2, step: .01, at: 1.1, show: times }] },
  { op: "pitch", label: "Higher or lower voice", help: "The pace stays the same.", knobs: [{ k: "semitones", label: "Change", min: -12, max: 12, step: .5, at: -2, show: v => T("{0}{1} semitones", v > 0 ? "+" : "", v) }] },
  { op: "speed", label: "Tape speed", help: "Changes the pace and the pitch together.", knobs: [{ k: "ratio", label: "Speed", min: .5, max: 2, step: .01, at: .9, show: times }] },
  { op: "reverse", label: "Backwards", help: "Plays from the end.", knobs: [] }];
/** Steps kept from edits made before version 1.5, and the cut that belongs to an effect. */
const OLD: Record<string, string> = { trim: "Cut", delete: "Cut", mute: "Silence", silence: "Silence", insert: "Joined recording", fade_in: "Fade in", fade_out: "Fade out", gain: "Volume", normalize_peak: "Volume", normalize_lufs: "Volume", resample: "Quality", channels: "Mono or stereo", trim_silence: "Quiet ends removed" };
const fxName = (op: string) => T(FX.find(f => f.op === op)?.label ?? OLD[op] ?? op);

// ---- Waveforms ----
const waves = new Map<string, Peaks & { big?: { max: number[]; min: number[] } }>(), asked = new Set<string>();
/** Loads the shapes of the clips that are on screen, a few at a time. */
function useWaves(files: string[]) {
  const [n, setN] = useState(0), key = files.join("|"), alive = useRef(true); useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { let on = true; const list = files.filter(f => !waves.has(f) && !asked.has(f)); const one = async () => { for (let f; (f = list.shift());) { if (!on) return; asked.add(f); try { waves.set(f, await api("/peaks?path=" + encodeURIComponent(f))); if (alive.current) setN(x => x + 1); } catch { /* drawn as an empty clip */ } finally { asked.delete(f); } } }; for (let i = 0; i < 4; i++) one(); return () => { on = false; }; }, [key]);
  return n;
}
const allWaves = async (clips: Clip[]) => { const list = [...new Set(clips.filter(c => !c.missing).map(c => c.file))].filter(f => !waves.has(f)); await Promise.all(Array.from({ length: 4 }, async () => { for (let f; (f = list.shift());) waves.set(f, await api("/peaks?path=" + encodeURIComponent(f))); })); };
/** The highest and lowest point of every 32 blocks, so that a long clip can be drawn quickly from far away. */
const coarse = (p: Peaks & { big?: { max: number[]; min: number[] } }) => p.big ??= { max: Array.from({ length: Math.ceil(p.max.length / 32) }, (_, i) => p.max.slice(i * 32, i * 32 + 32).reduce((a, b) => Math.max(a, b), 0)), min: Array.from({ length: Math.ceil(p.min.length / 32) }, (_, i) => p.min.slice(i * 32, i * 32 + 32).reduce((a, b) => Math.min(a, b), 0)) };

let board: { clips: Clip[]; rows: Map<string, number>; size: number } | null = null; // copied clips, kept while the app is open

// ---- Choosing what to edit ----
export function Editor() {
  const args = use(s => s.args), [last, setLast] = usePersisted<string | null>("montage", null), [old, setOld] = usePersisted<Dict | null>("editor", null), [doc, setDoc] = useState<{ d: Doc; saved: boolean; stale?: boolean } | null>(null), [list, setList] = useState<Dict[] | null>(null), [recent, setRecent] = useState<Gen[]>([]), [busy, setBusy] = useState(false), [del, setDel] = useState<Dict | null>(null);
  const refresh = () => { api("/documents?kind=montage&brief=1").then(setList).catch(() => setList([])); api("/generations?limit=40").then(r => setRecent(r.items.filter((g: Gen) => !g.missing))).catch(() => { }); };
  const open = async (b: { id?: string; origin?: Origin }, project: string | null = null, quiet = false) => {
    setBusy(true); const r = await (quiet ? api("/montage/open", b).catch(() => null) : attempt(() => api("/montage/open", b))); setBusy(false); if (!r) { setLast(null); return; }
    const c = r.changes, n = c.changed + c.added + c.removed; if (n) toast(N(n, "{0} passage changed since your last edit. The timeline uses the new version.", "{0} passages changed since your last edit. The timeline uses the new versions."), "info");
    setDoc({ d: { project_id: project, ...r.doc, id: r.id }, saved: r.saved, stale: r.saved && n > 0 }); setLast(r.saved ? r.id : null);
  };
  useEffect(() => { refresh();
    if (args.gen) open({ origin: { kind: "gen", id: args.gen.id } }, args.gen.project_id); else if (args.origin) open({ origin: args.origin }, args.project ?? null); else if (args.doc?.kind === "montage") open({ id: args.doc.id });
    else if (old?.source) { // an edit left open in the previous version
      const src = old.source as string, ops = (old.ops ?? []).slice(0, old.at ?? 0); setOld(null); api("/montage/clips", { clips: [{ src, ops }] }).then(([m]) => m.missing || setDoc({ saved: false, d: { id: uid(), name: old.name ?? "", project_id: null, tracks: [{ id: "t1", name: old.name ?? "", gain: 0 }], clips: [{ id: "c1", track: "t1", src, ops, at: 0, a: 0, b: m.dur, gain: 0, ...m }] } })).catch(() => { });
    } else if (last) open({ id: last }, null, true); }, [args]);
  if (doc) return <Timeline key={doc.d.id} first={doc.d} saved={doc.saved} stale={!!doc.stale} onSaved={setLast} onClose={() => { setDoc(null); setLast(null); refresh(); }} onReset={async () => { const o = doc.d.origin, p = doc.d.project_id; setDoc(null); setLast(null); if (o) await open({ origin: o }, p); refresh(); }} />;
  if (busy || !list) return <div className="page"><Head title={T("Audio editor")} about={busy ? T("Opening…") : T("Loading…")} /></div>;
  return <div className="page"><Head title={T("Audio editor")} about={T("Cut, move and join recordings on a timeline, add effects, music and pauses. The recordings themselves are never changed.")}><Btn onClick={() => setDoc({ saved: false, d: { id: uid(), name: T("New edit"), project_id: null, tracks: [{ id: "t1", name: "", gain: 0 }], clips: [] } })}><Plus size={14} />{T("Empty timeline")}</Btn></Head>
    {list.length > 0 && <section className="panel"><h2>{T("Your edits")}</h2><div className="list">{list.map(d => <div key={d.id} className="item"><button type="button" className="tx grow clip" onClick={() => open({ id: d.id })}>{d.name}</button><span className="dim sm">{when(d.updated)}</span><Btn small onClick={() => open({ id: d.id })}>{T("Open")}</Btn><Btn ghost small icon title={T("Delete")} onClick={() => setDel(d)}><Trash2 size={13} /></Btn></div>)}</div></section>}
    {recent.length ? <section className="panel"><h2>{T("Edit a recording")}</h2><div className="list">{recent.map(g => <div key={g.id} className="item"><PlayBtn small track={{ path: g.file, title: g.voice_name || T("Recording") }} /><span className="grow clip"><b style={{ fontWeight: 600 }}>{g.voice_name || T("Recording")}</b> <span className="mu">{g.clean_text}</span></span><span className="dim sm num">{dur(g.duration)}</span><Btn small onClick={() => open({ origin: { kind: "gen", id: g.id } }, g.project_id)}>{T("Edit")}</Btn></div>)}</div></section> : <Empty title={T("Nothing to edit yet")} actions={<Btn pri onClick={() => go("tts")}>{T("Make a recording")}</Btn>}>{T("Generate a recording, then open it here.")}</Empty>}
    {del && <Confirm title={T("Delete this edit?")} action={T("Delete")} danger onClose={() => setDel(null)} onYes={async () => { if (await attempt(() => api(`/documents/${del.id}`, undefined, "DELETE"))) refresh(); }}><p>{T("The recordings stay. Only the cuts, effects and positions of “{0}” are deleted.", del.name)}</p></Confirm>}</div>;
}

// ---- The timeline ----
type Zone = "start" | "end" | "fin" | "fout" | "head" | "body";
function Timeline({ first, saved, stale, onSaved, onClose, onReset }: { first: Doc; saved: boolean; /** Changed on opening, because recordings did. */ stale: boolean; onSaved: (id: string) => void; onClose: () => void; onReset: () => void }) {
  const [doc, setDoc] = useState(first), [past, setPast] = useState<Shot[]>([]), [next, setNext] = useState<Shot[]>([]), [sel, setSel] = useState<Set<string>>(() => new Set(first.clips.length === 1 ? [first.clips[0].id] : [])), [range, setRange] = useState<Range | null>(null), [cur, setCur] = useState(0), [row, setRow] = useState(0), [ghost, setGhost] = useState<{ clips: Clip[]; line: number | null } | null>(null), [hot, setHot] = useState(""), [busy, setBusy] = useState(false), [playing, setPlaying] = useState(false), [view, setView] = useState<[number, number]>([0, 10]), [w, setW] = useState(0), [close, setClose] = usePersisted<boolean>("montage.close", true), [snap, setSnap] = usePersisted<boolean>("montage.snap", true), [exp, setExp] = useState<{ path: string; name: string } | null>(null), [add, setAdd] = useState(false), [reset, setReset] = useState(false);
  const now = useRef(doc), dirty = useRef(stale), timer = useRef(0), going = useRef<Promise<unknown>>(Promise.resolve()), key = useRef<{ k: string; t: number }>({ k: "", t: 0 }), cv = useRef<HTMLCanvasElement>(null), box = useRef<HTMLDivElement>(null), head = useRef<HTMLDivElement>(null), bar = useRef<HTMLDivElement>(null), pl = usePlayer();
  const clips = ghost?.clips ?? doc.clips, tracks = doc.tracks, H = tracks.length <= 2 ? 112 : tracks.length <= 4 ? 84 : 66, height = RULER + tracks.length * H, total = useMemo(() => doc.clips.reduce((n, c) => Math.max(n, endOf(c)), 0), [doc.clips]), wide = Math.max(total * 1.06, total + 2, 10), [v0, v1] = view, origin = doc.origin;
  const picked = doc.clips.filter(c => sel.has(c.id)), one = picked.length === 1 ? picked[0] : null, rowOf = useMemo(() => new Map(tracks.map((t, i) => [t.id, i])), [tracks]);

  // ---- saving, undo ----
  const save = useCallback(async () => { clearTimeout(timer.current); await going.current.catch(() => { }); if (!dirty.current) return; dirty.current = false; const { id, name, project_id, ...data } = now.current; try { await (going.current = api(`/documents/${id}`, { kind: "montage", name: name || T("New edit"), project_id, data }, "PUT")); onSaved(id); } catch (e) { dirty.current = true; throw e; } }, []);
  const store = (d: Doc) => { now.current = d; setDoc(d); dirty.current = true; clearTimeout(timer.current); timer.current = window.setTimeout(() => save().catch(() => { }), 900); mixer.update(d.clips, d.tracks); };
  /** One step that can be undone. Steps with the same name that follow quickly, like a moving slider, count as one. */
  const edit = (p: Partial<Shot>, name = "") => { const was = now.current, k = key.current, t = Date.now(); if (!name || k.k !== name || t - k.t > 900) { setPast(l => [...l.slice(-199), { tracks: was.tracks, clips: was.clips }]); setNext([]); } key.current = { k: name, t }; store({ ...was, ...p }); };
  const step = (from: Shot[], setFrom: typeof setPast, setTo: typeof setPast) => { const s = from[from.length - 1]; if (!s) return; const was = now.current; setFrom(from.slice(0, -1)); setTo(l => [...l, { tracks: was.tracks, clips: was.clips }]); key.current = { k: "", t: 0 }; store({ ...was, ...s }); setSel(x => new Set([...x].filter(i => s.clips.some(c => c.id === i)))); setRange(null); };
  const undo = () => step(past, setPast, setNext), redo = () => step(next, setNext, setPast);
  useEffect(() => { flushers.add(save); mixer.onchange = () => { setPlaying(mixer.playing); if (!mixer.playing) setCur(mixer.time()); }; return () => { flushers.delete(save); mixer.stop(); mixer.onchange = () => { }; save().catch(() => { }); }; }, []);
  useEffect(() => { if (pl.playing) mixer.stop(); }, [pl.playing]); useEffect(() => mixer.volume(pl.volume), [pl.volume]);

  // ---- view ----
  useLayoutEffect(() => { const o = new ResizeObserver(() => setW(box.current?.clientWidth ?? 0)); o.observe(box.current!); return () => o.disconnect(); }, []);
  const look = useCallback((a: number, size: number, max: number) => { const n = Math.max(.1, Math.min(max, size)), s = Math.max(0, Math.min(max - n, a)); setView([s, s + n]); }, []);
  const fitAll = () => look(0, wide, wide), zoom = (f: number, at = playing ? mixer.time() : cur >= v0 && cur <= v1 ? cur : (v0 + v1) / 2) => { const n = Math.max(.1, Math.min(wide, (v1 - v0) * f)); look(at - (at - v0) / (v1 - v0) * n, n, wide); };
  useEffect(() => { fitAll(); }, []);
  const px = (t: number) => (t - v0) / (v1 - v0) * w, sec = (x: number) => v0 + x / Math.max(1, w) * (v1 - v0);
  useEffect(() => { const el = box.current!; const f = (e: WheelEvent) => { e.preventDefault(); if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) look(v0 + (e.deltaX || e.deltaY) / 600 * (v1 - v0), v1 - v0, wide); else zoom(e.deltaY > 0 ? 1.25 : .8, sec(e.clientX - el.getBoundingClientRect().left)); }; el.addEventListener("wheel", f, { passive: false }); return () => el.removeEventListener("wheel", f); });
  useEffect(() => { const b = bar.current; if (b) { const x = v0 / wide * b.scrollWidth; if (Math.abs(b.scrollLeft - x) > 1) b.scrollLeft = x; } }, [view, wide, w]);
  // Only the line moves while it plays, so the waveforms are not drawn again on every frame.
  useLayoutEffect(() => { let raf = 0; const f = () => { const t = mixer.playing ? mixer.time() : cur, x = (t - v0) / (v1 - v0) * w, h = head.current; if (h) { h.style.transform = `translateX(${x}px)`; h.style.display = x < 0 || x > w ? "none" : ""; const l = document.getElementById("tl-time"); if (l) l.textContent = clock(t); } if (mixer.playing) { if (t > v1 - (v1 - v0) * .03 && v1 < wide - .01) look(t - (v1 - v0) * .05, v1 - v0, wide); raf = requestAnimationFrame(f); } }; f(); return () => cancelAnimationFrame(raf); }, [cur, view, w, playing, wide]);

  // ---- drawing ----
  const seen = clips.filter(c => endOf(c) >= v0 && c.at <= v1), shapes = useWaves([...new Set(seen.filter(c => !c.missing).map(c => c.file))]), soft = useMemo(() => fades(clips), [clips]);
  useEffect(() => {
    const c = cv.current; if (!c || !w) return; const r = devicePixelRatio || 1; c.width = w * r; c.height = height * r; const g = c.getContext("2d")!; g.scale(r, r); const css = getComputedStyle(document.documentElement), v = (n: string) => css.getPropertyValue(n);
    g.font = "10.5px Segoe UI"; const raw = (v1 - v0) / (w / 90), st = [.01, .02, .05, .1, .25, .5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600].find(s => s >= raw) ?? 7200;
    tracks.forEach((_, i) => { g.fillStyle = i === row ? "#ffffff09" : "#ffffff04"; g.fillRect(0, RULER + i * H + 1, w, H - 2); }); g.fillStyle = v("--dim");
    for (let t = Math.ceil(v0 / st - 1e-6) * st; t < v1; t += st) { const x = px(t); g.fillRect(x, 16, 1, 6); g.fillText(st < 1 ? t.toFixed(2) : clock(t).replace(/\.00$/, ""), x + 4, 13); }
    if (range) { g.fillStyle = "#e3a85733"; const a = px(range.a), b = Math.max(a + 1, px(range.b)); g.fillRect(a, 0, b - a, RULER - 2); g.fillRect(a, RULER + range.rows[0] * H, b - a, (range.rows[1] - range.rows[0] + 1) * H); }
    const solo = tracks.some(t => t.solo);
    for (const k of [...seen].sort((a, b) => +sel.has(a.id) - +sel.has(b.id) || a.at - b.at)) {
      const i = rowOf.get(k.track) ?? 0, y = RULER + i * H + 3, h = H - 6, x0 = px(k.at), x1 = px(endOf(k)), L = Math.max(-2, x0), R = Math.min(w + 2, x1), on = sel.has(k.id), col = tint(i), quiet = tracks[i].mute || (solo && !tracks[i].solo), W = Math.max(1, R - L);
      g.save(); g.beginPath(); g.roundRect(x0, y, Math.max(2, x1 - x0), h, Math.min(5, (x1 - x0) / 3)); g.clip(); g.globalAlpha = quiet ? .4 : 1;
      g.fillStyle = v("--s1"); g.fillRect(L, y, W, h); g.globalAlpha *= on ? .3 : .17; g.fillStyle = col; g.fillRect(L, y, W, h); g.globalAlpha = quiet ? .4 : 1; g.fillStyle = on ? col : col + "80"; g.fillRect(L, y, W, BAR);
      if (x1 - x0 > 26) { g.fillStyle = on ? "#12161a" : v("--tx"); const text = k.missing ? T("File missing") : k.text || ""; let s = text.slice(0, Math.ceil(W / 5)); while (s && g.measureText(s).width > W - 12) s = s.slice(0, -2); g.fillText(s, L + 6, y + 12); }
      const p = k.missing ? null : waves.get(k.file), mid = y + BAR + (h - BAR) / 2, half = (h - BAR) / 2 - 2, gain = 10 ** ((k.gain + tracks[i].gain) / 20), [fin, fout] = soft.get(k.id) ?? [0, 0];
      if (p) { const far = (v1 - v0) / w * p.per_second > 64, src = far ? coarse(p) : p, per = far ? p.per_second / 32 : p.per_second; g.fillStyle = col;
        for (let x = Math.max(0, Math.floor(L)); x < R; x++) { const t0 = sec(x) - k.at, a = Math.max(0, Math.floor((k.a + t0) * per)), b = Math.max(a + 1, Math.floor((k.a + sec(x + 1) - k.at) * per)); let hi = 0, lo = 0; for (let j = a; j < b && j < src.max.length; j++) { if (src.max[j] > hi) hi = src.max[j]; if (src.min[j] < lo) lo = src.min[j]; }
          const env = gain * (fin ? Math.sin(Math.min(1, Math.max(0, t0 / fin)) * Math.PI / 2) : 1) * (fout ? Math.sin(Math.min(1, Math.max(0, (len(k) - t0) / fout)) * Math.PI / 2) : 1), over = hi * env > 1 || lo * env < -1, y1 = mid - Math.min(1, hi * env) * half, y2 = mid - Math.max(-1, lo * env) * half; if (over) g.fillStyle = v("--bad"); g.fillRect(x, y1, 1, Math.max(1, y2 - y1)); if (over) g.fillStyle = col; } }
      else { g.fillStyle = k.missing ? v("--bad") : col + "55"; g.fillRect(L, mid, W, 1); }
      g.strokeStyle = "#ffffffaa"; g.lineWidth = 1; for (const [f, back] of [[fin, false], [fout, true]] as const) if (f > .01 && x1 - x0 > 12) { g.beginPath(); for (let j = 0; j <= 16; j++) { const X = back ? px(endOf(k) - f * j / 16) : px(k.at + f * j / 16), Y = y + h - 1 - Math.sin(j / 16 * Math.PI / 2) * (h - BAR - 2); j ? g.lineTo(X, Y) : g.moveTo(X, Y); } g.stroke(); }
      if ((on || hot === k.id) && x1 - x0 > 40) { g.fillStyle = "#fff"; for (const X of [px(k.at + (k.fin ?? 0)), px(endOf(k) - (k.fout ?? 0))]) { g.beginPath(); g.arc(Math.min(x1 - 6, Math.max(x0 + 6, X)), y + BAR + 5, 3.5, 0, 7); g.fill(); } }
      g.restore(); if (on) { g.strokeStyle = v("--ac"); g.lineWidth = 1.5; g.beginPath(); g.roundRect(x0 + .75, y + .75, Math.max(2, x1 - x0) - 1.5, h - 1.5, Math.min(5, (x1 - x0) / 3)); g.stroke(); }
    }
    if (ghost?.line != null) { g.fillStyle = v("--ac2"); g.fillRect(px(ghost.line), RULER, 1, height - RULER); }
  }, [clips, tracks, view, w, sel, range, shapes, H, row, hot, ghost]);

  // ---- mouse ----
  const spot = (e: { clientX: number; clientY: number }) => { const b = box.current!.getBoundingClientRect(), x = e.clientX - b.left, y = e.clientY - b.top; return { x, y, t: Math.max(0, sec(x)), r: Math.max(0, Math.min(tracks.length - 1, Math.floor((y - RULER) / H))), ruler: y < RULER }; };
  const hit = (x: number, y: number, r: number): { c: Clip; z: Zone } | null => {
    for (const c of [...seen].filter(c => rowOf.get(c.track) === r).sort((a, b) => +sel.has(b.id) - +sel.has(a.id) || b.at - a.at)) {
      const x0 = px(c.at), x1 = px(endOf(c)), room = Math.min(7, (x1 - x0) / 4); if (x < x0 - 3 || x > x1 + 3) continue; const dy = y - RULER - r * H - 3;
      if (x1 - x0 > 40 && Math.abs(dy - BAR - 5) < 7) { if (Math.abs(x - Math.min(x1 - 6, Math.max(x0 + 6, px(c.at + (c.fin ?? 0))))) < 6) return { c, z: "fin" }; if (Math.abs(x - Math.min(x1 - 6, Math.max(x0 + 6, px(endOf(c) - (c.fout ?? 0))))) < 6) return { c, z: "fout" }; }
      if (x < x0 + room) return { c, z: "start" }; if (x > x1 - room) return { c, z: "end" }; return { c, z: dy < BAR ? "head" : "body" };
    } return null;
  };
  /** The nearest edge to stick to, if one is close enough on the screen. */
  const stick = (ts: number[], skip: Set<string>, off: boolean): { by: number; at: number } | null => { if (!snap || off) return null; const near = 8 / Math.max(1, w) * (v1 - v0); let best: { by: number; at: number } | null = null; const marks = [0, cur, ...(range ? [range.a, range.b] : []), ...doc.clips.filter(c => !skip.has(c.id)).flatMap(c => [c.at, endOf(c)])]; for (const t of ts) for (const m of marks) if (Math.abs(m - t) < (best ? Math.abs(best.by) : near)) best = { by: m - t, at: m }; return best; };
  const seek = (t: number) => { if (playing) mixer.play(now.current.clips, now.current.tracks, t); else setCur(t); };
  const down = (e: PE<HTMLDivElement>) => {
    if (e.button) return; box.current!.focus({ preventScroll: true }); const el = e.currentTarget, s = spot(e), h = s.ruler ? null : hit(s.x, s.y, s.r), base = doc.clips; el.setPointerCapture(e.pointerId); if (!s.ruler) setRow(s.r);
    let moved = false, result: Clip[] | null = null, ids = sel; const many = e.ctrlKey || e.shiftKey, act = h && h.z !== "body" ? h : null;
    if (act) { if (!sel.has(act.c.id)) { ids = new Set(many ? [...sel, act.c.id] : [act.c.id]); setSel(ids); } setRange(null); }
    const copy = act?.z === "head" && e.ctrlKey, going1 = copy ? new Map([...ids].map(i => [i, uid()])) : null;
    const move = (q: PointerEvent) => {
      if (!moved && Math.hypot(q.clientX - e.clientX, q.clientY - e.clientY) < 4) return; moved = true; const p = spot(q);
      if (!act) { const edge = stick([p.t], new Set(), q.altKey)?.at ?? p.t, from = s.ruler ? stick([s.t], new Set(), q.altKey)?.at ?? s.t : s.t; setSel(new Set()); setRange({ a: Math.min(from, edge), b: Math.max(from, edge), rows: s.ruler ? [0, tracks.length - 1] : [Math.min(s.r, p.r), Math.max(s.r, p.r)] }); return; }
      const c = act.c, dt = sec(p.x) - sec(s.x); let line: number | null = null;
      if (act.z === "head") {
        const mine = base.filter(x => ids.has(x.id)); let by = Math.max(dt, -Math.min(...mine.map(x => x.at))), dr = p.r - s.r; const rs = mine.map(x => rowOf.get(x.track)!); dr = Math.max(-Math.min(...rs), Math.min(tracks.length - 1 - Math.max(...rs), dr));
        const k = stick(mine.flatMap(x => [x.at + by, endOf(x) + by]), copy ? new Set() : ids, q.altKey); if (k && by + k.by >= -Math.min(...mine.map(x => x.at)) - 1e-6) { by += k.by; line = k.at; }
        const put = (x: Clip) => ({ ...x, at: Math.max(0, x.at + by), track: tracks[rowOf.get(x.track)! + dr].id }); result = going1 ? [...base, ...mine.map(x => ({ ...put(x), id: going1.get(x.id)! }))] : base.map(x => ids.has(x.id) ? put(x) : x);
      } else {
        const group = (act.z === "start" || act.z === "end") || !ids.has(c.id) ? new Set([c.id]) : ids; let d = dt;
        if (act.z === "start" || act.z === "end") { const k = stick([(act.z === "start" ? c.at : endOf(c)) + d], group, q.altKey); if (k) { d += k.by; line = k.at; } }
        result = base.map(x => { if (!group.has(x.id)) return x; if (act.z === "start") { const m = Math.max(-x.a, -x.at, Math.min(len(x) - TINY, d)); return { ...x, a: x.a + m, at: x.at + m, fin: Math.min(x.fin ?? 0, len(x) - m) }; } if (act.z === "end") { const m = Math.max(TINY - len(x), Math.min(x.dur - x.b, d)); return { ...x, b: x.b + m, fout: Math.min(x.fout ?? 0, len(x) + m), tail: Math.max(0, (x.tail ?? 0) + Math.min(0, m)) }; }
          return act.z === "fin" ? { ...x, fin: Math.max(0, Math.min(len(x) - (x.fout ?? 0), (c.fin ?? 0) + d)) } : { ...x, fout: Math.max(0, Math.min(len(x) - (x.fin ?? 0), (c.fout ?? 0) - d)) }; });
      }
      setGhost({ clips: result, line });
    };
    const end = (q: PointerEvent) => {
      el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", end); el.removeEventListener("pointercancel", end); setGhost(null);
      if (moved && result && q.type === "pointerup") { const fresh = going1 ? new Set(going1.values()) : ids; edit({ clips: act!.z === "head" ? apart(result, fresh) : result }); if (going1) setSel(fresh); return; }
      if (moved) { if (!act && playing) mixer.stop(); return; }
      if (act) { if (many && sel.has(act.c.id)) setSel(new Set([...sel].filter(i => i !== act.c.id))); else if (!many) setSel(new Set([act.c.id])); if (act.z !== "head") seek(s.t); return; }
      setRange(null); seek(stick([s.t], new Set(), true)?.at ?? s.t); if (!s.ruler) setSel(h ? many ? new Set(sel.has(h.c.id) ? [...sel].filter(i => i !== h.c.id) : [...sel, h.c.id]) : new Set([h.c.id]) : new Set());
    };
    el.addEventListener("pointermove", move); el.addEventListener("pointerup", end); el.addEventListener("pointercancel", end);
  };
  const hover = (e: PE<HTMLDivElement>) => { if (e.buttons) return; const s = spot(e), h = s.ruler ? null : hit(s.x, s.y, s.r); e.currentTarget.style.cursor = s.ruler ? "pointer" : !h || h.z === "body" ? "text" : h.z === "head" ? "grab" : "ew-resize"; const id = h?.c.id ?? ""; if (id !== hot) setHot(id); };

  // ---- actions ----
  const area = (r: Range) => (c: Clip) => { const i = rowOf.get(c.track)!; return i >= r.rows[0] && i <= r.rows[1]; };
  /** Clips the next action is about. A marked range is cut out of its clips first. */
  const target = (): { clips: Clip[]; ids: Set<string> } | null => { if (range) { const on = area(range), cut = splitAt(splitAt(doc.clips, range.a, on), range.b, on), ids = new Set(cut.filter(c => on(c) && inside(c, range.a, range.b)).map(c => c.id)); return ids.size ? { clips: cut, ids } : null; } return picked.length ? { clips: doc.clips, ids: sel } : null; };
  const has = !!range || picked.length > 0, need = () => toast(T("Click a clip, or drag over the sound to mark a part."));
  const split = () => { if (range) { const on = area(range); edit({ clips: splitAt(splitAt(doc.clips, range.a, on), range.b, on) }); return; } const t = playing ? mixer.time() : cur, over = doc.clips.filter(c => t > c.at + TINY && t < endOf(c) - TINY), mine = over.filter(c => sel.has(c.id)); if (!over.length) return toast(T("Click the place on a clip where it should be cut.")); const ids = new Set((mine.length ? mine : over).map(c => c.id)); edit({ clips: splitAt(doc.clips, t, c => ids.has(c.id)) }); };
  const erase = (shut = close) => { if (range) edit({ clips: cutRange(doc.clips, range.a, range.b, area(range), shut) }); else if (picked.length) edit({ clips: removeClips(doc.clips, sel, shut) }); else return need(); if (range) setCur(range.a); setRange(null); setSel(new Set()); };
  const keep = () => { if (range) { const t = splitAt(splitAt(doc.clips, range.a), range.b).filter(c => inside(c, range.a, range.b)); if (!t.length) return; edit({ clips: t.map(c => ({ ...c, at: Math.max(0, c.at - range.a) })) }); setRange(null); setCur(0); } else if (picked.length) { const a = Math.min(...picked.map(c => c.at)); edit({ clips: picked.map(c => ({ ...c, at: c.at - a })) }); setCur(0); } else need(); };
  const copy = () => { const t = target(); if (!t) { need(); return false; } const l = t.clips.filter(c => t.ids.has(c.id)), a = range?.a ?? Math.min(...l.map(c => c.at)); board = { clips: l.map(c => ({ ...c, at: c.at - a })), rows: new Map(l.map(c => [c.id, rowOf.get(c.track)!])), size: range ? range.b - range.a : Math.max(...l.map(endOf)) - a }; return true; };
  const paste = (at = range?.a ?? (playing ? mixer.time() : cur)) => {
    if (!board) return toast(T("Copy something first.")); const min = Math.min(...board.rows.values()), one1 = board.clips.every(c => board!.rows.get(c.id) === min), d = now.current; const list = board.clips.map(c => { const i = Math.min(tracks.length - 1, one1 ? row : board!.rows.get(c.id)!); return { ...c, id: uid(), at: c.at + at, track: tracks[i].id }; });
    const base = range ? cutRange(d.clips, range.a, range.b, area(range), close) : d.clips, clear = !list.some(n => base.some(c => c.track === n.track && c.at < endOf(n) - .001 && endOf(c) > n.at + .001)); edit({ clips: [...(close ? makeRoom(base, at, board.size) : clear ? base : cutRange(base, at, at + board.size, c => list.some(n => n.track === c.track), false)), ...list] }); setSel(new Set(list.map(c => c.id))); setRange(null); setCur(at + board.size);
  };
  const twice = () => { const held = board; if (!copy()) return; behind(range?.b ?? Math.max(...picked.map(endOf))); board = held; };
  const behind = (at: number) => { const list = board!.clips.map(c => ({ ...c, id: uid(), at: c.at + at, track: tracks[board!.rows.get(c.id)!].id })), base = now.current.clips, room = close || list.some(n => base.some(c => c.track === n.track && c.at < endOf(n) - .001 && endOf(c) > n.at + .001)); edit({ clips: [...(room ? makeRoom(base, at, board!.size) : base), ...list] }); setSel(new Set(list.map(c => c.id))); setRange(null); };
  const mute = () => { if (range) { edit({ clips: cutRange(doc.clips, range.a, range.b, area(range), false) }); setRange(null); } else erase(false); };
  const change = (f: (c: Clip) => Clip, name = "") => { const t = target(); if (!t) return need(); edit({ clips: t.clips.map(c => t.ids.has(c.id) ? f(c) : c) }, name); if (range) { setSel(t.ids); setRange(null); } };
  /** Effects are made by the backend, so the clip changes when its new file is ready. */
  const remake = async (f: (c: Clip) => Clip) => {
    const t = target(); if (!t) return need(); const was = now.current, mine = t.clips.filter(c => t.ids.has(c.id)), want = mine.map(f); setBusy(true); const made = await attempt(() => api<Dict[]>("/montage/clips", { clips: want.map(c => ({ src: c.src, ops: c.ops })) })); setBusy(false); if (!made) return; if (now.current !== was) return toast(T("The timeline changed meanwhile, so the effect was not applied."));
    let list = t.clips; mine.map((m, i) => ({ m, n: settle(want[i], made[i], m) })).sort((x, y) => y.m.at - x.m.at).forEach(({ m, n }) => { const by = spoken(n) - spoken(m); list = list.map(c => c.id === m.id ? n : c); if (close && Math.abs(by) > .001) { const rest = list.filter(c => c.id !== m.id); list = [...shift(rest, spoken(m), by), n]; } }); edit({ clips: list }); if (range) { setSel(t.ids); setRange(null); }
  };
  const evenOut = async (goal: number) => { const t = target() ?? { clips: doc.clips, ids: new Set(doc.clips.map(c => c.id)) }, l = t.clips.filter(c => t.ids.has(c.id) && !c.missing); setBusy(true); const r = await attempt(() => api<{ lufs: number | null; peak: number | null }[]>("/montage/level", { clips: l.map(c => ({ file: c.file, a: c.a, b: c.b })) })); setBusy(false); if (!r) return; const g = new Map(l.flatMap((c, i) => r[i].lufs == null ? [] : [[c.id, Math.round(Math.max(-24, Math.min(24, Math.min(goal - r[i].lufs!, -1 - (r[i].peak ?? 0)))) * 10) / 10] as [string, number]])); edit({ clips: t.clips.map(c => g.has(c.id) ? { ...c, gain: g.get(c.id)! } : c) }); toast(N(g.size, "The volume of {0} clip was set.", "The volume of {0} clips was set."), "ok"); };
  const quiet = async (limit: number) => { const l = target() ?? { clips: doc.clips, ids: new Set(doc.clips.map(c => c.id)) }; await attempt(() => allWaves(doc.clips)); let n = 0; const out = l.clips.map(c => { const p = l.ids.has(c.id) && !c.missing && waves.get(c.file); if (!p) return c; const x = trimQuiet(c, p, limit); if (len(c) - len(x) > .02) { n++; return x; } return c; }); if (!n) return toast(T("There are no quiet ends to cut.")); edit({ clips: out }); toast(N(n, "Quiet ends cut in {0} clip.", "Quiet ends cut in {0} clips."), "ok"); };
  const shorten = async (limit: number, most: number) => { await attempt(() => allWaves(doc.clips)); const [out, n] = shortenPauses(doc.clips, waves, limit, most); if (!n) return toast(T("No pause is that long.")); edit({ clips: out }); setSel(new Set()); setRange(null); toast(N(n, "{0} pause is shorter now.", "{0} pauses are shorter now."), "ok"); };
  const pause = (s: number) => { const t = range?.a ?? (playing ? mixer.time() : cur); edit({ clips: makeRoom(doc.clips, t, s) }); setRange(null); };
  const put = async (list: { src: string; name: string; text: string; g?: string }[], own: boolean) => {
    const made = await attempt(() => api<Dict[]>("/montage/clips", { clips: list.map(x => ({ src: x.src, ops: [] })) })); if (!made) return; const d = now.current, at = playing ? mixer.time() : cur; let tr = d.tracks, cl = d.clips; const ids: string[] = [];
    list.forEach((x, i) => { const m = made[i]; if (m.missing) return; const free = !own && !cl.some(c => c.track === tr[row]?.id && c.at < at + m.dur && endOf(c) > at) ? tr[row] : null, t = free ?? { id: uid(), name: x.name.slice(0, 60), gain: 0 }; if (!free) tr = [...tr, t]; const c = { id: uid(), track: t.id, src: x.src, ops: [], at, a: 0, b: m.dur, gain: 0, text: x.text, ...(x.g && { g: x.g }), ...m } as unknown as Clip; ids.push(c.id); cl = [...cl, c]; }); edit({ tracks: tr, clips: cl }); setSel(new Set(ids)); setRange(null); setAdd(false); if (!d.clips.length) { const m = Math.max(10, ...cl.map(endOf)) * 1.06; look(0, m, m); }
  };
  const track = (id: string, p: Partial<TrackRow>, name = "") => edit({ tracks: doc.tracks.map(t => t.id === id ? { ...t, ...p } : t) }, name && `${name} ${id}`);
  const play = () => { if (playing) return mixer.stop(); if (!doc.clips.length) return; const end = range?.b, from = range ? range.a : cur >= total - .05 ? 0 : cur; mixer.play(doc.clips, doc.tracks, from, end); };
  const all = () => { setRange(null); setSel(new Set(doc.clips.map(c => c.id))); }, near = (d: number) => { const l = [...doc.clips].sort((a, b) => a.at - b.at), i = one ? l.findIndex(c => c.id === one.id) : d > 0 ? l.findIndex(c => c.at >= cur) - 1 : l.filter(c => c.at < cur).length, c = l[Math.max(0, Math.min(l.length - 1, i + d))]; if (!c) return; setSel(new Set([c.id])); setRange(null); setRow(rowOf.get(c.track)!); seek(c.at); if (c.at < v0 || endOf(c) > v1) look(c.at - (v1 - v0) * .1, Math.max(v1 - v0, Math.min(wide, len(c) * 1.2)), wide); };
  const join = async (part?: Range, asRecording = false) => { setBusy(true); const r = await attempt(async () => { await save(); return api("/montage/mix", { id: doc.id, name: doc.name, project_id: doc.project_id, doc: now.current, keep: asRecording, ...(part && { start: part.a, end: part.b }) }); }); setBusy(false); if (!r) return; if (asRecording) toast(T("Saved to your recordings."), "ok", { label: T("Show"), run: () => go("history") }); else setExp({ path: r.path, name: doc.name || T("New edit") }); };
  const keys = useRef<(e: KeyboardEvent) => void>(() => { });
  keys.current = e => {
    const t = e.target as HTMLElement; if (document.querySelector("dialog[open]") || /TEXTAREA|SELECT/.test(t.tagName) || (t.tagName === "INPUT" && !/range|checkbox/.test((t as HTMLInputElement).type)) || e.altKey) return; const k = e.key.toLowerCase(), stop = () => { e.preventDefault(); e.stopPropagation(); };
    if (e.ctrlKey) { const f = ({ z: e.shiftKey ? redo : undo, y: redo, x: () => { if (copy()) erase(); }, c: () => { if (copy()) toast(T("Copied."), "ok"); }, v: () => paste(), d: twice, a: all } as Record<string, () => void>)[k]; if (f) { if (k === "c" && String(getSelection())) return; stop(); if (!busy) f(); } return; }
    if (t.tagName === "INPUT") return; const arrow = k === "arrowleft" ? -1 : k === "arrowright" ? 1 : 0;
    if (k === " " && !/BUTTON|SUMMARY|^A$/.test(t.tagName)) { stop(); play(); } else if (k === "s") { stop(); if (!busy) split(); } else if ((k === "delete" || k === "backspace") && has) { stop(); if (!busy) erase(); } else if (arrow) { stop(); seek(Math.max(0, Math.min(wide, (playing ? mixer.time() : cur) + arrow * (e.shiftKey ? .1 : 1)))); } else if (k === "home") { stop(); seek(0); } else if (k === "end") { stop(); seek(total); } else if (k === "escape") { setRange(null); setSel(new Set()); } else if (k === "+" || k === "=") { stop(); zoom(.6); } else if (k === "-") { stop(); zoom(1.6); } else if (k === "," || k === ".") { stop(); near(k === "," ? -1 : 1); }
  };
  useEffect(() => { const f = (e: KeyboardEvent) => keys.current(e); addEventListener("keydown", f, true); return () => removeEventListener("keydown", f, true); }, []);

  const lost = doc.clips.filter(c => c.missing).length, back = origin?.kind === "book" ? T("Back to the book") : origin?.kind === "script" ? T("Back to the script") : "", leave = async () => { await save().catch(() => { }); go(origin!.kind, { id: origin!.id, chapter: origin!.chapter }); };
  return <div className="page"><div className="head"><div className="row"><input type="text" aria-label={T("Name")} className="titlefield" value={doc.name} maxLength={120} placeholder={T("New edit")} onChange={e => store({ ...doc, name: e.target.value })} /></div><div className="row wrap"><Btn onClick={async () => { await save().catch(() => { }); onClose(); }}>{T("All edits")}</Btn>{back && <Btn onClick={leave}>{back}</Btn>}<Btn disabled={busy || !doc.clips.length} onClick={() => join(undefined, true)} title={T("Adds the finished sound to your recordings")}><Save size={14} />{T("Save as a recording")}</Btn>{range && <Btn disabled={busy} onClick={() => join(range)}><Download size={14} />{T("Save only the marked part")}</Btn>}<Btn pri disabled={busy || !doc.clips.length} onClick={() => join()}><Download size={14} />{T("Save file")}</Btn></div></div>
    {origin?.kind === "book" && <Note>{T("The audiobook uses this edit as soon as you change something here.")}</Note>}{lost > 0 && <Note tone="warn">{N(lost, "{0} clip has no file any more. It stays silent.", "{0} clips have no file any more. They stay silent.")}</Note>}
    <section className="panel" style={{ gap: 10 }}>
      <div className="row wrap" style={{ gap: 5 }}><Btn icon pri title={playing ? T("Pause (Space)") : T("Play (Space)")} disabled={!doc.clips.length} onClick={play}>{playing ? <Pause size={15} /> : <Play size={15} />}</Btn><span className="num" id="tl-time" style={{ width: 72, textAlign: "center" }} /><i className="sep" />
        <Btn small icon title={T("Undo (Ctrl+Z)")} disabled={!past.length || busy} onClick={undo}><Undo2 size={14} /></Btn><Btn small icon title={T("Redo (Ctrl+Y)")} disabled={!next.length || busy} onClick={redo}><Redo2 size={14} /></Btn><i className="sep" />
        <Btn small title={T("Cuts a clip in two where the line stands (S)")} disabled={busy} onClick={split}><SplitSquareHorizontal size={14} />{T("Split")}</Btn><Btn small title="Delete" disabled={busy || !has} onClick={() => erase()}><Trash2 size={13} />{T("Delete")}</Btn><Btn small title={T("Removes everything except the marked part")} disabled={busy || !has} onClick={keep}><Scissors size={13} />{T("Keep only this")}</Btn>{range && <Btn small disabled={busy} title={T("The part becomes silent and nothing moves")} onClick={mute}>{T("Silence")}</Btn>}<Btn small title="Ctrl+D" disabled={busy || !has} onClick={twice}><CopyPlus size={13} />{T("Duplicate")}</Btn><Btn small icon title={T("Copy (Ctrl+C)")} disabled={!has} onClick={copy}><Copy size={13} /></Btn><Btn small icon title={T("Paste (Ctrl+V)")} disabled={busy} onClick={() => paste()}><ClipboardPaste size={13} /></Btn><i className="sep" />
        <Btn small disabled={busy} onClick={() => setAdd(true)}><Plus size={13} />{T("Add sound")}</Btn><span className="grow" /><Btn small icon on={snap} title={T("Clips stick to each other and to the line. Hold Alt to move freely.")} onClick={() => setSnap(!snap)}><Magnet size={13} /></Btn><Btn small icon title={T("Zoom in")} onClick={() => zoom(.6)}><ZoomIn size={13} /></Btn><Btn small icon title={T("Zoom out")} onClick={() => zoom(1.6)}><ZoomOut size={13} /></Btn><Btn small icon title={T("Show all")} onClick={fitAll}><Maximize2 size={13} /></Btn></div>
      <div className="mtl" style={{ gridTemplateColumns: `${HEADW}px minmax(0,1fr)` }}><div><div className="mtr" style={{ height: RULER }} />{tracks.map((t, i) => <div key={t.id} className={"mth" + (i === row ? " on" : "")} style={{ height: H, "--t": tint(i) } as CSSProperties} onPointerDown={() => setRow(i)}>
        <div className="row gap4"><input type="text" aria-label={T("Name of the track")} value={t.name === "?" || t.name === "+" ? "" : t.name} placeholder={trackName(t, i, origin)} maxLength={60} onChange={e => track(t.id, { name: e.target.value }, "name")} /><Btn ghost small icon title={T("Delete this track")} disabled={tracks.length < 2 || busy} onClick={() => { edit({ tracks: doc.tracks.filter(x => x.id !== t.id), clips: doc.clips.filter(c => c.track !== t.id) }); setRow(0); setSel(new Set()); setRange(null); }}><X size={12} /></Btn></div>
        <div className="row gap4"><button type="button" className={"ms" + (t.mute ? " on" : "")} aria-pressed={!!t.mute} title={T("Mute this track")} onClick={() => track(t.id, { mute: !t.mute })}>M</button><button type="button" className={"ms s" + (t.solo ? " on" : "")} aria-pressed={!!t.solo} title={T("Hear only this track")} onClick={() => track(t.id, { solo: !t.solo })}>S</button><Volume2 size={12} className="mu" /><input type="range" aria-label={T("Volume of {0}", trackName(t, i, origin))} title={db(t.gain)} min={-30} max={12} step={.5} value={t.gain} onChange={e => track(t.id, { gain: +e.target.value }, "gain")} onDoubleClick={() => track(t.id, { gain: 0 })} /></div></div>)}</div>
        <div><div ref={box} className="mtc" style={{ height }} tabIndex={0} role="group" aria-label={T("Timeline. Use the comma and full stop keys to go from clip to clip.")} onPointerDown={down} onPointerMove={hover} onPointerLeave={() => setHot("")} onDoubleClick={e => { const s = spot(e), h = s.ruler ? null : hit(s.x, s.y, s.r); if (h?.z === "body") { setRange({ a: h.c.at, b: endOf(h.c), rows: [s.r, s.r] }); setSel(new Set()); } }}><canvas ref={cv} />{!doc.clips.length && <div className="mte dim">{T("Nothing here yet. Use “Add sound”.")}</div>}<div ref={head} className="mtp" /></div>
          <div ref={bar} className="mts" onScroll={e => { const b = e.currentTarget, a = b.scrollLeft / b.scrollWidth * wide; if (Math.abs(a - v0) > (v1 - v0) / Math.max(1, w) * 1.5) look(a, v1 - v0, wide); }}><div style={{ width: `${Math.min(2e6, wide / Math.max(.01, v1 - v0) * 100)}%` }} /></div></div></div>
      <div className="row between wrap"><div className="row wrap"><Btn small ghost disabled={tracks.length >= 16} onClick={() => { edit({ tracks: [...doc.tracks, { id: uid(), name: "", gain: 0 }] }); setRow(tracks.length); }}><Plus size={13} />{T("Add track")}</Btn><Check label={T("Close gaps by itself")} checked={close} onChange={setClose} /><span className="dim sm">{T("After a cut, the rest moves over.")}</span></div>
        <span className="dim sm num">{busy ? T("Working…") : range ? T("Marked {0} to {1} ({2} s)", clock(range.a), clock(range.b), (range.b - range.a).toFixed(2)) : T("{0} in total. Drag the coloured bar to move a clip, drag over the sound to mark a part.", clock(total))}</span></div></section>

    <div className="grid" style={{ "--min": "290px" } as CSSProperties}>
      <section className="panel"><div className="row between"><h2>{range ? T("Marked part") : picked.length > 1 ? N(picked.length, "{0} clip", "{0} clips") : T("Clip")}</h2><span className="row gap4"><Btn ghost small icon title={T("Previous clip")} disabled={!doc.clips.length} onClick={() => near(-1)}><ArrowLeft size={13} /></Btn><Btn ghost small icon title={T("Next clip")} disabled={!doc.clips.length} onClick={() => near(1)}><ArrowRight size={13} /></Btn></span></div>
        {one?.text && <p className="mu sel" style={{ maxHeight: 84, overflow: "auto" }}>{one.text}</p>}{!has && <p className="dim">{T("Click a clip to change its volume, fades and effects.")}</p>}
        {picked.length > 0 && !range && <><Slider label={T("Volume")} value={picked[0].gain} min={-30} max={24} step={.5} reset={0} format={db} onChange={v => { const by = v - picked[0].gain; change(c => ({ ...c, gain: Math.max(-60, Math.min(40, Math.round((c.gain + by) * 10) / 10)) }), "gain"); }} /><Slider label={T("Fade in")} value={Math.round((picked[0].fin ?? 0) * 100) / 100} min={0} max={Math.max(1, Math.min(10, Math.round(len(picked[0]) * 10) / 10))} step={.05} reset={0} format={secs} onChange={v => change(c => ({ ...c, fin: Math.min(v, len(c) - (c.fout ?? 0)) }), "fin")} /><Slider label={T("Fade out")} value={Math.round((picked[0].fout ?? 0) * 100) / 100} min={0} max={Math.max(1, Math.min(10, Math.round(len(picked[0]) * 10) / 10))} step={.05} reset={0} format={secs} onChange={v => change(c => ({ ...c, fout: Math.min(v, len(c) - (c.fin ?? 0)) }), "fout")} /></>}
        {range && <p className="mu">{T("Everything you choose here applies only to the marked part.")}</p>}
        <div><Btn small disabled={busy || !doc.clips.length} onClick={() => evenOut(-19)} title={T("Sets the volume of each clip so that all sound equally loud")}>{has ? T("Make equally loud") : T("Make all clips equally loud")}</Btn></div></section>
      <Effects clip={one} on={has} busy={busy} apply={op => remake(c => addFx(c, op))} drop={i => remake(c => dropFx(c, i))} />
      <Pauses busy={busy} empty={!doc.clips.length} onAdd={pause} onTrim={quiet} onShorten={shorten} has={has} /></div>
    {doc.origin && (past.length > 0 || saved) && <div className="row end"><Btn ghost small danger onClick={() => setReset(true)}>{T("Discard this edit and start over")}</Btn></div>}
    {exp && <ExportDialog path={exp.path} name={exp.name} onClose={() => setExp(null)} />}{add && <AddSound onClose={() => setAdd(false)} onPick={put} />}
    {reset && <Confirm title={T("Discard this edit?")} action={T("Discard")} danger onClose={() => setReset(false)} onYes={async () => { mixer.stop(); clearTimeout(timer.current); await going.current.catch(() => { }); dirty.current = false; if (await attempt(async () => { await api(`/documents/${doc.id}`, undefined, "DELETE"); return true; })) onReset(); }}><p>{T("All cuts, effects and positions are deleted, and the timeline is laid out again from the recordings.")}</p></Confirm>}</div>;
}
/** A clip that was dropped wholly inside another one on the same track moves behind it. Partly overlapping clips blend instead. */
function apart(clips: Clip[], ids: Set<string>) {
  let out = clips; for (const id of ids) for (let n = 0; n < 200; n++) { const c = out.find(x => x.id === id)!, o = out.find(x => x.id !== id && !ids.has(x.id) && x.track === c.track && ((x.at <= c.at + .001 && endOf(x) >= endOf(c) - .001) || (c.at <= x.at + .001 && endOf(c) >= endOf(x) - .001))); if (!o) break; out = out.map(x => x.id === id ? { ...x, at: endOf(o) } : x); }
  return out;
}

function Effects({ clip, on, busy, apply, drop }: { clip: Clip | null; on: boolean; busy: boolean; apply: (op: Dict) => void; drop: (i: number) => void }) {
  const [op, setOp] = usePersisted("montage.fx", "compress"), [vals, setVals] = useState<Record<string, number>>({}), f = FX.find(x => x.op === op) ?? FX[0], v = (k: Knob) => vals[`${f.op}.${k.k}`] ?? k.at, list = clip?.ops.map((o, i) => ({ o, i })).filter(x => x.o.op !== "trim") ?? [];
  return <section className="panel"><h2>{T("Effects")}</h2><Select label={T("Effect")} value={f.op} onChange={setOp} options={FX.map(x => [x.op, T(x.label)])} help={T(f.help)} />
    {f.knobs.map(k => <Slider key={f.op + k.k} label={T(k.label)} value={v(k)} min={k.min} max={k.max} step={k.step} reset={k.at} format={k.show} onChange={x => setVals(s => ({ ...s, [`${f.op}.${k.k}`]: x }))} />)}
    <div className="row"><Btn small pri disabled={busy || !on} onClick={() => apply({ op: f.op, ...Object.fromEntries(f.knobs.map(k => [k.k, v(k)])) })}>{busy ? T("Working…") : T("Apply")}</Btn></div>
    {list.length > 0 && <div className="col gap4"><span className="lab">{T("On this clip")}</span><div className="row wrap gap4">{list.map(({ o, i }) => <button type="button" key={i} className="chip" disabled={busy} title={T("Remove this effect")} onClick={() => drop(i)}>{fxName(o.op)} <X size={11} /></button>)}</div></div>}</section>;
}
function Pauses({ busy, empty, has, onAdd, onTrim, onShorten }: { busy: boolean; empty: boolean; has: boolean; onAdd: (s: number) => void; onTrim: (limit: number) => void; onShorten: (limit: number, most: number) => void }) {
  const [v, setV] = usePersisted("montage.pause", { add: 1, most: 1.5, quiet: -45 }), n = (p: Partial<typeof v>) => setV(x => ({ ...x, ...p })), limit = 10 ** (v.quiet / 20);
  return <section className="panel"><h2>{T("Pauses")}</h2><Slider label={T("Length of a new pause")} value={v.add} min={.1} max={10} step={.1} format={secs} onChange={add => n({ add })} /><div><Btn small disabled={busy || empty} onClick={() => onAdd(v.add)}>{T("Insert a pause at the line")}</Btn></div>
    <Slider label={T("Longest pause allowed")} value={v.most} min={.2} max={5} step={.1} format={secs} onChange={most => n({ most })} /><div className="row wrap"><Btn small disabled={busy || empty} onClick={() => onShorten(limit, v.most)}>{T("Shorten all longer pauses")}</Btn><Btn small disabled={busy || empty} onClick={() => onTrim(limit)}>{has ? T("Cut quiet ends") : T("Cut quiet ends of all clips")}</Btn></div>
    <details><summary>{T("What counts as silence")}</summary><Slider label={T("Quieter than")} value={v.quiet} min={-70} max={-25} step={1} reset={-45} format={x => T("{0} dBFS", x)} onChange={quiet => n({ quiet })} /></details></section>;
}
function AddSound({ onClose, onPick }: { onClose: () => void; onPick: (l: { src: string; name: string; text: string; g?: string }[], own: boolean) => Promise<void> }) {
  const [list, setList] = useState<Gen[]>([]), [q, setQ] = useState(""), [busy, setBusy] = useState(false), input = useRef<HTMLInputElement>(null);
  useEffect(() => { const t = setTimeout(() => api(`/generations?limit=60${q ? "&q=" + encodeURIComponent(q) : ""}`).then(r => setList(r.items.filter((g: Gen) => !g.missing))).catch(() => { }), q ? 300 : 0); return () => clearTimeout(t); }, [q]);
  const disk = async (files: File[]) => { setBusy(true); const out: { src: string; name: string; text: string }[] = []; for (const f of files) { const r = await attempt(async () => { const b = new FormData(); b.append("file", f, f.name); const u = await api("/upload", b); return api("/montage/import", { upload: u.path }); }); const name = f.name.replace(/\.[^.]+$/, ""); if (r) out.push({ src: r.file, name, text: name }); } if (out.length) await onPick(out, true); setBusy(false); };
  return <Modal title={T("Add sound")} width={640} onClose={onClose}><div className="row wrap"><Btn pri disabled={busy} onClick={() => input.current?.click()}><Upload size={14} />{busy ? T("Adding…") : T("Music or sound from the disk")}</Btn><span className="dim sm">{T("WAV, MP3, FLAC, M4A or OGG. It gets a track of its own.")}</span></div><input ref={input} hidden multiple type="file" accept=".wav,.mp3,.flac,.m4a,.ogg,.opus,.aac" onChange={e => { const f = [...e.target.files ?? []]; e.target.value = ""; if (f.length) disk(f); }} />
    <div className="row"><h3 className="grow"><Mic2 size={13} style={{ verticalAlign: -2 }} /> {T("Your recordings")}</h3><input type="search" style={{ width: 230 }} aria-label={T("Search recordings")} placeholder={T("Search recordings")} value={q} onChange={e => setQ(e.target.value)} /></div>
    <div className="list" style={{ maxHeight: 340, overflow: "auto" }}>{list.map(g => <div key={g.id} className="item"><PlayBtn small track={{ path: g.file, title: g.voice_name || T("Recording") }} /><span className="grow clip">{g.voice_name} <span className="mu">{g.clean_text}</span></span><span className="dim sm num">{dur(g.duration)}</span><Btn small disabled={busy} onClick={() => onPick([{ src: g.file, name: g.voice_name, text: g.clean_text, g: g.id }], false)}>{T("Add")}</Btn></div>)}{!list.length && <p className="dim">{T("Nothing found.")}</p>}</div></Modal>;
}
