import { useSyncExternalStore } from "react";
import { T } from "./i18n";
import { gens, get as app, LIVE, media, onEvent, toast } from "./store";
import type { Dict, Gen, Job } from "./types";
export interface Track { path: string; title: string; sub?: string }
interface P { track: Track | null; playing: boolean; time: number; duration: number; rate: number; volume: number; loop: { a: number; b: number } | null; live: boolean }
const el = new Audio(); el.preservesPitch = true;
let s: P = { track: null, playing: false, time: 0, duration: 0, rate: 1, volume: 1, loop: null, live: false };
const subs = new Set<() => void>();
const set = (p: Partial<P>) => { s = { ...s, ...p }; subs.forEach(f => f()); };
let raf = 0;
const tick = () => { if (s.loop && el.currentTime >= s.loop.b) { el.pause(); el.currentTime = s.loop.a; } set({ time: el.currentTime }); if (!el.paused) raf = requestAnimationFrame(tick); };
el.onplay = () => { set({ playing: true }); cancelAnimationFrame(raf); tick(); };
el.onpause = () => { if (!live) set({ playing: false, time: el.currentTime }); };
el.onended = () => { const n = after.shift(); if (n) { open(n, 0, true); return; } set({ playing: false }); };
/** What plays next when a whole script is listened to. Any other click on a recording ends the list. */
let after: Track[] = [];
el.onseeked = () => { if (!live) set({ time: el.currentTime }); };
el.onloadedmetadata = () => set({ duration: el.duration });
el.onerror = () => { if (el.getAttribute("src")) { set({ playing: false }); toast(T("This recording could not be played. The file may have been moved."), "error"); } };
const play = () => el.play().catch(() => { });
/** Loads a file at a position. Used when the live sound hands over to the finished recording. */
const open = (t: Track, at: number, on: boolean) => { el.src = media(t.path); el.playbackRate = s.rate; set({ track: t, loop: null, live: false, playing: on, time: at }); el.addEventListener("loadedmetadata", () => { el.currentTime = Math.min(at, el.duration); if (on) play(); }, { once: true }); };

// ---- Sound that is still being made ----
/** Pieces arrive from the engine and are lined up one after another. When the file is ready, it takes over at the first pause, seek or at the end. */
interface Live { job: string; ctx: AudioContext; gain: GainNode; wait: Float32Array[]; held: number; made: number; next: number; shift: number; going: boolean; first: number; lead: number; about: number; end: boolean; file: Track | null; raf: number; paused: boolean }
let live: Live | null = null;
const position = (l: Live) => l.going ? Math.max(0, Math.min(l.ctx.currentTime - l.shift, l.made - l.held)) : l.made - l.held;
function flush(l: Live) {
  if (!l.going) {
    // Start when what is ready lasts until the rest is made, going by the speed so far.
    const took = (performance.now() - l.first) / 1000, speed = (l.made - l.lead) / Math.max(took, .01) || .01, left = Math.max(0, l.about * 1.15 - l.made), need = Math.min(8, .5 + left * Math.max(0, 1 / speed - 1));
    if (!l.end && (took < .5 || l.held < need)) return; // half a second is enough to judge the speed
    if (!l.held) return; l.going = true; l.next = l.ctx.currentTime + .05; l.shift = l.next - (l.made - l.held);
  } else if (l.next < l.ctx.currentTime + .01 && l.held) { // the engine fell behind, so collect a little first
    if (!l.end) { l.going = false; return; }
    l.next = l.ctx.currentTime + .02; l.shift = l.next - (l.made - l.held);
  }
  for (const x of l.wait) { const b = l.ctx.createBuffer(1, x.length, l.ctx.sampleRate); b.copyToChannel(x as Float32Array<ArrayBuffer>, 0); const n = l.ctx.createBufferSource(); n.buffer = b; n.connect(l.gain); n.start(l.next); l.next += b.duration; }
  l.wait = []; l.held = 0;
}
function follow() {
  const l = live; if (!l) return; const t = position(l); set({ time: t, duration: l.file ? s.duration : Math.max(l.made, l.about), playing: !l.paused });
  if (l.end && l.file && !l.held && l.going && l.ctx.currentTime >= l.next) { const f = l.file; const end = s.duration; close(); open(f, end, false); return; }
  l.raf = requestAnimationFrame(follow);
}
function close() { const l = live; live = null; if (l) { cancelAnimationFrame(l.raf); l.ctx.close().catch(() => { }); } }
/** Leaves live sound for the finished file. Before the file exists, sound can only be paused. */
function settle(on: boolean, at?: number) { const l = live!; if (!l.file) return false; const t = at ?? position(l), f = l.file; close(); open(f, t, on); return true; }

// ---- Playing new recordings by themselves ----
/** Jobs the user started here and is waiting for. Queued batches are never in this list. */
const mine = new Map<string, { title: string; sub: string; quiet: boolean }>();
export const autoplay = () => app().boot?.settings.autoplay !== false;
/** Never over something that is playing, and never while another program is in front. */
const free = () => autoplay() && !s.playing && document.hasFocus();
onEvent("started", (j: Job) => { if (mine.size > 50) mine.delete(mine.keys().next().value!); mine.set(j.id, { title: app().voices.find(v => v.id === j.payload.voice_id)?.name ?? T("New recording"), sub: String(j.payload.text ?? j.title).slice(0, 90), quiet: false }); });
const label = (g: Gen): Track => ({ path: g.file, title: g.voice_name || T("New recording"), sub: g.clean_text.slice(0, 90) });
function ready(t: Track, at = 0) {
  if (free()) return player.toggle(t, at);
  if (!autoplay() || document.hasFocus()) return;
  window.studio?.attention?.();
  addEventListener("focus", () => toast(T("Your recording is ready."), "ok", { label: T("Play"), run: () => player.toggle(t, at) }), { once: true });
}
onEvent("live", (d: Dict) => {
  const m = mine.get(d.job); if (!m) return;
  if (live?.job !== d.job) {
    if (m.quiet) return; if (!free() || s.rate !== 1) { m.quiet = true; return; }
    player.stop(); const ctx = new AudioContext({ sampleRate: d.sr }), gain = ctx.createGain(); gain.gain.value = s.volume; gain.connect(ctx.destination);
    live = { job: d.job, ctx, gain, wait: [], held: 0, made: 0, next: 0, shift: 0, going: false, first: performance.now(), lead: 0, about: d.about, end: false, file: null, raf: 0, paused: false };
    set({ track: { path: "live:" + d.job, title: m.title, sub: m.sub }, live: true, loop: null, time: 0 }); follow();
  }
  const l = live!, raw = Uint8Array.from(atob(d.pcm), c => c.charCodeAt(0)), pcm = new Int16Array(raw.buffer), gap = Math.round(d.silence * d.sr), x = new Float32Array(gap + pcm.length);
  for (let i = 0; i < pcm.length; i++) x[gap + i] = pcm[i] / 32768;
  l.wait.push(x); l.held += x.length / d.sr; l.made += x.length / d.sr; l.lead ||= l.made; flush(l);
});
onEvent("generation", (g: Gen & { job_id?: string }) => {
  const m = g.job_id && mine.get(g.job_id); if (!m || g.kind === "reference") return;
  mine.delete(g.job_id!); // only the first version of several
  if (live?.job === g.job_id) { live!.end = true; live!.file = label(g); set({ track: live!.file, live: false, duration: g.duration }); flush(live!); } else ready(label(g));
});
/** A redone part keeps its recording, so it is played from the place that changed. */
onEvent("job", async (j: Job) => {
  if (!mine.has(j.id) || LIVE.includes(j.status)) return;
  mine.delete(j.id);
  if (live?.job === j.id && !live.file) player.stop(); // cancelled or failed
  if (j.type === "segment" && j.status === "completed") { const [g] = await gens(j.result!.generations); if (g) ready(label(g), j.result!.at ?? 0); }
});

export const player = {
  get: () => s,
  /** Plays several recordings in order. */
  list(ts: Track[]) { if (!ts.length) return; player.toggle(ts[0], 0); after = ts.slice(1); },
  /** Plays a track, or toggles it when it is already the current one. `at` keeps the position for A/B comparison. */
  toggle(t: Track, at?: number) {
    if (s.track?.path !== t.path || at !== undefined) after = [];
    if (live && s.track?.path === t.path && at === undefined) return player.playPause();
    if (live) close();
    if (s.track?.path === t.path && at === undefined) return void (el.paused ? play() : el.pause());
    if (s.track?.path !== t.path || s.live) { el.src = media(t.path); el.playbackRate = s.rate; set({ track: t, time: 0, loop: null, live: false }); }
    if (at !== undefined) { const go = () => { el.currentTime = Math.max(0, Math.min(at, (el.duration || at) - 0.02)); }; el.readyState ? go() : el.addEventListener("loadedmetadata", go, { once: true }); }
    play();
  },
  playPause() {
    if (live) { if (settle(live.paused)) return; live.paused = !live.paused; live.paused ? live.ctx.suspend() : live.ctx.resume(); set({ playing: !live.paused }); return; }
    if (s.track) el.paused ? play() : el.pause();
  },
  seek(t: number) { if (live) return void settle(!live.paused, Math.max(0, t)); el.currentTime = Math.max(0, t); set({ time: el.currentTime }); },
  range(a: number, b: number) { if (live && !settle(false)) return; s.loop = { a, b }; el.currentTime = a; play(); },
  clearRange() { set({ loop: null }); },
  swap(t: Track) { if (live) close(); const at = el.currentTime, on = !el.paused; el.src = media(t.path); el.playbackRate = s.rate; set({ track: t, loop: null, live: false }); el.addEventListener("loadedmetadata", () => { el.currentTime = Math.min(at, el.duration); if (on) play(); }, { once: true }); },
  rate(r: number) { set({ rate: r }); el.playbackRate = r; if (live) settle(!live.paused); },
  volume(v: number) { el.volume = v; if (live) live.gain.gain.value = v; set({ volume: v }); },
  stop() { after = []; close(); el.pause(); el.removeAttribute("src"); set({ track: null, playing: false, time: 0, duration: 0, live: false }); },
};
/** Whether this very file is playing. Lists use it, so that a thousand rows do not redraw on every frame. */
export const usePlaying = (path: string) => useSyncExternalStore(f => { subs.add(f); return () => subs.delete(f); }, () => s.playing && s.track?.path === path);
export const usePlayer = () => useSyncExternalStore(f => { subs.add(f); return () => subs.delete(f); }, () => s);
