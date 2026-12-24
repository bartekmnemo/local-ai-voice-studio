// Waits until every program file is in place. Someone may open the app from its icon while an update is still copying files.
"use strict";
const fs = require("node:fs"), path = require("node:path");
/** The first file that is missing or has the wrong size, or null when everything is there. */
function missing(root, files) {
  for (const [f, size] of Object.entries(files)) { try { if (fs.statSync(path.join(root, f)).size !== size) return f; } catch { return f; } }
  return null;
}
/** Resolves to null when the files are complete, or to the first bad file after `limit` ms without any progress. */
async function complete(root, files, { onWait = () => { }, limit = 60000, step = 700 } = {}) {
  let bad = missing(root, files), last = bad, since = Date.now();
  if (bad) onWait(bad);
  while (bad && Date.now() - since < limit) {
    await new Promise(r => setTimeout(r, step));
    bad = missing(root, files); if (bad !== last) { last = bad; since = Date.now(); }
  }
  return bad;
}
module.exports = { complete, missing };
