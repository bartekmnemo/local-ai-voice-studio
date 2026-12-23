import { useSyncExternalStore } from "react";
import { media, toast } from "./store";
export interface Track { path: string; title: string; sub?: string }
interface P { track: Track | null; playing: boolean; time: number; duration: number; rate: number; volume: number; loop: { a: number; b: number } | null }
const el = new Audio(); el.preservesPitch = true;
let s: P = { track: null, playing: false, time: 0, duration: 0, rate: 1, volume: 1, loop: null };
const subs = new Set<() => void>();
const set = (p: Partial<P>) => { s = { ...s, ...p }; subs.forEach(f => f()); };
let raf = 0;
const tick = () => { if (s.loop && el.currentTime >= s.loop.b) { el.pause(); el.currentTime = s.loop.a; } set({ time: el.currentTime }); if (!el.paused) raf = requestAnimationFrame(tick); };
el.onplay = () => { set({ playing: true }); cancelAnimationFrame(raf); tick(); };
el.onpause = () => set({ playing: false, time: el.currentTime });
el.onended = () => set({ playing: false });
el.onseeked = () => set({ time: el.currentTime });
el.onloadedmetadata = () => set({ duration: el.duration });
el.onerror = () => { if (el.getAttribute("src")) { set({ playing: false }); toast("This recording could not be played. The file may have been moved.", "error"); } };
const play = () => el.play().catch(() => { });
export const player = {
  get: () => s,
  /** Plays a track, or toggles it when it is already the current one. `at` keeps the position for A/B comparison. */
  toggle(t: Track, at?: number) {
    if (s.track?.path === t.path && at === undefined) return void (el.paused ? play() : el.pause());
    if (s.track?.path !== t.path) { el.src = media(t.path); el.playbackRate = s.rate; set({ track: t, time: 0, loop: null }); }
    if (at !== undefined) { const go = () => { el.currentTime = Math.min(at, (el.duration || at) - 0.02); }; el.readyState ? go() : el.addEventListener("loadedmetadata", go, { once: true }); }
    play();
  },
  playPause() { if (s.track) el.paused ? play() : el.pause(); },
  seek(t: number) { el.currentTime = Math.max(0, t); set({ time: el.currentTime }); },
  range(a: number, b: number) { s.loop = { a, b }; el.currentTime = a; play(); },
  clearRange() { set({ loop: null }); },
  swap(t: Track) { const at = el.currentTime, on = !el.paused; el.src = media(t.path); el.playbackRate = s.rate; set({ track: t, loop: null }); el.addEventListener("loadedmetadata", () => { el.currentTime = Math.min(at, el.duration); if (on) play(); }, { once: true }); },
  rate(r: number) { el.playbackRate = r; set({ rate: r }); },
  volume(v: number) { el.volume = v; set({ volume: v }); },
  stop() { el.pause(); el.removeAttribute("src"); set({ track: null, playing: false, time: 0, duration: 0 }); },
};
export const usePlayer = () => useSyncExternalStore(f => { subs.add(f); return () => subs.delete(f); }, () => s);
