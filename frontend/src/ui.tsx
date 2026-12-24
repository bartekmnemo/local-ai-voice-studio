import { T } from "./i18n";
import { useEffect, useId, useRef, useState, type ButtonHTMLAttributes, type CSSProperties, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, FolderOpen, Info, RotateCcw, X, XCircle } from "lucide-react";
import { api, attempt, dismiss, get, LIVE, use, useJob, usePersisted } from "./store";
import type { Param, Voice } from "./types";

type B = ButtonHTMLAttributes<HTMLButtonElement> & { pri?: boolean; ghost?: boolean; small?: boolean; icon?: boolean; big?: boolean; danger?: boolean; on?: boolean };
export function Btn({ pri, ghost, small, icon, big, danger, on, className = "", ...p }: B) {
  return <button type="button" {...p} aria-label={p["aria-label"] ?? (icon ? p.title : undefined)} className={["btn", pri && "pri", ghost && "ghost", small && "small", icon && "icon", big && "big", danger && "danger", on && "on", className].filter(Boolean).join(" ")} />;
}
export function Field({ label, help, children, style }: { label: ReactNode; help?: ReactNode; children: (id: string) => ReactNode; style?: CSSProperties }) {
  const id = useId();
  return <div className="field" style={style}><label htmlFor={id}>{label}</label>{children(id)}{help && <span className="help">{help}</span>}</div>;
}
export const Text = ({ label, value, onChange, help, ...p }: { label: ReactNode; value: string; onChange: (v: string) => void; help?: ReactNode; placeholder?: string; autoFocus?: boolean; maxLength?: number }) =>
  <Field label={label} help={help}>{id => <input id={id} type="text" value={value} onChange={e => onChange(e.target.value)} {...p} />}</Field>;
export const Area = ({ label, value, onChange, help, rows = 4, ...p }: { label: ReactNode; value: string; onChange: (v: string) => void; help?: ReactNode; rows?: number; placeholder?: string }) =>
  <Field label={label} help={help}>{id => <textarea id={id} rows={rows} style={{ "--rows": rows } as CSSProperties} value={value} onChange={e => onChange(e.target.value)} {...p} />}</Field>;
export const Select = ({ label, value, onChange, options, help, disabled }: { label: ReactNode; value: string; onChange: (v: string) => void; options: [string, string][] | Record<string, string>; help?: ReactNode; disabled?: boolean }) =>
  <Field label={label} help={help}>{id => <select id={id} value={value} disabled={disabled} onChange={e => onChange(e.target.value)}>{(Array.isArray(options) ? options : Object.entries(options)).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>}</Field>;
export const Check = ({ label, checked, onChange, help, disabled }: { label: ReactNode; checked: boolean; onChange: (v: boolean) => void; help?: ReactNode; disabled?: boolean }) =>
  <label className="check"><input type="checkbox" checked={checked} disabled={disabled} onChange={e => onChange(e.target.checked)} /><span>{label}{help && <span className="help" style={{ display: "block" }}>{help}</span>}</span></label>;
export function Num({ label, value, onChange, min, max, step = 1, help, unit, empty }: { label: ReactNode; value: number | null; onChange: (v: number | null) => void; min?: number; max?: number; step?: number; help?: ReactNode; unit?: string; empty?: string }) {
  const [t, setT] = useState<string | null>(null);
  const commit = () => { if (t === null) return; const v = parseFloat(t.replace(",", ".")); if (t.trim() === "" && empty !== undefined) onChange(null); else if (isFinite(v)) onChange(Math.min(max ?? Infinity, Math.max(min ?? -Infinity, v))); setT(null); };
  return <Field label={<>{label}{unit && <span className="dim"> ({unit})</span>}</>} help={help}>{id => <input id={id} type="text" inputMode="decimal" value={t ?? (value ?? "")} placeholder={empty} onChange={e => setT(e.target.value)} onBlur={commit}
    onKeyDown={e => { if (e.key === "Enter") commit(); else if (e.key === "ArrowUp" || e.key === "ArrowDown") { e.preventDefault(); const v = +(((value ?? 0) + (e.key === "ArrowUp" ? step : -step)).toFixed(4)); onChange(Math.min(max ?? Infinity, Math.max(min ?? -Infinity, v))); setT(null); } }} />}</Field>;
}
export function Slider({ label, value, onChange, min, max, step, help, format, reset }: { label: ReactNode; value: number; onChange: (v: number) => void; min: number; max: number; step: number; help?: ReactNode; format?: (v: number) => string; reset?: number }) {
  return <Field help={help} label={<span className="row between"><span>{label}</span><span className="num row gap4" style={{ color: "var(--tx)" }}>{reset !== undefined && value !== reset && <button type="button" title={T("Back to default")} aria-label={T("Back to default")} style={{ all: "unset", cursor: "pointer", display: "flex", color: "var(--dim)" }} onClick={e => { e.preventDefault(); onChange(reset); }}><RotateCcw size={11} /></button>}{format ? format(value) : value}</span></span>}>
    {id => <input id={id} type="range" min={min} max={max} step={step} value={value} onChange={e => onChange(+e.target.value)} />}</Field>;
}
export function Seg<T extends string>({ value, onChange, options, label }: { value: T; onChange: (v: T) => void; options: { id: T; label: string; disabled?: string | false }[]; label: string }) {
  return <div className="seg" role="group" aria-label={label}>{options.map(o => <button key={o.id} type="button" className={value === o.id ? "on" : ""} aria-pressed={value === o.id} disabled={!!o.disabled} title={o.disabled || undefined} onClick={() => onChange(o.id)}>{o.label}</button>)}</div>;
}
export const Badge = ({ tone = "", children, title }: { tone?: string; children: ReactNode; title?: string }) => <span className={"badge " + tone} title={title}>{children}</span>;
export const Note = ({ tone = "", children }: { tone?: "" | "warn" | "bad"; children: ReactNode }) => <div className={"note " + tone}>{tone ? <AlertTriangle size={14} /> : <Info size={14} />}<div className="grow">{children}</div></div>;
export const Empty = ({ title, children, actions }: { title: string; children?: ReactNode; actions?: ReactNode }) => <div className="empty"><h3>{title}</h3>{children && <p>{children}</p>}{actions && <div className="row">{actions}</div>}</div>;
export const Head = ({ title, about, children }: { title: string; about?: ReactNode; children?: ReactNode }) => <div className="head"><div><h1>{title}</h1>{about && <p>{about}</p>}</div>{children && <div className="row wrap">{children}</div>}</div>;

export function Modal({ title, onClose, children, footer, width = 560 }: { title: string; onClose: () => void; children: ReactNode; footer?: ReactNode; width?: number }) {
  const ref = useRef<HTMLDialogElement>(null), close = useRef(onClose); close.current = onClose;
  useEffect(() => { const d = ref.current!; if (!d.open) d.showModal(); const c = (e: Event) => { e.preventDefault(); close.current(); }; d.addEventListener("cancel", c); return () => { d.removeEventListener("cancel", c); d.close(); }; }, []);
  return <dialog ref={ref} aria-label={title} style={{ "--w": width + "px" } as CSSProperties} onMouseDown={e => { if (e.target === ref.current) (e.currentTarget as any)._out = true; }} onClick={e => { const d = e.currentTarget as any; if (e.target === ref.current && d._out) { const r = d.getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) onClose(); } d._out = false; }}>
    <div className="dh"><h2>{title}</h2><Btn ghost icon small title={T("Close")} onClick={onClose}><X size={15} /></Btn></div><div className="db">{children}</div>{footer && <div className="df">{footer}</div>}</dialog>;
}
export function Confirm({ title, children, action, danger, onClose, onYes }: { title: string; children: ReactNode; action: string; danger?: boolean; onClose: () => void; onYes: () => unknown }) {
  const [busy, setBusy] = useState(false);
  return <Modal title={title} onClose={onClose} width={440} footer={<><Btn onClick={onClose}>{T("Cancel")}</Btn><Btn pri={!danger} danger={danger} disabled={busy} onClick={async () => { setBusy(true); await onYes(); setBusy(false); onClose(); }}>{action}</Btn></>}>{children}</Modal>;
}
export function Toasts() {
  const list = use(s => s.toasts);
  return <div className="toasts" role="status">{list.map(t => <div key={t.id} className={"toast " + t.tone}>{t.tone === "ok" ? <CheckCircle2 size={16} /> : t.tone === "error" ? <XCircle size={16} /> : <Info size={16} />}<div className="grow">{t.text}{t.action && <div style={{ marginTop: 6 }}><Btn small onClick={() => { t.action!.run(); dismiss(t.id); }}>{t.action.label}</Btn></div>}</div><Btn ghost small icon title={T("Dismiss")} onClick={() => dismiss(t.id)}><X size={13} /></Btn></div>)}</div>;
}
export const Bar = ({ value, busy }: { value: number | null | undefined; busy?: boolean }) => <div className={"bar" + (busy && value == null ? " busy" : "")} role="progressbar" aria-valuenow={value == null ? undefined : Math.round(value * 100)}><i style={{ width: `${(value ?? 0) * 100}%` }} /></div>;

const HUES = [28, 200, 110, 325, 262, 60, 165, 0];
/** Neighbouring voices get clearly different colours: the hue follows the order in which voices were created. */
export const hue = (id: string) => { const all = get().voices, v = all.find(x => x.id === id), n = v ? all.filter(x => x.created < v.created).length : [...id].reduce((a, c) => (a * 31 + c.charCodeAt(0)) >>> 0, 7); return HUES[n % HUES.length]; };
export const color = (id: string, l = 68) => `hsl(${hue(id)} 42% ${l}%)`;
export function Avatar({ voice, size = 34, name, id }: { voice?: Voice | null; size?: number; name?: string; id?: string }) {
  const n = voice?.name ?? name ?? "", key = voice?.id ?? id ?? n, st = { width: size, height: size, fontSize: size * .38 };
  if (voice?.avatar) return <img className="avatar" alt="" style={st} src={`/api/voices/${voice.id}/avatar?v=${voice.avatar}`} />;
  return <span className="avatar" aria-hidden style={{ ...st, background: `hsl(${hue(key)} 22% 26%)`, color: color(key, 78) }}>{(n.match(/\p{L}|\p{N}/u)?.[0] ?? "?").toUpperCase()}</span>;
}
/** Two columns with a draggable, remembered divider. */
export function Split({ id, children, side = 340 }: { id: string; children: [ReactNode, ReactNode]; side?: number }) {
  const [w, setW] = usePersisted("split." + id, side), box = useRef<HTMLDivElement>(null);
  const clamp = (v: number) => Math.round(Math.max(270, Math.min((box.current?.clientWidth ?? 1000) * .55, v)));
  return <div className="split" ref={box} style={{ "--side": w + "px" } as CSSProperties}><div className="col" style={{ gap: 14 }}>{children[0]}</div>
    <button type="button" className="grip" aria-label={T("Resize the panels")} title={T("Drag to resize. Double-click to reset.")} onDoubleClick={() => setW(side)} onKeyDown={e => { if (e.key === "ArrowLeft") setW(clamp(w + 16)); if (e.key === "ArrowRight") setW(clamp(w - 16)); }}
      onPointerDown={e => { const x = e.clientX, s = w; e.currentTarget.setPointerCapture(e.pointerId); const el = e.currentTarget, m = (q: PointerEvent) => setW(clamp(s + x - q.clientX)); el.addEventListener("pointermove", m); el.addEventListener("pointerup", () => el.removeEventListener("pointermove", m), { once: true }); }} />
    <div className="col" style={{ gap: 14 }}>{children[1]}</div></div>;
}
export function PathField({ label, value, onChange, pick = "folder", ext = [], help }: { label: string; value: string; onChange: (v: string) => void; pick?: "folder" | "file"; ext?: string[]; help?: ReactNode }) {
  return <Field label={label} help={help}>{id => <span className="row"><input id={id} type="text" className="mono" value={value} spellCheck={false} onChange={e => onChange(e.target.value)} />{window.studio && <Btn onClick={async () => { const p = pick === "folder" ? await window.studio!.pickFolder(label, value) : await window.studio!.pickFile(label, ext); if (p) onChange(p); }}>{T("Browse")}</Btn>}</span>}</Field>;
}
export const Reveal = ({ path, label }: { path: string; label?: string }) => window.studio ? <Btn ghost small icon={!label} title={T("Show in Explorer")} onClick={() => window.studio!.reveal(path)}><FolderOpen size={14} />{label}</Btn> : null;
export const Link = ({ href, children }: { href: string; children: ReactNode }) => <a href={href} target="_blank" rel="noreferrer" onClick={e => { if (window.studio) { e.preventDefault(); window.studio.openExternal(href); } }}>{children}</a>;

export function ParamControls({ params, values, onChange }: { params: Param[]; values: Record<string, any>; onChange: (v: Record<string, any>) => void }) {
  const put = (p: Param, v: any) => { const n = { ...values }; if (v === p.default) delete n[p.name]; else n[p.name] = v; onChange(n); };
  return <>{params.map(p => { const v = values[p.name] ?? p.default;
    if (p.type === "bool") return <Check key={p.name} label={p.label} help={p.help} checked={v} onChange={x => put(p, x)} />;
    if (p.type === "enum") return <Select key={p.name} label={p.label} help={p.help} value={v} onChange={x => put(p, x)} options={p.values!.map(x => [x, x + (x === p.default ? " " + T("(default)") : "")])} />;
    return <Slider key={p.name} label={p.label} help={p.help} value={v} min={p.min} max={p.max} step={p.step} reset={p.default} onChange={x => put(p, x)} />; })}</>;
}
const STAGE: Record<string, string> = { pending: "Waiting in the queue", loading: "Loading model", generating: "Generating", processing: "Processing", saving: "Saving", completed: "Completed", failed: "Failed", cancelled: "Cancelled" };
export function JobStatus({ id }: { id: string | null }) {
  const j = useJob(id), engine = use(s => s.engine), [t, setT] = useState(0), live = !!j && LIVE.includes(j.status);
  useEffect(() => { if (!live) return; const i = setInterval(() => setT(x => x + 1), 500); return () => clearInterval(i); }, [live]); void t;
  if (!j || j.status === "completed") return null;
  if (j.status === "failed") return <JobError job={j} />;
  if (j.status === "cancelled") return <Note>{T("Cancelled. Anything that had already finished was kept.")}</Note>;
  const loading = j.status === "loading" || (j.status === "generating" && engine.status === "loading"), p = loading ? engine.progress : j.progress;
  return <div className="panel" style={{ gap: 8 }}><div className="row between"><span className="clip"><b style={{ fontWeight: 600 }}>{T(loading ? STAGE.loading : STAGE[j.status])}</b>{j.stage && <span className="mu"> · {j.stage}</span>}</span><span className="row"><span className="num mu sm">{j.started ? `${Math.max(0, Math.round(Date.now() / 1000 - j.started))} s` : ""}</span><Btn small onClick={() => attempt(() => api(`/jobs/${j.id}/cancel`, {}))}>{T("Cancel")}</Btn></span></div><Bar value={loading && p === 1 ? null : p} busy /></div>;
}
export function JobError({ job }: { job: { id: string; error: string | null; error_kind: string | null } }) {
  const retry = (b: object) => attempt(() => api(`/jobs/${job.id}/retry`, b)), k = job.error_kind;
  return <Note tone="bad"><div className="pre sel">{job.error}</div><div className="row wrap" style={{ marginTop: 7 }}><Btn small onClick={() => retry({})}>{T("Try again")}</Btn>
    {(k === "oom" || k === "crash") && <Btn small onClick={() => retry({ reduced: true })} title={T("Uses less GPU memory and runs slower")}>{T("Retry with less GPU memory")}</Btn>}
    {k === "vram" && <Btn small onClick={() => retry({ force: true })} title={T("The load may fail or run very slowly")}>{T("Load anyway")}</Btn>}</div></Note>;
}
