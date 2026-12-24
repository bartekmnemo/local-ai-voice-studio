import { T, Tb } from "../i18n";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { FileInput, FileOutput } from "lucide-react";
import { api, attempt, bytes, load, use, when } from "../store";
import type { Dict } from "../types";
import { Bar, Btn, Check, Modal, Note, PathField, Reveal } from "../ui";

/** The transfer that runs now, also after its window was closed. Read when the app is about to close. */
export const moving = { on: false };
/** What a file holds, or what it would add. */
const amounts = (c: Dict) => T("Voices: {0} · recordings: {1} · projects: {2} · texts: {3}", c.voices, c.recordings, c.projects, c.documents);

function useTransfer(kind: "save" | "load", onDone?: () => void) {
  const [st, setSt] = useState<Dict | null>(null), timer = useRef(0), done = useRef(onDone); done.current = onDone;
  const show = (s: Dict) => { const mine = s.kind === kind; moving.on = s.status === "working"; if (mine) setSt(s); if (mine && s.status === "done") done.current?.(); return s.status === "working"; };
  const watch = () => { timer.current = window.setTimeout(async () => { const s = await api("/transfer").catch(() => null); if (!s || show(s)) watch(); }, 400); };
  useEffect(() => { api("/transfer").then(s => { if (s.status === "working" && s.kind === kind) { show(s); watch(); } }).catch(() => { }); return () => clearTimeout(timer.current); }, []);
  return { st, clear: () => setSt(null), start: async (body: Dict) => { const s = await attempt(() => api(`/transfer/${kind}`, body)); if (s && show(s)) watch(); } };
}
const Progress = ({ st, title, children, onClose }: { st: Dict; title: string; children: ReactNode; onClose: () => void }) => <Modal title={title} onClose={onClose} footer={<><Btn onClick={() => api("/transfer", undefined, "DELETE")}>{T("Cancel")}</Btn><Btn onClick={onClose}>{T("Continue in the background")}</Btn></>}><Bar value={st.total ? st.done / st.total : null} busy={!st.total} /><p className="mu num">{st.total ? T("{0} of {1}", bytes(st.done), bytes(st.total)) : T("Preparing…")}</p>{children}</Modal>;

function SaveAll({ onClose }: { onClose: () => void }) {
  const [size, setSize] = useState<Dict | null>(null), [folder, setFolder] = useState(""), [all, setAll] = useState(true), { st, start } = useTransfer("save"), r = st?.result;
  useEffect(() => { attempt(() => api("/transfer/size")).then(x => x && setSize(x)); }, []);
  if (st?.status === "working") return <Progress st={st} title={T("Saving everything to one file")} onClose={onClose}><p className="help">{T("You can keep working. Changes made from now on are not in this file.")}</p></Progress>;
  if (st?.status === "done") return <Modal title={T("The file is ready")} onClose={onClose} footer={<><Reveal path={r.path} label={T("Show in Explorer")} /><Btn pri onClick={onClose}>{T("Done")}</Btn></>}><div className="mono sel pre">{r.path}</div><p className="mu num">{bytes(r.size)} · {amounts(r.counts)}</p>
    <ol style={{ margin: 0, paddingLeft: 18 }}><li>{T("Copy this file to the other computer, for example on a USB drive.")}</li><li>{T("Install the app there and set up the speech models.")}</li><li>{T("In Settings, under “Move to another computer”, press “Load a file”.")}</li></ol></Modal>;
  return <Modal title={T("Save everything to one file")} onClose={onClose} footer={<><Btn onClick={onClose}>{T("Cancel")}</Btn><Btn pri onClick={() => start({ folder: folder.trim() || undefined, recordings: all })}><FileOutput size={14} />{T("Save the file")}{size && ` (${bytes(all ? size.size : size.size_without)})`}</Btn></>}>
    {st?.status === "failed" && <Note tone="bad">{Tb(st.error)}</Note>}{st?.status === "cancelled" && <Note>{T("Stopped. No file was left behind.")}</Note>}
    <p>{T("The file holds your voices, recordings, books, scripts, edits and projects. Nothing on this computer changes.")}</p><p className="mu num">{size ? amounts(size) : T("Measuring folders…")}</p>
    <PathField label={T("Save in")} value={folder} onChange={setFolder} help={T("Empty uses the export folder of this app. You can also choose a USB drive.")} />
    <Check label={T("Include recordings")} checked={all} onChange={setAll} help={T("Without them the file is much smaller. Voices, books and scripts still go along, but have to be recorded again.")} />
    <p className="help">{T("Speech models and saved exports are not in the file. Models are set up separately on every computer.")}</p></Modal>;
}

function LoadAll({ onClose }: { onClose: () => void }) {
  const [path, setPath] = useState(""), [info, setInfo] = useState<Dict | null>(null), [err, setErr] = useState(""), [busy, setBusy] = useState(false), { st, start } = useTransfer("load", () => load.boot()), here = use(s => s.voices.length > 0 || s.projects.length > 0);
  useEffect(() => { setInfo(null); setErr(""); if (!path.trim()) return; let on = true; setBusy(true); const t = setTimeout(() => api("/transfer/peek", { path }).then(x => on && setInfo(x), e => on && setErr(e.message)).finally(() => on && setBusy(false)), 400); return () => { on = false; clearTimeout(t); setBusy(false); }; }, [path]);
  if (st?.status === "working") return <Progress st={st} title={T("Adding everything to this computer")} onClose={onClose}><p className="help">{T("Every file is checked while it is copied.")}</p></Progress>;
  const sum = (a: Dict, k: "new" | "newer") => Object.fromEntries(Object.entries(a).map(([n, x]) => [n, (x as Dict)[k]])), some = (c: Dict) => Object.values(c).some(x => (x as number) > 0);
  if (st?.status === "done") { const a = st.result.add, fresh = sum(a, "new"), newer = sum(a, "newer"); return <Modal title={T("The file was loaded")} onClose={onClose} footer={<Btn pri onClick={onClose}>{T("Done")}</Btn>}><p className="num">{some(fresh) ? T("Added. {0}", amounts(fresh)) : T("There was nothing new in this file.")}</p>{some(newer) && <p className="num">{T("Updated to the newer version. {0}", amounts(newer))}</p>}{st.result.safety_backup && <p className="help">{T("The state from before is saved under Backups.")}</p>}</Modal>; }
  const fresh = info && sum(info.add, "new"), newer = info && sum(info.add, "newer");
  return <Modal title={T("Load a file from another computer")} onClose={onClose} footer={<><Btn onClick={onClose}>{T("Cancel")}</Btn><Btn pri disabled={!info || busy} onClick={() => start({ path })}><FileInput size={14} />{T("Add to this computer")}</Btn></>}>
    {st?.status === "failed" && <Note tone="bad">{Tb(st.error)} {T("Nothing was changed.")}</Note>}{st?.status === "cancelled" && <Note>{T("Stopped. Nothing was changed.")}</Note>}
    <PathField label={T("File")} value={path} onChange={setPath} pick="file" ext={["zip"]} help={T("The file made with “Save everything to one file”. Its name starts with “Voice Studio”.")} />
    {busy && <p className="dim">{T("Checking…")}</p>}{err && <Note tone="bad">{Tb(err)}</Note>}
    {info && <div className="panel" style={{ gap: 6 }}><span className="mu sm num">{T("Saved {0}, {1}", when(info.created), bytes(info.size))}</span>{some(fresh!) && <p className="num">{T("To add. {0}", amounts(fresh!))}</p>}{some(newer!) && <p className="num">{T("Newer than here. {0}", amounts(newer!))}</p>}{!some(fresh!) && !some(newer!) && <p>{T("Everything in this file is already here.")}</p>}{!info.recordings && <p className="help">{T("This file was saved without recordings.")}</p>}</div>}
    {here && <p className="help">{T("Your voices and recordings on this computer stay. If something is on both computers, the version changed last is kept.")}</p>}</Modal>;
}

/** Moving to another computer. During the first start only the second half makes sense. */
export function Moving({ first }: { first?: boolean }) {
  const [open, setOpen] = useState<"" | "save" | "load">("");
  return <section className="panel"><div className="row between wrap"><div className="grow" style={{ minWidth: 260 }}><h2>{first ? T("Coming from another computer?") : T("Move to another computer")}</h2><p className="mu sm">{first ? T("Load the file with your voices and projects. You can also do it later in Settings.") : T("Save your voices, recordings and projects to one file, and load it on the other computer.")}</p></div>
    <span className="row wrap">{!first && <Btn onClick={() => setOpen("save")}><FileOutput size={14} />{T("Save everything to one file")}</Btn>}<Btn onClick={() => setOpen("load")}><FileInput size={14} />{T("Load a file")}</Btn></span></div>
    {open === "save" && <SaveAll onClose={() => setOpen("")} />}{open === "load" && <LoadAll onClose={() => setOpen("")} />}</section>;
}
