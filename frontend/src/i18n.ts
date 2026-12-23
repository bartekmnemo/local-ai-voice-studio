/** Interface language. English is the source text; pl.ts holds the Polish version of every sentence. */
import { PL, PL_BACKEND } from "./pl";

export type Lang = "en" | "pl";
type Arg = string | number | null | undefined | false;
let lang: Lang = "en";
export const pick = (choice?: string): Lang => choice === "pl" || choice === "en" ? choice : /^pl\b/i.test(window.studio?.language ?? navigator.language) ? "pl" : "en";
export const setLang = (l: Lang) => { lang = l; document.documentElement.lang = l; window.studio?.setLanguage?.(l).catch(() => { }); };
export const getLang = () => lang;
const form = (n: number, [one, few, many]: string[]) => n === 1 ? one : n % 10 > 1 && n % 10 < 5 && (n % 100 < 12 || n % 100 > 14) ? few : many;
const fill = (s: string, a: Arg[]) => a.length ? s.replace(/\{(\d)(?::([^}]+))?\}/g, (_, i, forms) => { const v = a[+i]; return forms ? form(Number(v), forms.split("|")) : v == null || v === false ? "" : String(v); }) : s;

/** Translates a sentence of the interface. {0}, {1}... are filled with the arguments. */
export const T = (s: string, ...a: Arg[]): string => fill(lang === "pl" ? PL[s] ?? s : s, a);
/** The same for a counted thing: one form for exactly 1, another for the rest. {0} is the number. */
export const N = (n: number, one: string, many: string, ...a: Arg[]) => T(n === 1 ? one : many, n, ...a);

// The longest sentence is tried first, so a short one never swallows part of it.
const patterns = Object.keys(PL_BACKEND).filter(k => /\{\d\}/.test(k)).sort((a, b) => b.length - a.length).map(k => ({ out: PL_BACKEND[k], re: new RegExp("^" + k.replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{\d\}/g, "([\\s\\S]*?)") + "$"), order: [...k.matchAll(/\{(\d)\}/g)].map(m => +m[1]) }));
/** Translates text that came from the backend: known sentences, with any names and numbers inside them. Unknown text stays as it is. */
export function Tb<S extends string | null | undefined>(s: S): S {
  if (lang === "en" || !s) return s;
  const known = PL_BACKEND[s] ?? PL[s]; if (known) return known as S;
  for (const p of patterns) { const m = p.re.exec(s); if (m) { const a: string[] = []; p.order.forEach((n, i) => { const v = m[i + 1]; a[n] = /[.!?]$/.test(v) ? Tb(v) : v; /* a whole sentence inside a sentence; names stay as they are */ }); return fill(p.out, a) as S; } }
  return s;
}
const TEXT = new Set(["label", "about", "help", "description", "quality", "license", "why", "feature", "group", "message", "note", "error", "stage", "detail", "name"]);
/** Translates the named text fields of a backend answer. Everything else, such as ids and model input, is left alone. */
export function localize<V>(v: V, fields = TEXT): V {
  if (lang === "en" || !v || typeof v !== "object") return v;
  if (Array.isArray(v)) return v.map(x => localize(x, fields)) as V;
  return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, typeof x === "string" && fields.has(k) ? Tb(x) : localize(x, fields)])) as V;
}
