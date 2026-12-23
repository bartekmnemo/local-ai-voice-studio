"use strict";
// App updates from the project's GitHub Releases. Checking is automatic if the user allows it.
// Downloading and installing always need a click.
const { app } = require("electron");
const fs = require("node:fs");
const path = require("node:path");

const strip = html => String(html ?? "").replace(/<\/(p|li|h\d|ul|ol)>|<br\s*\/?>/gi, "\n").replace(/<li[^>]*>/gi, "• ").replace(/<[^>]+>/g, "")
  .replace(/&(lt|gt|quot|#39|nbsp|amp);/g, (_, e) => ({ lt: "<", gt: ">", quot: '"', "#39": "'", nbsp: " ", amp: "&" })[e]).replace(/\n\s*\n\s*\n+/g, "\n\n").trim().slice(0, 6000);

/** log(level, text); send(state) is called after every change; prepare() closes the backend; failed() brings it back. */
module.exports = function createUpdater({ log, send, prepare, failed }) {
  let state = { status: "idle", current: app.getVersion() }, token = null, up = null, last = 0;
  const put = p => { state = { ...state, ...p }; send(state); return state; };
  const has = app.isPackaged && fs.existsSync(path.join(process.resourcesPath, "app-update.yml"));
  if (!has) { state.status = "off"; return { state: () => state, check: async () => state, download: async () => state, cancel: () => state, install: async () => state }; }

  const { autoUpdater, CancellationToken } = require("electron-updater");
  up = autoUpdater;
  up.autoDownload = false; up.autoInstallOnAppQuit = false; up.allowDowngrade = false; up.allowPrerelease = false;
  up.disableWebInstaller = true;
  // The library adds a random installation id to each request. This app sends the same fixed value for everyone.
  up.requestHeaders = { "x-user-staging-id": "none" };
  up.logger = { info: m => log("INFO", `update: ${m}`), warn: m => log("WARNING", `update: ${m}`), error: m => log("ERROR", `update: ${String(m?.message ?? m).split("\n")[0].slice(0, 300)}`), debug: () => { } };
  const plain = e => {
    const m = String(e?.message ?? e);
    if (/ERR_(INTERNET|NAME|CONNECTION|NETWORK|TIMED|ADDRESS|PROXY)|ENOTFOUND|ETIMEDOUT|ECONN/.test(m)) return "GitHub could not be reached. Check your internet connection.";
    if (/\b404\b|No published versions|latest\.yml/.test(m)) return "No published release was found on GitHub.";
    if (/sha512|checksum/i.test(m)) return "The downloaded file is damaged. It was not installed. Download it again.";
    if (/ENOSPC/.test(m)) return "There is not enough free space on the system drive.";
    return m.split("\n")[0].slice(0, 200);
  };
  up.on("download-progress", p => put({ progress: p.percent / 100, speed: p.bytesPerSecond }));
  up.on("error", e => { if (state.status === "installing") { put({ status: "ready", error: plain(e) }); failed(); } });

  return {
    state: () => state,
    async check(auto) {
      if (["checking", "downloading", "ready", "installing"].includes(state.status) || (auto && Date.now() - last < 36e5)) return state;
      last = Date.now(); put({ status: "checking", error: "" });
      try {
        const r = await up.checkForUpdates(), i = r?.updateInfo;
        if (!r?.isUpdateAvailable) return put({ status: "current", checked: Date.now() });
        const notes = Array.isArray(i.releaseNotes) ? i.releaseNotes.map(n => `${n.version}\n${strip(n.note)}`).join("\n\n") : strip(i.releaseNotes);
        return put({ status: "available", version: i.version, notes, date: i.releaseDate, size: i.files?.[0]?.size ?? null, checked: Date.now() });
      } catch (e) { return put({ status: "error", error: plain(e), checked: Date.now() }); }
    },
    async download() {
      if (state.status !== "available") return state;
      token = new CancellationToken(); put({ status: "downloading", progress: 0, error: "" });
      try { await up.downloadUpdate(token); return put({ status: "ready", progress: 1 }); }
      catch (e) { return put({ status: "available", progress: null, error: token.cancelled ? "" : plain(e) }); }
    },
    cancel() { token?.cancel(); return state; },
    async install() {
      if (state.status !== "ready") return state;
      put({ status: "installing", error: "" }); log("INFO", `installing version ${state.version}`);
      await prepare();
      up.quitAndInstall(true, true);
      return state;
    },
  };
};
