/** What the timeline editor can do to clips. Everything returns new clips and leaves the old ones alone, so undo only has to keep them. */
import type { Dict } from "./types";
import { uid } from "./store";
import { endOf, len, spoken, type Clip } from "./mixer";

export const TINY = .02;
const round = (v: number) => Math.round(v * 1e4) / 1e4;
/** One clip cut at a time of the timeline. The halves keep the fades of their outer ends. */
export function halves(c: Clip, t: number): [Clip, Clip] {
  const k = round(c.a + t - c.at);
  return [{ ...c, b: k, fout: 0, tail: 0, fin: Math.min(c.fin ?? 0, k - c.a) }, { ...c, id: uid(), at: round(t), a: k, fin: 0, fout: Math.min(c.fout ?? 0, c.b - k), tail: Math.min(c.tail ?? 0, round(c.b - k)) }];
}
export const splitAt = (clips: Clip[], t: number, only: (c: Clip) => boolean = () => true) => clips.flatMap(c => only(c) && t > c.at + TINY && t < endOf(c) - TINY ? halves(c, t) : [c]);
export const inside = (c: Clip, a: number, b: number) => c.at >= a - TINY && endOf(c) <= b + TINY;
/** Moves everything that starts at `from` or later. */
export const shift = (clips: Clip[], from: number, by: number) => clips.map(c => c.at >= from - .001 ? { ...c, at: round(Math.max(0, c.at + by)) } : c);
/** Cuts a time range out of some tracks. With `close`, what comes later on every track moves into the gap. */
export function cutRange(clips: Clip[], a: number, b: number, on: (c: Clip) => boolean, close: boolean) {
  const left = splitAt(splitAt(clips, a, on), b, on).filter(c => !(on(c) && inside(c, a, b)));
  return close ? shift(left, b - TINY, a - b) : left; // a clip that starts right at the edge was not cut, so it counts as later
}
/** With `close`, the gap closes too, and of the pauses before and after only the longer one stays. */
export function removeClips(clips: Clip[], ids: Set<string>, close: boolean) {
  const gone = clips.filter(c => ids.has(c.id)).sort((x, y) => y.at - x.at); let left = clips.filter(c => !ids.has(c.id));
  if (close) for (const c of gone) {
    const a = c.at, b = spoken(c), later = left.filter(x => x.at >= b - .001); if (!later.length) continue;
    if (left.some(x => x.at < b - .001 && spoken(x) > a + .001 && !(x.at <= a && spoken(x) >= b))) continue; // somebody else speaks here; music underneath does not count
    const next = Math.min(...later.map(x => x.at)), before = Math.max(0, ...left.filter(x => spoken(x) <= a + .001).map(spoken)); left = shift(left, b, -(b - a) - Math.min(next - b, a - before));
  }
  return left;
}
/** Room for something new: what follows moves right, and a clip that is in the way is cut. */
export const makeRoom = (clips: Clip[], t: number, secs: number, on: (c: Clip) => boolean = () => true) => shift(splitAt(clips, t, on), t - TINY, secs);

// ---- Effects ----
/** Effects that keep the length, so the edges of a clip can still be pulled out afterwards. */
const SAME = ["highpass", "lowpass", "bass", "treble", "denoise", "deess", "compress", "phone", "pitch"], PACE = ["stretch", "speed"], TAIL = ["echo", "reverb"];
export function addFx(c: Clip, op: Dict): Clip {
  const old = c.ops.findIndex(o => o.op === op.op); if (old >= 0 && op.op !== "reverse" && old === c.ops.length - 1) c = dropFx(c, old);
  const alone = { op: "trim", start: round(c.a), end: round(c.b) }, size = len(c), cut = c.dur > 60 && size < c.dur / 4 && !PACE.includes(op.op);
  if (PACE.includes(op.op)) return { ...c, ops: [...c.ops, op], a: round(c.a / op.ratio), b: round(c.b / op.ratio), tail: round((c.tail ?? 0) / op.ratio) };
  if (SAME.includes(op.op) && !cut) return { ...c, ops: [...c.ops, op] };
  const whole = c.a < .001 && c.b > c.dur - .001, ops = [...c.ops, ...(whole ? [] : [alone]), op];
  return { ...c, ops, a: 0, b: TAIL.includes(op.op) ? 1e6 : round(size), ...(TAIL.includes(op.op) && { tail: -(size - (c.tail ?? 0)) }) }; // the new length is known when the file is ready
}
export function dropFx(c: Clip, i: number): Clip {
  const op = c.ops[i], ops = c.ops.filter((_, k) => k !== i), prev = ops[i - 1];
  if (PACE.includes(op.op)) return { ...c, ops, a: round(c.a * op.ratio), b: round(c.b * op.ratio), tail: round((c.tail ?? 0) * op.ratio) };
  const n = TAIL.includes(op.op) ? { ...c, ops, tail: 0, b: Math.max(c.a + TINY, round(c.b - (c.tail ?? 0))) } : { ...c, ops };
  return prev?.op === "trim" && i === ops.length ? { ...n, ops: ops.slice(0, -1), a: round(prev.start + n.a), b: round(Math.min(prev.end, prev.start + n.b)) } : n; // the trim was only there for this effect
}
/** Takes the finished file into a clip, once the effects are applied. */
export function settle(c: Clip, made: Dict, was: Clip): Clip {
  const n = { ...c, ...made } as Clip; if (made.missing) return { ...was, missing: true };
  if (c.b === 1e6) { n.b = round(made.dur); n.tail = Math.max(0, round(made.dur + (c.tail ?? 0))); }
  n.b = Math.min(n.b, round(made.dur)); n.a = Math.max(0, Math.min(n.a, n.b - TINY)); return n;
}

// ---- Quiet places ----
export interface Peaks { duration: number; per_second: number; max: number[]; min: number[] }
/** Parts of a clip that are louder than the limit, in seconds of the timeline. Pauses shorter than a quarter of a second do not split them. */
export function loudParts(c: Clip, p: Peaks, limit: number) {
  const k = p.per_second, out: [number, number][] = [], i1 = Math.min(p.max.length, Math.floor(c.b * k));
  for (let i = Math.floor(c.a * k); i < i1; i++) if (p.max[i] > limit || p.min[i] < -limit) { const a = c.at + i / k - c.a, b = a + 1 / k, l = out[out.length - 1]; if (l && a - l[1] < .25) l[1] = b; else out.push([a, b]); }
  return out;
}
export function trimQuiet(c: Clip, p: Peaks, limit: number): Clip {
  const l = loudParts(c, p, limit); if (!l.length) return c;
  const a = Math.max(c.at, l[0][0] - .04), b = Math.min(endOf(c), l[l.length - 1][1] + .1); return { ...c, a: round(c.a + a - c.at), b: round(c.a + b - c.at), at: round(a), tail: Math.max(0, round((c.tail ?? 0) - (endOf(c) - b))) };
}
/** Makes every silence longer than `most` exactly that long, on all tracks together. Returns the clips and the number of places. */
export function shortenPauses(clips: Clip[], peaks: Map<string, Peaks>, limit: number, most: number): [Clip[], number] {
  const loud = clips.filter(c => !c.missing).flatMap(c => { const p = peaks.get(c.file); return p ? loudParts(c, p, limit) : [[c.at, endOf(c)] as [number, number]]; }).sort((x, y) => x[0] - y[0]), gaps: [number, number][] = [];
  let end = 0; for (const [a, b] of loud) { if (a - end > most + .05) gaps.push([end, a]); end = Math.max(end, b); }
  let out = clips; for (const [a, b] of gaps.reverse()) { const over = b - a - most, mid = a + most / 2; out = cutRange(out, mid, mid + over, () => true, true); }
  return [out, gaps.length];
}
