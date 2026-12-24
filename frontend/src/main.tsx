import { T } from "./i18n";
import { Component, StrictMode, useEffect, useState, type ComponentType, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { Activity, AudioLines, BookOpen, Boxes, ChevronRight, Clock, FolderKanban, House, LibraryBig, ListOrdered, MessagesSquare, Mic2, PanelLeft, Scissors, ScrollText, Settings, Wand2, type LucideIcon } from "lucide-react";
import { api, attempt, bytes, changeLang, connect, flush, get, go, LIVE, load, persist, set, use, usePersisted } from "./store";
import type { Dict } from "./types";
import { Transport } from "./components";
import { player } from "./player";
import { Btn, Modal, Note, PathField, Toasts } from "./ui";
import { Builder, Clone, Dashboard, Design, Tts } from "./pages/create";
import { Dialogue, Library } from "./pages/edit";
import { Editor } from "./pages/timeline";
import { Batch, History, Projects, STATUS } from "./pages/manage";
import { Script } from "./pages/script";
import { Book } from "./pages/book";
import { moving, Moving } from "./pages/move";
import { Abilities, QuickInstall, Diagnostics, Downloads, KeyTable, ModelsPage, ScanButtons, SettingsPage, Slots } from "./pages/system";
import { AutoCheck, UpdateDialog, UpdateStatus, useUpdates } from "./update";
import "./style.css";

type Page = [string, string, LucideIcon, ComponentType];
const MENU: { title: string; fold?: boolean; pages: Page[] }[] = [
  { title: "", pages: [["dashboard", "Start", House, Dashboard]] },
  { title: "Voices", pages: [["library", "My voices", LibraryBig, Library], ["design", "Create a voice", Wand2, Design], ["clone", "Clone a recording", Mic2, Clone]] },
  { title: "Record", pages: [["tts", "Text to speech", AudioLines, Tts], ["dialogue", "Dialogue", MessagesSquare, Dialogue], ["script", "Full script", ScrollText, Script], ["book", "Audiobook", BookOpen, Book]] },
  { title: "My work", pages: [["history", "Recordings", Clock, History], ["editor", "Audio editor", Scissors, Editor], ["projects", "Projects", FolderKanban, Projects]] },
  { title: "More tools", fold: true, pages: [["batch", "Queue", ListOrdered, Batch], ["models", "Models", Boxes, ModelsPage], ["diagnostics", "Troubleshooting", Activity, Diagnostics]] },
  { title: "", pages: [["settings", "Settings", Settings, SettingsPage]] }];
const LIST = MENU.flatMap(g => g.pages);

const Mark = () => <svg width="20" height="20" viewBox="0 0 24 24" aria-hidden style={{ flex: "none" }}><rect width="24" height="24" rx="6" fill="#e3a857" /><path d="M5 10v4M8.5 7v10M12 4.5v15M15.500 8v8M19 10.500v3" stroke="#1c1408" strokeWidth="2" strokeLinecap="round" /></svg>;
/** The top of the window: menu button, name, and an empty part to move the window by. Windows draws its own buttons on the right. */
const TitleBar = ({ children, right }: { children?: ReactNode; right?: ReactNode }) => <header className="titlebar">{children}<Mark /><b>{T("Local AI Voice Studio")}</b><span className="grow" />{right}</header>;
function Nav({ slim }: { slim: boolean }) {
  const page = use(s => s.page), jobs = use(s => s.jobs), dl = use(s => s.downloads), [more, setMore] = usePersisted("nav.more", false), n = jobs.filter(j => LIVE.includes(j.status)).length, d = dl.filter(x => ["queued", "downloading", "verifying", "installing"].includes(x.status)).length;
  const item = ([id, label, Icon]: Page) => { const c = id === "batch" ? n : id === "models" ? d : 0; return <button type="button" key={id} className={page === id || (id === "design" && page === "builder") ? "on" : ""} aria-current={page === id ? "page" : undefined} title={slim ? T(label) : undefined} aria-label={T(label)} onClick={() => go(id)}><Icon size={16} /><span>{T(label)}</span>{c > 0 && <span className="count">{c}</span>}</button>; };
  return <nav className={"nav" + (slim ? " slim" : "")} aria-label={T("Pages")}>{MENU.map((g, i) => { if (!g.fold) return <div key={i} className="group">{g.title && <h2>{T(g.title)}</h2>}{g.pages.map(item)}</div>;
    // A folded group still shows the page you are on, the queue while something is waiting, and the models while one is being downloaded.
    const shown = more ? g.pages : g.pages.filter(p => p[0] === page || (p[0] === "batch" && n > 0) || (p[0] === "models" && d > 0)); return <div key={i} className="group"><button type="button" aria-expanded={more} aria-label={T(g.title)} title={slim ? T(g.title) : undefined} onClick={() => setMore(!more)}><ChevronRight size={16} style={{ transform: more ? "rotate(90deg)" : undefined }} /><span>{T(g.title)}</span></button>{shown.map(item)}</div>; })}</nav>;
}
function Status() {
  const online = use(s => s.online), e = use(s => s.engine), st = use(s => s.stats), jobs = use(s => s.jobs), dl = use(s => s.downloads), boot = use(s => s.boot)!, run = jobs.find(j => LIVE.includes(j.status) && j.status !== "pending"), wait = jobs.filter(j => j.status === "pending").length, live = dl.filter(d => ["queued", "downloading", "verifying", "installing"].includes(d.status)), pct = (v: number | null) => v == null ? "" : ` ${Math.round(v * 100)}%`, g = st?.gpu;
  return <footer className="status"><span className="row gap4"><span className="dot" style={{ background: online ? "var(--ok)" : "var(--bad)" }} />{online ? T("Backend connected") : T("Reconnecting to the backend")}</span>
    <button type="button" onClick={() => go("models")}>{T("Model")} <b>{e.kind ? boot.catalog.kinds[e.kind as "drama3"]?.label : T("none loaded")}</b>{e.status === "loading" && T(" loading{0}", pct(e.progress))}{e.status === "ready" && e.kind && (e.backend === "cpu" ? T(" on CPU") : T(" on GPU"))}</button>
    {run && <button type="button" onClick={() => go("batch")} className="clip"><b>{T(e.status === "loading" ? STATUS.loading : STATUS[run.status])}</b>{run.status === "loading" || e.status === "loading" ? "" : pct(run.progress)}{wait > 0 && T(", {0} waiting", wait)}</button>}{!run && wait > 0 && <button type="button" onClick={() => go("batch")}><b>{T("{0} waiting", wait)}</b></button>}
    {live.length > 0 && <button type="button" onClick={() => go("models")}>{T("Downloading")} <b>{live[0].label}</b>{live[0].total ? pct(live[0].done / live[0].total) : ""}{live.length > 1 && T(", {0} more", live.length - 1)}</button>}<span className="grow" />
    {st && <>{g ? <><span title={g.name}>{T("GPU")} <b>{g.util ?? "–"}%</b></span><span>{T("VRAM")} <b>{T("{0} / {1} GB", (g.used_mb / 1024).toFixed(1), (g.total_mb / 1024).toFixed(0))}</b></span></> : <span>{T("No NVIDIA GPU")}</span>}<span>{T("RAM")} <b>{T("{0} / {1} GB", (st.ram.used / 2 ** 30).toFixed(1), (st.ram.total / 2 ** 30).toFixed(0))}</b></span></>}</footer>;
}
/** A fault on one page must never leave an empty window. The menu keeps working, and everything is saved on the backend. */
class Safe extends Component<{ children: ReactNode }, { error: string | null }> {
  state = { error: null as string | null };
  static getDerivedStateFromError(e: unknown) { return { error: e instanceof Error ? e.message : String(e) }; }
  render() { return this.state.error === null ? this.props.children : <div className="page"><Note tone="bad">{T("This page ran into a problem. Your recordings and voices are safe.")}</Note><p className="dim sm mono sel">{this.state.error}</p><div><Btn pri onClick={() => this.setState({ error: null })}>{T("Open the page again")}</Btn></div></div>; }
}
function Shell() {
  const page = use(s => s.page), online = use(s => s.online), modal = use(s => s.modal), [slim, setSlim] = usePersisted("nav.slim", false), Page = page === "builder" ? Builder : LIST.find(p => p[0] === page)?.[3] ?? Dashboard;
  useEffect(() => { const f = (e: KeyboardEvent) => { const t = e.target as HTMLElement, typing = /INPUT|TEXTAREA|SELECT/.test(t.tagName) && (t as HTMLInputElement).type !== "range" && (t as HTMLInputElement).type !== "checkbox"; if (document.querySelector("dialog[open]")) return;
    if (e.ctrlKey && !e.altKey && !e.shiftKey && /^[1-9]$/.test(e.key)) { e.preventDefault(); go(LIST[+e.key - 1][0]); } else if (typing) return; else if (e.key === " " && !/BUTTON|SUMMARY|A/.test(t.tagName) && player.get().track) { e.preventDefault(); player.playPause(); } else if (e.key === "?") set({ modal: "keys" }); };
    addEventListener("keydown", f); return () => removeEventListener("keydown", f); }, []);
  return <div className="app"><TitleBar right={<UpdateStatus />}><button type="button" title={slim ? T("Widen the menu") : T("Narrow the menu")} aria-label={T("Menu width")} aria-expanded={!slim} onClick={() => setSlim(!slim)}><PanelLeft size={16} /></button></TitleBar><Nav slim={slim} /><main className="main" key={page}>{!online && <div style={{ padding: "10px 22px 0" }}><Note tone="warn">{T("The studio backend is not connected. Trying again. Your work is saved.")}</Note></div>}<Safe><Page /></Safe></main><Transport /><Status />{modal === "keys" && <Modal title={T("Keyboard shortcuts")} onClose={() => set({ modal: null })}><KeyTable /></Modal>}{modal === "update" && <UpdateDialog />}</div>;
}
const SetupSteps = ({ at }: { at: number }) => <ol className="row wrap" style={{ margin: 0, padding: 0, listStyle: "none", gap: 20 }}>{[T("Choose a folder"), T("Add the speech models")].map((s, i) => <li key={s} className={"row" + (i === at ? "" : " dim")} aria-current={i === at ? "step" : undefined}><span className={"stepn" + (i < at ? " done" : "")} style={{ margin: 0 }}>{i + 1}</span>{s}</li>)}</ol>;
/** Switches between the two languages on the setup screens. */
const LangPick = () => { const lang = use(s => s.lang); return <div className="row gap4" role="group" aria-label="Language / Język">{([["en", "English"], ["pl", "Polski"]] as const).map(([k, l]) => <button key={k} type="button" className={"chip" + (lang === k ? " on" : "")} aria-pressed={lang === k} onClick={() => lang !== k && attempt(() => changeLang(k))}>{l}</button>)}</div>; };
/** First start: where to keep data, then which components to use. Every download needs its own click. */
function Setup() {
  const boot = use(s => s.boot)!, models = use(s => s.models), [root, setRoot] = useState(boot.root ?? boot.default_root), [hw, setHw] = useState<Dict | null>(null), [busy, setBusy] = useState(false);
  useEffect(() => { api("/hardware").then(setHw).catch(() => { }); }, []);
  const g = hw?.gpus[0], drive = hw?.drives.find((d: Dict) => root.toLowerCase().startsWith(d.mount.toLowerCase())), can = models?.active, ready = can?.engine && can.ffmpeg && (can.qwen_design || can.qwen_base || can.drama3 || can.qwen_custom), basic = ready && can.qwen_design && (can.qwen_base || can.drama3), all = ready && can.qwen_design && can.qwen_base && can.drama3;
  if (boot.configured) return <div className="boot"><div className="col" style={{ gap: 16 }}><div className="row"><h1>{basic ? T("Everything is ready") : T("Add the speech models")}</h1><span className="grow" /><LangPick /></div><SetupSteps at={1} />
    <Abilities /><Downloads />
    <QuickInstall />
    {!all && <>{!basic && <section className="panel"><div><h2>{T("Already have the models on this computer?")}</h2><p className="mu">{T("For example from another speech app. They are used where they are, so nothing is copied, changed or downloaded.")}</p></div><div className="row wrap"><ScanButtons /></div><p className="help">{T("The automatic search checks this app's folders and the Hugging Face cache. It never searches whole drives. If your models are somewhere else, choose their folder.")}</p></section>}
      <details className="panel"><summary>{T("Choose the parts yourself")}</summary><p className="mu">{T("Press “Set up” next to a missing part. You see the size and the source before anything is downloaded.")}</p><Slots onlyMissing /></details></>}
    <Moving first />{window.studio?.update && <AutoCheck />}<div className="row end">{!ready && <span className="dim sm">{T("You can finish this later on the Models page.")}</span>}<Btn pri={!!ready} big onClick={() => { persist("setup_done", true); flush(); set({ page: "dashboard", boot: { ...get().boot! } }); }}>{ready ? T("Open the studio") : T("Skip for now")}</Btn></div></div></div>;
  if (boot.problem) return <div className="boot"><div className="col" style={{ gap: 14 }}><div className="row"><h1>{T("Your library could not be opened")}</h1></div><Note tone="bad">{boot.problem}</Note><p className="mu">{T("Nothing was changed. Data folder:")} <span className="mono sel">{boot.root}</span></p><div><Btn pri onClick={() => attempt(load.boot)}>{T("Try again")}</Btn></div></div></div>;
  return <div className="boot"><div className="col" style={{ gap: 18 }}><div className="row"><h1>{boot.root_missing ? T("Your data folder is not available") : T("Welcome to Local AI Voice Studio")}</h1><span className="grow" /><LangPick /></div>{!boot.root_missing && <SetupSteps at={0} />}
    <p className="mu">{boot.root_missing ? T("The drive with your voices and recordings could not be found. Connect it and try again, or choose another folder.") : T("Speech is made on this computer, and your voices stay here. Setup has two short steps.")}</p>{boot.root_missing && <div className="mono sel">{boot.root}</div>}
    <div className="panel"><PathField label={T("Folder for your voices and recordings")} value={root} onChange={setRoot} help={<>{T("{0}Not sure? Keep the suggested folder. Speech models take 2 to 25 GB each, so pick a drive with plenty of space if you still have to download them.", drive ? T("{0} free on this drive. ", bytes(drive.free)) : "")}</>} />{!boot.root_missing && boot.found_library && root === boot.default_root && <Note>{T("Your voices and recordings from before are in this folder. They will be here again.")}</Note>}</div>
    {hw && <div className="panel" style={{ gap: 6 }}><h2>{T("This computer")}</h2><p>{T("{0}. {1}, {2} GB of memory.", hw.windows, hw.cpu, Math.round(hw.ram_total / 2 ** 30))}</p><p>{g ? T("{0} with {1} GB, driver {2}.", g.name, (g.total_mb / 1024).toFixed(0), g.driver) : T("No NVIDIA graphics card found.")}</p>{!g && <Note tone="warn">{T("Without an NVIDIA GPU, only Qwen3-TTS is practical, and it runs slowly.")}</Note>}{g && g.total_mb < 15000 && <Note tone="warn">{T("Drama 3 needs a card with 16 GB. Qwen3-TTS works well with about 4 GB.")}</Note>}</div>}
    <div className="row end">{boot.root_missing && <Btn big onClick={() => attempt(load.boot)}>{T("Try again")}</Btn>}<Btn pri big disabled={busy || !root.trim()} onClick={async () => { setBusy(true); if (await attempt(() => api("/setup", { root: root.trim() }))) await attempt(load.boot); setBusy(false); }}>{busy ? T("Preparing…") : boot.root_missing ? T("Use this folder") : T("Continue")}</Btn></div></div></div>;
}
function App() {
  const boot = use(s => s.boot), lang = use(s => s.lang), [err, setErr] = useState(""), start = () => { setErr(""); load.boot().then(() => { if (!started) { started = true; connect(); } }, e => setErr(e.message)); };
  useEffect(start, []); useUpdates();
  const inside = !err && boot?.configured && boot.settings["ui.setup_done"];
  return <>{!inside && <TitleBar />}{err ? <div className="boot"><div className="col"><h1>{T("The studio could not start")}</h1><p className="mu">{err}</p><div><Btn pri onClick={start}>{T("Try again")}</Btn></div></div></div> : !boot ? null : inside ? <Shell key={lang} /> : <Setup />}<Toasts /></>;
}
let started = false;
window.addEventListener("pagehide", () => { flush(); });
// Used by the desktop window when it closes.
(window as Dict).__flush = flush;
(window as Dict).__busy = () => { const s = get(), job = s.jobs.find(j => LIVE.includes(j.status) && j.status !== "pending"), dl = s.downloads.some(d => ["queued", "downloading", "verifying", "installing"].includes(d.status)); return [job && (job.payload.book ? T("The recording of the book stops here. Everything recorded so far is kept, and you can continue from this place.") : T("The running job goes back to the queue and starts again next time.")), moving.on && T("Moving to another computer stops here and has to be started again."), dl && T("The download stops here. Start it again later and it continues from the same place.")].filter(Boolean).join("\n") || null; };
for (const n of ["dragover", "drop"]) window.addEventListener(n, e => e.preventDefault());
createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
