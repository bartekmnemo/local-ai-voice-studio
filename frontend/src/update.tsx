import { getLang, T, Tb } from "./i18n";
import { useEffect, useState } from "react";
import { Download, RefreshCw } from "lucide-react";
import { api, attempt, bytes, get, LIVE, set, use, usePersisted, type Update } from "./store";
import { Bar, Btn, Check, Modal, Note } from "./ui";

const bridge = () => window.studio?.update;
const act = (f: "download" | "cancel" | "install") => attempt(async () => { await bridge()![f](); });
export const openUpdate = () => set({ modal: "update" });

/** Follows the desktop updater. Checks GitHub shortly after the start and then twice a day, unless the user turned it off. */
export function useUpdates() {
  const [auto] = usePersisted("updates_auto", true), configured = use(s => !!s.boot?.settings["ui.setup_done"]);
  useEffect(() => { const b = bridge(); if (!b) return; b.onChange(update => set({ update })); b.state().then(update => set({ update })); }, []);
  useEffect(() => {
    const b = bridge(); if (!b || !configured) return;
    const go = () => { if (get().boot?.settings["ui.updates_auto"] !== false) b.check(true).catch(() => { }); };
    const first = setTimeout(go, 6000), every = setInterval(go, 12 * 36e5);
    return () => { clearTimeout(first); clearInterval(every); };
  }, [configured, auto]);
}

export function UpdateStatus() {
  const u = use(s => s.update);
  if (!u || !["available", "downloading", "ready"].includes(u.status)) return null;
  return <button type="button" onClick={openUpdate} style={{ color: "var(--ac)" }}>{u.status === "available" ? <>{T("Update")} <b>{u.version}</b> {T("available")}</> : u.status === "ready" ? <>{T("Update")} <b>{u.version}</b> {T("ready to install")}</> : <>{T("Downloading update")} <b>{Math.round((u.progress ?? 0) * 100)}%</b></>}</button>;
}

export function UpdateDialog() {
  const u = use(s => s.update)!, busy = use(s => s.jobs.some(j => LIVE.includes(j.status) && j.status !== "pending") || s.downloads.some(d => ["downloading", "verifying", "installing"].includes(d.status))), [step, setStep] = useState(""), close = () => { if (!step) set({ modal: null }); };
  const install = async () => {
    setStep(T("Backing up your library…"));
    const ok = await attempt(async () => { await api("/backups", { voices: true, tag: "before update" }); return true; });
    if (!ok) return setStep("");
    setStep(T("Closing the studio…")); await act("install"); setStep("");
  };
  return <Modal title={u.version ? T("Version {0}", u.version) : T("App updates")} onClose={close} footer={step ? <span className="mu">{step}</span> : <>
    <Btn onClick={close}>{u.status === "downloading" ? T("Continue in the background") : T("Later")}</Btn>
    {u.status === "available" && <Btn pri onClick={() => act("download")}><Download size={14} />{T("Download update{0}", u.size ? ` ${bytes(u.size)}` : "")}</Btn>}
    {u.status === "downloading" && <Btn onClick={() => act("cancel")}>{T("Cancel download")}</Btn>}
    {u.status === "ready" && <Btn pri onClick={install}>{T("Restart and update")}</Btn>}</>}>
    <p className="mu">{T("You have version {0}.{1}", u.current, u.date ? T(" Version {0} was published on {1}.", u.version, new Date(u.date).toLocaleDateString(getLang(), { day: "numeric", month: "long", year: "numeric" })) : "")}</p>
    {u.error && <Note tone="bad">{Tb(u.error)}</Note>}
    {u.status === "downloading" && <><Bar value={u.progress} /><p className="mu sm num">{Math.round((u.progress ?? 0) * 100)}%{u.speed ? ` · ${bytes(u.speed)}/s` : ""}</p></>}
    {u.notes && <><h3>{T("What's new")}</h3><div className="pre sel" style={{ maxHeight: 260, overflow: "auto" }}>{u.notes}</div></>}
    <Note>{T("Your voices, recordings and models stay in your data folder. A backup of your library is saved before the update. The studio then closes, installs the update for about a minute without a window, and opens again by itself.")}</Note>
    {u.status === "ready" && busy && <Note tone="warn">{T("Something is still running. A running job goes back to the queue, and a download continues later from the same place.")}</Note>}
  </Modal>;
}

export const AutoCheck = () => { const [auto, setAuto] = usePersisted("updates_auto", true); return <Check label={T("Check for app updates automatically")} checked={auto} onChange={setAuto} help={T("Asks GitHub for the latest version number twice a day. Nothing about you or your work is sent. Updates are installed only when you click.")} />; };

export function UpdateSettings({ version }: { version: string }) {
  const u = use(s => s.update);
  return <section className="panel"><div className="row between wrap"><div><h2>{T("App updates")}</h2><p className="mu">{text(u, version)}</p></div>{u && u.status !== "off" && (["available", "downloading", "ready"].includes(u.status) ? <Btn pri onClick={openUpdate}>{T("Show update")}</Btn> : <Btn disabled={u.status === "checking"} onClick={() => bridge()?.check(false)}><RefreshCw size={14} />{T("Check now")}</Btn>)}</div>
    {u?.status === "error" && <Note tone="warn">{Tb(u.error)}</Note>}{u && u.status !== "off" && <AutoCheck />}</section>;
}
function text(u: Update | null, version: string) {
  if (!u || u.status === "off") return T("Version {0}. This copy has no update source, so new versions are installed by hand.", version);
  if (u.status === "checking") return T("Version {0}. Checking…", version);
  if (u.status === "current") return T("Version {0} is the latest.", version);
  if (u.version) return T("Version {0}. Version {1} is available.", version, u.version);
  return T("Version {0}.", version);
}
