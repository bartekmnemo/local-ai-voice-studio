import type { Dict } from "./types";
import { player } from "./player";

export interface Clip { id: string; track: string; src: string; ops: Dict[]; at: number; a: number; b: number; gain: number; fin?: number; fout?: number; tail?: number; text?: string; line?: string; g?: string; file: string; dur: number; sr: number; ch: number; missing?: boolean }
export interface TrackRow { id: string; name: string; gain: number; mute?: boolean; solo?: boolean }
export const len = (c: Clip) => c.b - c.a, endOf = (c: Clip) => c.at + c.b - c.a;
/** Where a clip ends for whatever follows it. An echo may still die away after that. */
export const spoken = (c: Clip) => endOf(c) - (c.tail ?? 0);

/** Fades of every clip. Two clips that overlap on one track blend into each other. The saved file follows the same rule (montage.py). */
export function fades(clips: Clip[]) {
  const out = new Map(clips.map(c => [c.id, [c.fin ?? 0, c.fout ?? 0] as [number, number]])), rows = new Map<string, Clip[]>();
  for (const c of clips) { const r = rows.get(c.track); r ? r.push(c) : rows.set(c.track, [c]); }
  for (const r of rows.values()) { r.sort((x, y) => x.at - y.at); for (let i = 1; i < r.length; i++) { const p = r[i - 1], c = r[i], over = spoken(p) - c.at; if (over > .001 && over < Math.min(len(p), len(c))) { const f = out.get(p.id)!, g = out.get(c.id)!; f[1] = Math.max(f[1], over + (p.tail ?? 0)); g[0] = Math.max(g[0], over); } } }
  return out;
}
export const audible = (clips: Clip[], tracks: TrackRow[]) => { const solo = tracks.some(t => t.solo), on = new Map(tracks.filter(t => !t.mute && (t.solo || !solo)).map(t => [t.id, t.gain])); return clips.filter(c => !c.missing && len(c) > 0 && on.has(c.track)).map(c => ({ c, vol: 10 ** ((c.gain + on.get(c.track)!) / 20) })); };

// ---- Sound pieces ----
const PIECE = 15, AHEAD = 8, store = new Map<string, Promise<AudioBuffer>>();
function piece(c: Clip, k: number) {
  const key = `${c.file}|${k}`; let p = store.get(key);
  if (p) { store.delete(key); store.set(key, p); return p; }
  p = fetch(`/api/montage/piece?path=${encodeURIComponent(c.file)}&start=${k * PIECE}&seconds=${PIECE}`).then(async r => {
    if (!r.ok) throw new Error(String(r.status));
    const ch = +r.headers.get("X-Channels")!, x = new Int16Array(await r.arrayBuffer()), n = Math.max(1, x.length / ch), b = new AudioBuffer({ length: n, numberOfChannels: ch, sampleRate: +r.headers.get("X-Rate")! });
    for (let i = 0; i < ch; i++) { const d = b.getChannelData(i); for (let j = 0; j < x.length / ch; j++) d[j] = x[j * ch + i] / 32768; }
    return b;
  });
  p.catch(() => store.delete(key)); store.set(key, p); if (store.size > 48) store.delete(store.keys().next().value!);
  return p;
}

// ---- Playing ----
/** Plays the timeline from its clips, without joining them into a file first. Changes are heard while it plays. */
class Mixer {
  playing = false; onchange = () => { };
  private ctx: AudioContext | null = null; private out: GainNode | null = null; private zero = 0; private at = 0; private stopAt = Infinity; private limit = Infinity; private from = 0; private timer = 0; private turn = 0;
  private done = new Set<string>(); private nodes = new Set<AudioScheduledSourceNode>(); private clips: Clip[] = []; private tracks: TrackRow[] = [];
  /** Where the sound is now, in seconds of the timeline. */
  time() { return this.playing && this.ctx && this.zero ? Math.min(Math.max(this.from, this.ctx.currentTime - this.zero), this.stopAt) : this.at; }
  async play(clips: Clip[], tracks: TrackRow[], at: number, end = Infinity) {
    this.stop(); if (player.get().playing) player.playPause();
    const turn = ++this.turn, heard = audible(clips, tracks); if (!heard.length) return;
    this.clips = clips; this.tracks = tracks; this.at = this.from = at; this.zero = 0; this.limit = end; this.stopAt = Math.min(end, Math.max(...heard.map(x => endOf(x.c)))); if (at >= this.stopAt - .01) return;
    this.playing = true; this.onchange();
    const rate = Math.max(...heard.map(x => x.c.sr)); if (this.ctx?.sampleRate !== rate) { this.ctx?.close().catch(() => { }); this.ctx = new AudioContext({ sampleRate: rate }); this.out = null; }
    const ctx = this.ctx!; if (!this.out) { this.out = ctx.createGain(); this.out.connect(ctx.destination); } this.out.gain.value = player.get().volume;
    await Promise.all([ctx.resume(), ...heard.filter(x => x.c.at < at + 1 && endOf(x.c) > at).map(x => piece(x.c, Math.floor((x.c.a + Math.max(0, at - x.c.at)) / PIECE)).catch(() => { }))]);
    if (turn !== this.turn) return;
    this.zero = ctx.currentTime + .06 - at; this.fill(); this.timer = window.setInterval(() => this.fill(), 200);
  }
  /** The timeline changed while it plays. */
  update(clips: Clip[], tracks: TrackRow[]) { this.clips = clips; this.tracks = tracks; if (!this.playing || !this.zero) return; const heard = audible(clips, tracks); this.silence(); if (!heard.length) return this.stop(); this.stopAt = Math.min(this.limit, Math.max(...heard.map(x => endOf(x.c)))); this.fill(); }
  volume(v: number) { if (this.out) this.out.gain.value = v; }
  stop() { if (this.playing) this.at = this.time(); this.turn++; clearInterval(this.timer); this.silence(); if (this.playing) { this.playing = false; this.onchange(); } }
  private silence() { for (const n of this.nodes) { n.onended = null; try { n.stop(); } catch { /* not started yet */ } n.disconnect(); } this.nodes.clear(); this.done.clear(); }
  private fill() {
    const ctx = this.ctx!, now = this.time(); if (now >= this.stopAt - .005) { this.stop(); return; }
    const heard = audible(this.clips, this.tracks), soft = fades(heard.map(x => x.c)), turn = this.turn, clips = this.clips;
    for (const { c, vol } of heard) {
      if (c.at > now + AHEAD || endOf(c) <= now) continue;
      const first = Math.floor((c.a + Math.max(0, now - c.at)) / PIECE), last = Math.floor((Math.min(c.b, c.a + now + AHEAD - c.at) - 1e-6) / PIECE);
      for (let k = first; k <= last; k++) {
        const key = `${c.id}|${k}`; if (this.done.has(key)) continue; this.done.add(key);
        piece(c, k).then(buf => {
          if (turn !== this.turn || clips !== this.clips || !this.playing) return;
          const a = Math.max(c.a, k * PIECE), b = Math.min(c.b, k * PIECE + buf.duration, c.a + this.stopAt - c.at); let start = c.at + a - c.a, stop = c.at + b - c.a; const early = ctx.currentTime + .01 - this.zero, skip = Math.max(0, early - start); start += skip; if (start >= stop - .002) return;
          const n = ctx.createBufferSource(), g = ctx.createGain(), [fin, fout] = soft.get(c.id)!, end = endOf(c), T0 = this.zero; n.buffer = buf; n.connect(g); g.connect(this.out!);
          const env = (t: number) => vol * Math.sin(Math.min(1, Math.max(0, (t - c.at) / Math.max(.002, fin))) * Math.PI / 2) * Math.sin(Math.min(1, Math.max(0, (end - t) / Math.max(.002, fout))) * Math.PI / 2), curve = (x: number, y: number) => { const m = Math.max(2, Math.min(200, Math.ceil((y - x) * 100))); g.gain.setValueCurveAtTime(Float32Array.from({ length: m }, (_, i) => env(x + (y - x) * i / (m - 1))), T0 + x, y - x); };
          const up = Math.min(stop, c.at + Math.max(.002, fin)), down = Math.max(start, end - Math.max(.002, fout));
          if (up >= down) curve(start, stop); else { if (start < up - .0005) { g.gain.setValueAtTime(env(start), ctx.currentTime); curve(start, up); } else g.gain.setValueAtTime(vol, ctx.currentTime); if (down < stop - .0005) curve(down, stop); }
          n.start(T0 + start, a - k * PIECE + skip, stop - start); this.nodes.add(n); n.onended = () => { this.nodes.delete(n); g.disconnect(); };
        }).catch(() => { });
      }
    }
  }
}
export const mixer = new Mixer();
