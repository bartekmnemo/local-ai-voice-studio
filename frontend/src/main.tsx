import { StrictMode, useEffect, useState, type ComponentType } from "react";
import { createRoot } from "react-dom/client";
import { Activity, AudioLines, Boxes, Clock, Drama, FolderKanban, Gauge, LibraryBig, ListOrdered, MessagesSquare, Mic2, PanelLeft, Scissors, Settings, Wand2, type LucideIcon } from "lucide-react";
import { api, attempt, bytes, connect, flush, get, go, LIVE, load, persist, set, use, usePersisted } from "./store";
import type { Dict } from "./types";
import { Transport } from "./components";
import { player } from "./player";
import { Btn, Modal, Note, PathField, Toasts } from "./ui";
import { Builder, Clone, Dashboard, Design, Emotion, Tts } from "./pages/create";
import { Dialogue, Editor, Library } from "./pages/edit";
import { Batch, History, Projects, STATUS } from "./pages/manage";
import { Diagnostics, Downloads, KeyTable, ModelsPage, ScanButtons, SettingsPage, Slots } from "./pages/system";
import { AutoCheck, UpdateDialog, UpdateStatus, useUpdates } from "./update";
import "./style.css";

const PAGES: ([string, string, LucideIcon, ComponentType] | null)[] = [
  ["dashboard", "Quick Generate", Gauge, Dashboard], ["design", "Voice Design", Wand2, Design], ["clone", "Voice Clone", Mic2, Clone], ["tts", "Text to Speech", AudioLines, Tts], ["emotion", "Emotion Studio", Drama, Emotion], ["dialogue", "Dialogue Studio", MessagesSquare, Dialogue], ["editor", "Audio Editor", Scissors, Editor], null,
  ["library", "Voice Library", LibraryBig, Library], ["batch", "Batch Generation", ListOrdered, Batch], ["history", "Generation History", Clock, History], ["projects", "Projects", FolderKanban, Projects], null,
  ["models", "Model Manager", Boxes, ModelsPage], ["settings", "Settings", Settings, SettingsPage], ["diagnostics", "Diagnostics", Activity, Diagnostics]];
const LIST = PAGES.filter(p => p !== null);

const Mark = () => <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden style={{ flex: "none" }}><rect width="24" height="24" rx="6" fill="#e3a857" /><path d="M5 10v4M8.5 7v10M12 4.5v15M15.500 8v8M19 10.500v3" stroke="#1c1408" strokeWidth="2" strokeLinecap="round" /></svg>;
function Nav() {
  const page = use(s => s.page), jobs = use(s => s.jobs), dl = use(s => s.downloads), [slim, setSlim] = usePersisted("nav.slim", false), n = jobs.filter(j => LIVE.includes(j.status)).length, d = dl.filter(x => ["queued", "downloading", "verifying", "installing"].includes(x.status)).length;
  return <nav className={"nav" + (slim ? " slim" : "")} aria-label="Pages"><div className="brand"><Mark /><b>Local AI<br />Voice Studio</b></div>{PAGES.map((p, i) => { if (!p) return <hr key={i} />; const [id, label, Icon] = p, c = id === "batch" ? n : id === "models" ? d : 0; return <button type="button" key={id} className={page === id || (id === "design" && page === "builder") ? "on" : ""} aria-current={page === id ? "page" : undefined} title={slim ? label : undefined} aria-label={label} onClick={() => go(id)}><Icon size={16} /><span>{label}</span>{c > 0 && <span className="count">{c}</span>}</button>; })}<div className="grow" /><button type="button" title={slim ? "Widen the sidebar" : "Narrow the sidebar"} aria-label="Sidebar width" onClick={() => setSlim(!slim)}><PanelLeft size={16} /><span>Narrow sidebar</span></button></nav>;
}
function Status() {
  const online = use(s => s.online), e = use(s => s.engine), st = use(s => s.stats), jobs = use(s => s.jobs), dl = use(s => s.downloads), boot = use(s => s.boot)!, run = jobs.find(j => LIVE.includes(j.status) && j.status !== "pending"), wait = jobs.filter(j => j.status === "pending").length, live = dl.filter(d => ["queued", "downloading", "verifying", "installing"].includes(d.status)), pct = (v: number | null) => v == null ? "" : ` ${Math.round(v * 100)}%`, g = st?.gpu;
  return <footer className="status"><span className="row gap4"><span className="dot" style={{ background: online ? "var(--ok)" : "var(--bad)" }} />{online ? "Backend connected" : "Reconnecting to the backend"}</span>
    <button type="button" onClick={() => go("models")}>Model <b>{e.kind ? boot.catalog.kinds[e.kind as "drama3"]?.label : "none loaded"}</b>{e.status === "loading" && ` loading${pct(e.progress)}`}{e.status === "ready" && e.kind && (e.backend === "cpu" ? " on CPU" : " on GPU")}</button>
    {run && <button type="button" onClick={() => go("batch")} className="clip"><b>{e.status === "loading" ? STATUS.loading : STATUS[run.status]}</b>{run.status === "loading" || e.status === "loading" ? "" : pct(run.progress)}{wait > 0 && `, ${wait} waiting`}</button>}{!run && wait > 0 && <button type="button" onClick={() => go("batch")}><b>{wait} waiting</b></button>}
    {live.length > 0 && <button type="button" onClick={() => go("models")}>Downloading <b>{live[0].label}</b>{live[0].total ? pct(live[0].done / live[0].total) : ""}{live.length > 1 && `, ${live.length - 1} more`}</button>}<span className="grow" /><UpdateStatus />
    {st && <>{g ? <><span title={g.name}>GPU <b>{g.util ?? "–"}%</b></span><span>VRAM <b>{(g.used_mb / 1024).toFixed(1)} / {(g.total_mb / 1024).toFixed(0)} GB</b></span></> : <span>No NVIDIA GPU</span>}<span>RAM <b>{(st.ram.used / 2 ** 30).toFixed(1)} / {(st.ram.total / 2 ** 30).toFixed(0)} GB</b></span></>}</footer>;
}
function Shell() {
  const page = use(s => s.page), online = use(s => s.online), modal = use(s => s.modal), Page = page === "builder" ? Builder : LIST.find(p => p[0] === page)?.[3] ?? Dashboard;
  useEffect(() => { const f = (e: KeyboardEvent) => { const t = e.target as HTMLElement, typing = /INPUT|TEXTAREA|SELECT/.test(t.tagName) && (t as HTMLInputElement).type !== "range" && (t as HTMLInputElement).type !== "checkbox"; if (document.querySelector("dialog[open]")) return;
    if (e.ctrlKey && !e.altKey && !e.shiftKey && /^[1-9]$/.test(e.key)) { e.preventDefault(); go(LIST[+e.key - 1][0]); } else if (typing) return; else if (e.key === " " && !/BUTTON|SUMMARY|A/.test(t.tagName) && player.get().track) { e.preventDefault(); player.playPause(); } else if (e.key === "?") set({ modal: "keys" }); };
    addEventListener("keydown", f); return () => removeEventListener("keydown", f); }, []);
  return <div className="app"><Nav /><main className="main" key={page}>{!online && <div style={{ padding: "10px 22px 0" }}><Note tone="warn">The studio backend is not connected. Trying again. Your work is saved.</Note></div>}<Page /></main><Transport /><Status />{modal === "keys" && <Modal title="Keyboard shortcuts" onClose={() => set({ modal: null })}><KeyTable /></Modal>}{modal === "update" && <UpdateDialog />}</div>;
}
/** First start: where to keep data, then which components to use. Every download needs its own click. */
function Setup() {
  const boot = use(s => s.boot)!, models = use(s => s.models), [root, setRoot] = useState(boot.root ?? boot.default_root), [hw, setHw] = useState<Dict | null>(null), [busy, setBusy] = useState(false), [looked, setLooked] = useState(false);
  useEffect(() => { api("/hardware").then(setHw).catch(() => { }); }, []);
  const g = hw?.gpus[0], drive = hw?.drives.find((d: Dict) => root.toLowerCase().startsWith(d.mount.toLowerCase())), ready = models?.active.engine && models.active.ffmpeg;
  if (boot.configured) return <div className="boot"><div className="col" style={{ gap: 16 }}><div className="row"><Mark /><h1>Set up engines and models</h1></div><p className="mu">Look for models you already have first. Then add only what is missing. You can skip any of this and return later in the Model Manager.</p><div className="row wrap" onClick={() => setLooked(true)}><ScanButtons /></div>{!looked && !models?.installs.length && <Note>The search checks this app's folders, your Hugging Face cache and folders you choose. It never searches whole drives.</Note>}<Downloads /><Slots />{window.studio?.update && <AutoCheck />}<div className="row end"><Btn pri={!!ready} big onClick={() => { persist("setup_done", true); flush(); set({ page: "dashboard", boot: { ...get().boot! } }); }}>{ready ? "Open the studio" : "Skip for now"}</Btn></div></div></div>;
  if (boot.problem) return <div className="boot"><div className="col" style={{ gap: 14 }}><div className="row"><Mark /><h1>Your library could not be opened</h1></div><Note tone="bad">{boot.problem}</Note><p className="mu">Nothing was changed. Data folder: <span className="mono sel">{boot.root}</span></p><div><Btn pri onClick={() => attempt(load.boot)}>Try again</Btn></div></div></div>;
  return <div className="boot"><div className="col" style={{ gap: 18 }}><div className="row"><Mark /><h1>{boot.root_missing ? "Your data folder is not available" : "Welcome to Local AI Voice Studio"}</h1></div>
    <p className="mu">{boot.root_missing ? "The drive with your voices and recordings could not be found. Connect it and try again, or choose another folder." : "Speech is generated on this computer. First, choose where voices, recordings, models and settings should be kept."}</p>{boot.root_missing && <div className="mono sel">{boot.root}</div>}
    <div className="panel"><PathField label="Data folder" value={root} onChange={setRoot} help={<>{drive ? `${bytes(drive.free)} free on this drive. ` : ""}Speech models need between 2 and 25 GB each. You can move single folders to other drives later.</>} /></div>
    {hw && <div className="panel" style={{ gap: 6 }}><h2>This computer</h2><p>{hw.windows}. {hw.cpu}, {Math.round(hw.ram_total / 2 ** 30)} GB of memory.</p><p>{g ? `${g.name} with ${(g.total_mb / 1024).toFixed(0)} GB, driver ${g.driver}.` : "No NVIDIA graphics card found."}</p>{!g && <Note tone="warn">Without an NVIDIA GPU, only Qwen3-TTS is practical, and it runs slowly.</Note>}{g && g.total_mb < 15000 && <Note tone="warn">Drama 3 needs a card with 16 GB. Qwen3-TTS works well with about 4 GB.</Note>}</div>}
    <div className="row end">{boot.root_missing && <Btn big onClick={() => attempt(load.boot)}>Try again</Btn>}<Btn pri big disabled={busy || !root.trim()} onClick={async () => { setBusy(true); if (await attempt(() => api("/setup", { root: root.trim() }))) await attempt(load.boot); setBusy(false); }}>{busy ? "Preparing…" : "Use this folder"}</Btn></div></div></div>;
}
function App() {
  const boot = use(s => s.boot), [err, setErr] = useState(""), start = () => { setErr(""); load.boot().then(() => { if (!started) { started = true; connect(); } }, e => setErr(e.message)); };
  useEffect(start, []); useUpdates();
  return <>{err ? <div className="boot"><div className="col"><h1>The studio could not start</h1><p className="mu">{err}</p><div><Btn pri onClick={start}>Try again</Btn></div></div></div> : !boot ? null : boot.configured && boot.settings["ui.setup_done"] ? <Shell /> : <Setup />}<Toasts /></>;
}
let started = false;
window.addEventListener("pagehide", () => { flush(); });
// Used by the desktop window when it closes.
(window as Dict).__flush = flush;
(window as Dict).__busy = () => { const s = get(), job = s.jobs.some(j => LIVE.includes(j.status) && j.status !== "pending"), dl = s.downloads.some(d => ["queued", "downloading", "verifying", "installing"].includes(d.status)); return [job && "The running job goes back to the queue and starts again next time.", dl && "The download stops here. Start it again later and it continues from the same place."].filter(Boolean).join("\n") || null; };
for (const n of ["dragover", "drop"]) window.addEventListener(n, e => e.preventDefault());
createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
