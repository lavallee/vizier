/* vizier playground worker: runs the real vizier Python package with Pyodide.
 *
 * Started as a module worker (new Worker(url, {type: "module"})).
 * The page posts {id, cmd, args}; this worker answers {id, ok, result, ms}.
 * Status messages ({type: "status"}) narrate the first load, which downloads
 * Pyodide (a CPython build for WebAssembly) from jsDelivr, PyYAML from
 * Pyodide's package index, and vizier's own wheel from this site. The browser's
 * HTTP cache keeps all of it, so later visits start in a second or two.
 */
let pyodide = null;
let bridge = null;
let ready = null;

function status(stage, detail, extra) {
  self.postMessage({ type: "status", stage, detail, ...(extra || {}) });
}

async function boot() {
  const t0 = performance.now();
  const base = new URL("py/", self.location.href);
  const manifest = await (await fetch(new URL("manifest.json", base), { cache: "no-cache" })).json();
  status("pyodide", `Downloading Python for the browser (Pyodide ${manifest.pyodide_version})`);
  // A module worker: Pyodide 314's classic pyodide.js no longer loads through importScripts.
  const { loadPyodide } = await import(manifest.pyodide_index + "pyodide.mjs");
  pyodide = await loadPyodide({ indexURL: manifest.pyodide_index });
  const tPy = performance.now();
  status("packages", "Loading PyYAML from Pyodide's package index");
  await pyodide.loadPackage(manifest.pyodide_packages, { messageCallback: () => {} });
  status("vizier", `Installing vizier ${manifest.vizier_version}`);
  // Unpack the wheels straight into site-packages: no dependency resolution, so
  // vizier's install-time requirements (mcp, httpx, numpy, pydantic …) are never
  // fetched. The show/explore/analyze path imports none of them at load.
  for (const w of manifest.wheels) {
    const res = await fetch(new URL(w, base).href + "?v=" + manifest.cache_key);
    if (!res.ok) throw new Error(`could not fetch ${w} (${res.status})`);
    pyodide.unpackArchive(await res.arrayBuffer(), "wheel");
  }
  const src = await (await fetch(new URL(manifest.bridge, base) + "?v=" + manifest.cache_key)).text();
  // A directory of our own in Pyodide's virtual filesystem, on sys.path.
  const bridgeDir = "/vizier-playground";
  pyodide.FS.mkdirTree(bridgeDir);
  pyodide.FS.writeFile(`${bridgeDir}/playground_bridge.py`, src);
  pyodide.runPython(`import sys; sys.path.insert(0, ${JSON.stringify(bridgeDir)})`);
  status("import", "Importing vizier.show, vizier.show.explore and vizier.analyze");
  bridge = pyodide.pyimport("playground_bridge");
  pyodide.runPython("import vizier.show, vizier.show.explore, vizier.analyze.report, vizier.analyze.spec_review");
  const version = bridge.version();
  const t1 = performance.now();
  return {
    version,
    pyodide: manifest.pyodide_version,
    python: pyodide.runPython("import sys; sys.version.split()[0]"),
    load_ms: Math.round(t1 - t0),
    pyodide_ms: Math.round(tPy - t0),
    commit: manifest.built_from_commit,
  };
}

const COMMANDS = {
  show: (a) => bridge.run_show(a.csv, a.name || "table.csv", a.claim || "", JSON.stringify(a.overrides || {}), a.top || 3),
  explore: (a) => bridge.run_explore(a.csv, a.name || "table.csv", a.max_views || 24),
  analyze: (a) => bridge.run_analyze(a.markup),
  review: (a) => bridge.run_review_spec(a.spec, a.claim || ""),
};

self.onmessage = async (ev) => {
  const { id, cmd, args } = ev.data || {};
  try {
    if (cmd === "boot") {
      if (!ready) ready = boot();
      const info = await ready;
      self.postMessage({ id, ok: true, result: info });
      return;
    }
    if (!ready) ready = boot();
    await ready;
    const fn = COMMANDS[cmd];
    if (!fn) throw new Error("unknown command " + cmd);
    const t0 = performance.now();
    const out = fn(args || {});
    const ms = Math.round(performance.now() - t0);
    self.postMessage({ id, ok: true, result: JSON.parse(out), ms });
  } catch (err) {
    self.postMessage({ id, ok: false, error: String((err && err.message) || err) });
  }
};
