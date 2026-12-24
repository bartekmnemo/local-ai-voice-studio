"use strict";
// Desktop shell: one window, one local backend process, nothing else.
const { app, BrowserWindow, Menu, dialog, ipcMain, screen, session, shell } = require("electron");
const { spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const createUpdater = require("./updater");
const { tr, current, remember, system } = require("./lang");
const { complete } = require("./complete");

const NAME = app.getName(); // productName in package.json
const arg = n => { const a = process.argv.find(x => x === `--${n}` || x.startsWith(`--${n}=`)); return a ? a.split("=").slice(1).join("=") || true : null; };
const configDir = process.env.LAVS_CONFIG_DIR || path.join(app.getPath("appData"), NAME);
fs.mkdirSync(path.join(configDir, "window"), { recursive: true });
app.setPath("userData", path.join(configDir, "window"));
app.setAppUserModelId("local.ai.voice.studio");
const safe = !!arg("safe-mode");
if (safe) app.disableHardwareAcceleration();
// The app must stay silent on the network unless the user starts a download.
for (const s of ["disable-background-networking", "disable-component-update", "disable-domain-reliability"]) app.commandLine.appendSwitch(s);
app.commandLine.appendSwitch("disable-features", "OptimizationHints,MediaRouter");
// Hard stop: this process can only reach the local backend, and GitHub for app updates. The window itself is limited to the backend further below.
// Model downloads are made by the backend, and links open in the user's browser.
app.commandLine.appendSwitch("host-resolver-rules", "MAP * ~NOTFOUND , EXCLUDE 127.0.0.1 , EXCLUDE github.com , EXCLUDE *.githubusercontent.com");
app.commandLine.appendSwitch("no-proxy-server");

let win = null, backend = null, origin = "", quitting = false, crashes = [], pendingLog = [];

function logFile() {
  let c = {}; try { c = JSON.parse(fs.readFileSync(path.join(configDir, "locations.json"), "utf8")); } catch { /* first start */ }
  const root = typeof arg("data-root") === "string" ? path.resolve(arg("data-root")) : c.root, d = c.dirs?.logs || (root && path.join(root, "logs"));
  return d && fs.existsSync(d) ? path.join(d, "desktop.log") : null;
}
function log(level, msg) {
  pendingLog.push(JSON.stringify({ ts: new Date(Date.now() - new Date().getTimezoneOffset() * 6e4).toISOString().slice(0, 19), level, msg: String(msg).trim() }));
  const f = logFile() ?? path.join(app.getPath("userData"), "desktop.log");
  try {
    if (fs.existsSync(f) && fs.statSync(f).size > 2e6) fs.renameSync(f, f + ".1");
    fs.appendFileSync(f, pendingLog.join("\n") + "\n"); pendingLog = [];
  } catch { pendingLog = pendingLog.slice(-200); }
}
process.on("uncaughtException", e => { log("ERROR", e.stack || e); });

// ---- Backend ----
function command() {
  if (app.isPackaged) return { exe: path.join(process.resourcesPath, "python", "python.exe"), args: ["-I", "-B", "-X", "utf8", "-m", "lavs"], ui: path.join(process.resourcesPath, "frontend") };
  const root = path.join(__dirname, "..");
  return { exe: path.join(root, "backend", ".venv", "Scripts", "python.exe"), args: ["-X", "utf8", "-m", "lavs"], ui: path.join(root, "frontend", "dist"), env: { PYTHONPATH: path.join(root, "backend") } };
}
function startBackend() {
  return new Promise((ok, fail) => {
    const c = command(), token = crypto.randomBytes(32).toString("base64url"), env = { ...process.env, ...c.env, LAVS_TOKEN: token, LAVS_CONFIG_DIR: configDir, PYTHONUTF8: "1", PYTHONDONTWRITEBYTECODE: "1" };
    if (typeof arg("data-root") === "string") env.LAVS_DATA_ROOT = path.resolve(arg("data-root"));
    if (safe) env.LAVS_SAFE_MODE = "1";
    const p = spawn(c.exe, [...c.args, "--watch-stdin", "--frontend", c.ui], { env, cwd: app.getPath("userData"), windowsHide: true, stdio: ["pipe", "pipe", "pipe"] });
    let out = "", err = "", ready = false;
    const timer = setTimeout(() => { p.kill(); fail(new Error("The studio backend took longer than 60 seconds to start.")); }, 60000);
    p.stdin.on("error", () => { });
    p.stdout.on("data", d => { if (ready) return; out += d; const m = out.match(/READY (\{.*\})/); if (m) { ready = true; clearTimeout(timer); backend = p; ok({ port: JSON.parse(m[1]).port, token }); } });
    p.stderr.on("data", d => { err = (err + d).slice(-4000); log("WARNING", d); });
    p.on("error", e => { clearTimeout(timer); fail(e); });
    p.on("exit", code => {
      clearTimeout(timer); log(quitting ? "INFO" : "ERROR", `backend exited with code ${code}`);
      if (!ready) return fail(new Error(err.trim().split("\n").slice(-3).join("\n") || `The backend stopped with code ${code}.`));
      if (backend === p) backend = null;
      if (!quitting) recover();
    });
  });
}
/** After an update the last files may still be on their way, so the first start waits for them. */
async function filesReady() {
  let files; try { files = require("./manifest.json"); } catch { return; } // only packaged builds have the list
  const bad = await complete(process.resourcesPath, files, { onWait: f => {
    log("WARNING", `waiting for program files, first missing: ${f}`);
    const show = () => win?.webContents.executeJavaScript(`document.querySelector("span").textContent = ${JSON.stringify(tr("Finishing the update. This takes up to a minute…"))}`).catch(() => { });
    if (win?.webContents.isLoading()) win.webContents.once("did-finish-load", show); else show();
  } });
  if (bad) throw new Error("Some program files are missing. Install the app again.");
}
async function connect() {
  if (app.isPackaged) await filesReady();
  const { port, token } = await startBackend();
  origin = `http://127.0.0.1:${port}`; log("INFO", `backend ready on port ${port}`);
  if (win && !win.isDestroyed()) await win.loadURL(`${origin}/auth?t=${token}`);
}
async function recover() {
  crashes = [...crashes.filter(t => Date.now() - t < 120000), Date.now()];
  if (crashes.length <= 3) { try { return await connect(); } catch (e) { return fatal(e); } }
  fatal(new Error("The studio backend stopped several times in a row."));
}
async function fatal(e) {
  log("ERROR", e.stack || e); if (quitting) return;
  const r = await dialog.showMessageBox(win, { type: "error", title: NAME, message: tr("The studio could not start"), detail: `${tr(e.message)}\n\n${tr("Your voices and recordings are not affected.")}`, buttons: ["Try again", "Show log", "Close"].map(tr), defaultId: 0, cancelId: 2, noLink: true });
  if (r.response === 1) shell.showItemInFolder(logFile() ?? path.join(app.getPath("userData"), "desktop.log"));
  if (r.response === 2) { quitting = true; return app.quit(); }
  crashes = []; connect().catch(fatal);
}
function stopBackend() {
  return new Promise(done => {
    const p = backend; if (!p || p.exitCode !== null) return done();
    const t = setTimeout(() => { log("WARNING", "backend did not close in time"); p.kill(); done(); }, 14000);
    p.once("exit", () => { clearTimeout(t); done(); });
    p.stdin.end();
  });
}

// ---- Window ----
const boundsFile = () => path.join(app.getPath("userData"), "bounds.json");
function bounds() {
  try {
    const b = JSON.parse(fs.readFileSync(boundsFile(), "utf8")), a = screen.getDisplayMatching(b).workArea;
    if (b.width >= 800 && b.height >= 500 && b.x < a.x + a.width - 100 && b.x + b.width > a.x + 100 && b.y >= a.y - 20 && b.y < a.y + a.height - 100) return b;
  } catch { /* first start */ }
  return { width: 1440, height: 900 };
}
function createWindow() {
  const b = bounds();
  win = new BrowserWindow({ ...b, minWidth: 900, minHeight: 600, title: NAME, backgroundColor: "#151619", icon: path.join(__dirname, "icon.ico"), show: false, autoHideMenuBar: true,
    // The page draws the top bar. Windows still draws its own three buttons on it, so snapping and touch keep working.
    titleBarStyle: "hidden", titleBarOverlay: { color: "#00000000", symbolColor: "#a0a5b0", height: 40 },
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, sandbox: true, nodeIntegration: false, spellcheck: false, backgroundThrottling: false, additionalArguments: [`--system-language=${system()}`] } });
  if (b.maximized) win.maximize();
  win.once("ready-to-show", () => win.show());
  win.loadFile(path.join(__dirname, "splash.html"), { hash: current() === "pl" ? encodeURIComponent(tr("Starting…")) : "" });
  const wc = win.webContents, ours = u => origin && (u === origin || u.startsWith(origin + "/"));
  wc.on("will-navigate", (e, u) => { if (!ours(u)) e.preventDefault(); });
  wc.setWindowOpenHandler(({ url }) => { if (/^https:\/\//.test(url)) shell.openExternal(url); return { action: "deny" }; });
  wc.on("render-process-gone", (_, d) => { log("ERROR", `window process gone: ${d.reason}`); if (!quitting && origin) wc.reload(); });
  wc.on("before-input-event", (e, i) => {
    if (i.type !== "keyDown" || !i.control || i.alt) return;
    const z = { "=": .5, "+": .5, "-": -.5 }[i.key];
    if (z) { wc.setZoomLevel(Math.max(-2, Math.min(4, wc.getZoomLevel() + z))); e.preventDefault(); } else if (i.key === "0") { wc.setZoomLevel(0); e.preventDefault(); }
  });
  wc.on("context-menu", (_, p) => {
    const f = p.editFlags, items = p.isEditable ? [{ role: "undo", label: tr("Undo"), enabled: f.canUndo }, { role: "redo", label: tr("Redo"), enabled: f.canRedo }, { type: "separator" }, { role: "cut", label: tr("Cut"), enabled: f.canCut }, { role: "copy", label: tr("Copy"), enabled: f.canCopy }, { role: "paste", label: tr("Paste"), enabled: f.canPaste }, { type: "separator" }, { role: "selectAll", label: tr("Select all") }] : p.selectionText.trim() ? [{ role: "copy", label: tr("Copy") }] : [];
    if (items.length) Menu.buildFromTemplate(items).popup({ window: win });
  });
  win.on("close", async e => {
    if (quitting) return;
    e.preventDefault();
    const ask = js => Promise.race([wc.executeJavaScript(js, true), new Promise(r => setTimeout(r, 2500, null))]).catch(() => null);
    const busy = await ask("window.__busy ? window.__busy() : null");
    if (busy) {
      const r = await dialog.showMessageBox(win, { type: "question", title: NAME, message: tr("Close the studio now?"), detail: busy, buttons: ["Close", "Keep working"].map(tr), defaultId: 1, cancelId: 1, noLink: true });
      if (r.response === 1) return;
    }
    await shutDown(); log("INFO", "closed"); app.exit(0);
  });
}
async function shutDown() {
  quitting = true;
  await Promise.race([win.webContents.executeJavaScript("window.__flush ? window.__flush().then(() => 1) : 1", true), new Promise(r => setTimeout(r, 2500))]).catch(() => null);
  try { fs.writeFileSync(boundsFile(), JSON.stringify({ ...win.getNormalBounds(), maximized: win.isMaximized() })); } catch { /* not important */ }
  win.hide(); await stopBackend();
}
const updater = createUpdater({
  log, send: s => { if (win && !win.isDestroyed()) win.webContents.send("update", s); }, prepare: shutDown,
  failed: () => { quitting = false; win.show(); connect().catch(fatal); },
});

const trusted = e => origin && e.senderFrame && e.senderFrame.origin === origin;
const handle = (name, f) => ipcMain.handle(name, (e, ...a) => { if (!trusted(e)) throw new Error("Not allowed"); return f(...a); });
handle("language", l => remember(l));
handle("attention", () => { if (win && !win.isFocused()) { win.flashFrame(true); win.once("focus", () => win.flashFrame(false)); } });
handle("pickFolder", async (title, start) => { const o = { title: String(title), properties: ["openDirectory", "createDirectory"] }; if (start && fs.existsSync(start)) o.defaultPath = start; const r = await dialog.showOpenDialog(win, o); return r.canceled ? null : r.filePaths[0]; });
handle("pickFile", async (title, ext) => { const r = await dialog.showOpenDialog(win, { title: String(title), properties: ["openFile"], filters: ext?.length ? [{ name: ext.map(x => x.toUpperCase()).join(", "), extensions: ext.map(String) }] : [] }); return r.canceled ? null : r.filePaths[0]; });
handle("reveal", async p => { const f = path.normalize(String(p)); if (!path.isAbsolute(f) || !fs.existsSync(f)) return; if (fs.statSync(f).isDirectory()) await shell.openPath(f); else shell.showItemInFolder(f); });
handle("openExternal", async u => { if (/^https:\/\//.test(String(u))) await shell.openExternal(String(u)); });

handle("update:state", () => updater.state());
handle("update:check", auto => updater.check(!!auto));
handle("update:download", () => updater.download());
handle("update:cancel", () => updater.cancel());
handle("update:install", () => updater.install());

if (!app.requestSingleInstanceLock()) app.exit(0);
else {
  app.on("second-instance", () => { if (win) { if (win.isMinimized()) win.restore(); win.show(); win.focus(); } });
  app.on("window-all-closed", () => app.quit());
  app.whenReady().then(() => {
    Menu.setApplicationMenu(null);
    session.defaultSession.setPermissionRequestHandler((_, perm, cb) => cb(perm === "clipboard-sanitized-write"));
    session.defaultSession.webRequest.onBeforeRequest((d, cb) => cb({ cancel: !/^(file|data|blob|devtools|chrome-extension):|^(http|ws):\/\/127\.0\.0\.1:/.test(d.url) }));
    log("INFO", `desktop ${app.getVersion()} started on Windows ${os.release()}${safe ? " in safe mode" : ""}`);
    createWindow();
    connect().catch(fatal);
  });
}
