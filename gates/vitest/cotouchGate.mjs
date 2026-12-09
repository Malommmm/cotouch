/**
 * Portable zero-dependency Node.js / Vitest watermark gate for cotouch (Fingerprint Spec v1).
 *
 * Runs standalone with Node 18+ (`node --test gates/vitest/cotouchGate.mjs`)
 * or imported inside a Vitest / Jest suite.
 */
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const PRUNE_DIRS = new Set(["target", "node_modules", "__pycache__"]);
const GRAPH_GENERATED = new Set(["_meta/graph-state.json", "_meta/code-graph.json", "_meta/scan-cache.json"]);
const GRAPH_EXTS = new Set([".md", ".json"]);
const GATE_EXTS = new Set([".py", ".html", ".json"]);
const DEFAULT_MONITORED_EXTS = [
  ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".xml", ".sql",
  ".yaml", ".yml", ".json", ".md", ".docx", ".properties", ".prisma",
];

function compareCodePoints(a, b) {
  const ca = Array.from(a);
  const cb = Array.from(b);
  const n = Math.min(ca.length, cb.length);
  for (let i = 0; i < n; i++) {
    const da = ca[i].codePointAt(0);
    const db = cb[i].codePointAt(0);
    if (da !== db) return da - db;
  }
  return ca.length - cb.length;
}

function extOf(rel) {
  const base = rel.includes("/") ? rel.slice(rel.lastIndexOf("/") + 1) : rel;
  const dot = base.lastIndexOf(".");
  return dot >= 0 ? base.slice(dot).toLowerCase() : "";
}

export function fpSkip(relPosix) {
  const parts = relPosix.split("/");
  if (parts[parts.length - 1].startsWith("~$")) return true;
  for (let i = 0; i < parts.length; i++) {
    if (parts[i].startsWith(".")) return true;
    if (i < parts.length - 1 && PRUNE_DIRS.has(parts[i])) return true;
  }
  return false;
}

export function fpWalk(rootDir, baseRel) {
  const base = baseRel ? path.join(rootDir, baseRel) : rootDir;
  const out = [];
  if (!fs.existsSync(base) || !fs.statSync(base).isDirectory()) return out;

  function visit(cur) {
    const entries = fs.readdirSync(cur, { withFileTypes: true });
    for (const ent of entries) {
      const full = path.join(cur, ent.name);
      if (ent.isDirectory()) {
        if (!ent.name.startsWith(".") && !PRUNE_DIRS.has(ent.name)) visit(full);
      } else if (ent.isFile()) {
        const rel = path.relative(rootDir, full).split(path.sep).join("/");
        if (!fpSkip(rel)) out.push(rel);
      }
    }
  }

  visit(base);
  return out.sort(compareCodePoints);
}

export function fileDigest(filePath) {
  let buf = fs.readFileSync(filePath);
  if (!path.basename(filePath).toLowerCase().endsWith(".docx")) {
    const filtered = [];
    for (let i = 0; i < buf.length; i++) {
      if (buf[i] === 0x0d && i + 1 < buf.length && buf[i + 1] === 0x0a) continue;
      filtered.push(buf[i]);
    }
    buf = Buffer.from(filtered);
  }
  return crypto.createHash("sha256").update(buf).digest("hex");
}

export function fingerprint(rootDir, rels) {
  const uniqueSorted = Array.from(new Set(rels)).sort(compareCodePoints);
  const hash = crypto.createHash("sha256");
  for (const rel of uniqueSorted) {
    const digest = fileDigest(path.join(rootDir, rel));
    hash.update(Buffer.from(`${rel}\0${digest}\n`, "utf8"));
  }
  return hash.digest("hex");
}

test("Fingerprint Spec v1 matches shared golden vectors (Python <-> Java <-> Node parity)", () => {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const cand = path.resolve(here, "../../engine/cotouch/fingerprint_vectors.json");
  if (!fs.existsSync(cand)) return;
  const doc = JSON.parse(fs.readFileSync(cand, "utf8"));
  for (const c of doc.cases) {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "ct-vec-"));
    try {
      for (const [rel, content] of Object.entries(c.files)) {
        const target = path.join(tmp, rel);
        fs.mkdirSync(path.dirname(target), { recursive: true });
        fs.writeFileSync(target, Buffer.from(content, "utf8"));
      }
      const exts = new Set(c.extensions.map((e) => e.toLowerCase()));
      const rels = fpWalk(tmp, c.walkBase).filter((r) => exts.has(extOf(r)));
      assert.deepEqual(rels, c.expectedRels, c.name);
      assert.equal(fingerprint(tmp, rels), c.expectedFingerprint, c.name);
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  }
});

test("Live workspace three-watermark verification (when COTOUCH_ROOT is set)", () => {
  const explicitDir = process.env.COTOUCH_DIR || process.env.DEEP_GRAPH_DIR || process.env.DOMAIN_GRAPH_DIR;
  let graphRel = (explicitDir || "docs/cotouch").replace(/^\/+|\/+$/g, "");
  const rawRoot = process.env.COTOUCH_ROOT || process.env.DEEP_GRAPH_ROOT || process.env.DOMAIN_GRAPH_ROOT;
  const rootDir = rawRoot ? path.resolve(rawRoot) : null;
  if (rootDir && !explicitDir && !fs.existsSync(path.join(rootDir, graphRel, "_meta/graph-state.json"))) {
    for (const legacy of ["docs/deep-graph", "docs/domain-graph"]) {
      if (fs.existsSync(path.join(rootDir, legacy, "_meta/graph-state.json"))) {
        graphRel = legacy;
        break;
      }
    }
  }
  if (!rootDir || !fs.existsSync(path.join(rootDir, graphRel, "_meta/graph-state.json"))) return;

  const gdir = path.join(rootDir, graphRel);
  const prof = JSON.parse(fs.readFileSync(path.join(gdir, "_meta/project-profile.json"), "utf8"));
  const state = JSON.parse(fs.readFileSync(path.join(gdir, "_meta/graph-state.json"), "utf8"));

  const exempt = [...(prof.exemptPrefixes || []), `${graphRel}/`];
  if (prof.engineDir) exempt.push(`${prof.engineDir.replace(/^\/+|\/+$/g, "")}/`);
  exempt.push(...(prof.gateFiles || []));
  const exts = new Set((prof.monitoredExtensions || DEFAULT_MONITORED_EXTS).map((e) => e.toLowerCase()));
  const monDirs = (prof.monitoredDirs || []).map((d) => d.replace(/^\/+|\/+$/g, ""));
  const monFiles = new Set(prof.monitoredFiles || []);

  const isMon = (rel) => {
    if (fpSkip(rel) || exempt.some((ex) => rel === ex || rel.startsWith(ex))) return false;
    if (monFiles.has(rel)) return true;
    return exts.has(extOf(rel)) && monDirs.some((d) => rel.startsWith(`${d}/`));
  };

  const mon = new Set();
  for (const d of monDirs) {
    for (const r of fpWalk(rootDir, d)) if (isMon(r)) mon.add(r);
  }
  for (const f of monFiles) {
    if (fs.existsSync(path.join(rootDir, f)) && isMon(f)) mon.add(f);
  }
  const gra = fpWalk(rootDir, graphRel).filter(
    (r) => GRAPH_EXTS.has(extOf(r)) && !GRAPH_GENERATED.has(r.slice(graphRel.length + 1))
  );
  const gat = [];
  if (prof.engineDir) {
    for (const r of fpWalk(rootDir, prof.engineDir.replace(/^\/+|\/+$/g, ""))) {
      if (GATE_EXTS.has(extOf(r))) gat.push(r);
    }
  }
  for (const g of prof.gateFiles || []) {
    if (fs.existsSync(path.join(rootDir, g)) && !fpSkip(g)) gat.push(g);
  }

  const prim = state.repos.primary || state.repos.backend;
  const mode = prof.watermarkMode || "strict-tree";
  if (mode === "structural") {
    assert.equal(state.watermarkMode, "structural", "watermarkMode mismatch; run sync --advance-watermark");
    const structExts = new Set(
      (prof.structuralExtensions || [".sql", ".prisma", ".tla", ".bpmn", ".docx"]).map((e) => e.toLowerCase())
    );
    const contractMon = Array.from(mon).filter((r) => structExts.has(extOf(r)));
    assert.equal(fingerprint(rootDir, contractMon), prim.contractFilesFingerprint, "contractFilesFingerprint drift");
  } else {
    assert.equal(fingerprint(rootDir, mon), prim.monitoredTreeFingerprint, "monitoredTreeFingerprint drift");
  }
  assert.equal(fingerprint(rootDir, gra), state.graphContentFingerprint, "graphContentFingerprint drift");
  assert.equal(fingerprint(rootDir, gat), state.gateFingerprint, "gateFingerprint drift");
});
