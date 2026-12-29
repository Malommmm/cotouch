#!/usr/bin/env node
/**
 * Stage cross-compiled cotouch release binaries into npm optionalDependency
 * package directories matching `npm/cotouch/bin/cotouch.js`:
 *   @cotouch/cli-{darwin-arm64,darwin-x64,linux-arm64,linux-x64,win32-arm64,win32-x64}
 *
 * Usage:
 *   node npm/scripts/stage-platform-packages.mjs --input-dir <dir> [--out npm/dist] [--version 5.0.0] [--all]
 *   node npm/scripts/stage-platform-packages.mjs --bin win32-x64=target/release/cotouch.exe [--out npm/dist]
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const ROOT_PKG_PATH = path.join(REPO_ROOT, "npm", "cotouch", "package.json");

const TARGETS = {
  "darwin-arm64": {
    os: "darwin",
    cpu: "arm64",
    exe: "cotouch",
    triples: ["aarch64-apple-darwin"],
  },
  "darwin-x64": {
    os: "darwin",
    cpu: "x64",
    exe: "cotouch",
    triples: ["x86_64-apple-darwin"],
  },
  "linux-arm64": {
    os: "linux",
    cpu: "arm64",
    exe: "cotouch",
    triples: ["aarch64-unknown-linux-gnu", "aarch64-unknown-linux-musl"],
  },
  "linux-x64": {
    os: "linux",
    cpu: "x64",
    exe: "cotouch",
    triples: ["x86_64-unknown-linux-gnu", "x86_64-unknown-linux-musl"],
  },
  "win32-arm64": {
    os: "win32",
    cpu: "arm64",
    exe: "cotouch.exe",
    triples: ["aarch64-pc-windows-msvc", "aarch64-pc-windows-gnu"],
  },
  "win32-x64": {
    os: "win32",
    cpu: "x64",
    exe: "cotouch.exe",
    triples: ["x86_64-pc-windows-msvc", "x86_64-pc-windows-gnu"],
  },
};

function parseArgs(argv) {
  const opts = {
    outDir: path.join(REPO_ROOT, "npm", "dist"),
    version: null,
    inputDir: null,
    bins: new Map(),
    requireAll: false,
  };

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--out" && argv[i + 1]) {
      opts.outDir = path.resolve(argv[(i += 1)]);
    } else if (arg === "--version" && argv[i + 1]) {
      opts.version = argv[(i += 1)];
    } else if (arg === "--input-dir" && argv[i + 1]) {
      opts.inputDir = path.resolve(argv[(i += 1)]);
    } else if (arg === "--bin" && argv[i + 1]) {
      const spec = argv[(i += 1)];
      const eqIdx = spec.indexOf("=");
      if (eqIdx <= 0 || eqIdx === spec.length - 1) {
        throw new Error(`Invalid --bin spec '${spec}'; expected <target>=<path>`);
      }
      const target = spec.slice(0, eqIdx).trim();
      const binPath = path.resolve(spec.slice(eqIdx + 1).trim());
      if (!Object.prototype.hasOwnProperty.call(TARGETS, target)) {
        throw new Error(`Unsupported target '${target}'. Valid: ${Object.keys(TARGETS).join(", ")}`);
      }
      opts.bins.set(target, binPath);
    } else if (arg === "--all") {
      opts.requireAll = true;
    } else if (arg === "-h" || arg === "--help") {
      console.log(
        "Usage: node npm/scripts/stage-platform-packages.mjs [--input-dir <dir>] [--bin <target>=<path>] [--out <dir>] [--version <semver>] [--all]"
      );
      process.exit(0);
    } else {
      throw new Error(`Unknown or incomplete argument: ${arg}`);
    }
  }

  return opts;
}

function discoverBinary(inputDir, target, meta) {
  const candidates = [
    path.join(inputDir, target, meta.exe),
    path.join(inputDir, `cli-${target}`, "bin", meta.exe),
    path.join(inputDir, `cotouch-${target}`, meta.exe),
    path.join(inputDir, `cotouch-${target}${meta.os === "win32" ? ".exe" : ""}`),
  ];
  for (const triple of meta.triples) {
    candidates.push(path.join(inputDir, triple, meta.exe));
    candidates.push(path.join(inputDir, triple, "release", meta.exe));
    candidates.push(path.join(inputDir, `cotouch-${triple}${meta.os === "win32" ? ".exe" : ""}`));
  }
  return candidates.find((p) => fs.existsSync(p) && fs.statSync(p).isFile()) || null;
}

function stageTarget(outDir, version, target, meta, srcBin, repositoryUrl) {
  const pkgName = `@cotouch/cli-${target}`;
  const pkgDir = path.join(outDir, `cli-${target}`);
  const binDir = path.join(pkgDir, "bin");
  const dstBin = path.join(binDir, meta.exe);

  fs.mkdirSync(binDir, { recursive: true });
  fs.copyFileSync(srcBin, dstBin);
  if (meta.os !== "win32") {
    fs.chmodSync(dstBin, 0o755);
  }

  const pkgJson = {
    name: pkgName,
    version,
    description: `Native cotouch binary for ${target}`,
    license: "MIT",
    homepage: "https://github.com/Malommmm/cotouch",
    repository: {
      type: "git",
      url: repositoryUrl,
    },
    os: [meta.os],
    cpu: [meta.cpu],
    files: ["bin/"],
  };

  fs.writeFileSync(path.join(pkgDir, "package.json"), `${JSON.stringify(pkgJson, null, 2)}\n`, "utf8");
  return { pkgName, pkgDir, dstBin, bytes: fs.statSync(dstBin).size };
}

function main() {
  const opts = parseArgs(process.argv.slice(2));
  const rootPkg = JSON.parse(fs.readFileSync(ROOT_PKG_PATH, "utf8"));
  const version = opts.version || rootPkg.version;
  const repositoryUrl =
    (typeof rootPkg.repository === "string" ? rootPkg.repository : rootPkg.repository?.url) ||
    "https://github.com/Malommmm/cotouch.git";

  const staged = [];
  const missing = [];

  for (const [target, meta] of Object.entries(TARGETS)) {
    let srcBin = opts.bins.get(target) || null;
    if (!srcBin && opts.inputDir) {
      srcBin = discoverBinary(opts.inputDir, target, meta);
    }
    if (!srcBin) {
      missing.push(target);
      continue;
    }
    if (!fs.existsSync(srcBin) || !fs.statSync(srcBin).isFile()) {
      throw new Error(`Binary not found for ${target}: ${srcBin}`);
    }
    staged.push(stageTarget(opts.outDir, version, target, meta, srcBin, repositoryUrl));
  }

  if (opts.requireAll && missing.length > 0) {
    throw new Error(`Missing release binaries for target(s): ${missing.join(", ")}`);
  }
  if (staged.length === 0) {
    throw new Error("No binaries staged. Pass --bin <target>=<path> or --input-dir <dir>.");
  }

  console.log(JSON.stringify({ version, outDir: opts.outDir, staged, missing }, null, 2));
}

try {
  main();
} catch (err) {
  console.error(`stage-platform-packages: ${err.message}`);
  process.exit(1);
}
