#!/usr/bin/env node
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const PLATFORM_PACKAGES = {
  "darwin-arm64": "@cotouch/cli-darwin-arm64",
  "darwin-x64": "@cotouch/cli-darwin-x64",
  "linux-arm64": "@cotouch/cli-linux-arm64",
  "linux-x64": "@cotouch/cli-linux-x64",
  "win32-arm64": "@cotouch/cli-win32-arm64",
  "win32-x64": "@cotouch/cli-win32-x64",
};

function resolveOfflineBinary() {
  const envOverride = process.env.COTOUCH_BINARY_PATH;
  if (envOverride && fs.existsSync(envOverride)) {
    return envOverride;
  }

  const exeName = process.platform === "win32" ? "cotouch.exe" : "cotouch";
  const targetKey = `${process.platform}-${process.arch}`;
  const pkgName = PLATFORM_PACKAGES[targetKey];

  if (pkgName) {
    try {
      const pkgJsonPath = require.resolve(`${pkgName}/package.json`);
      const candidate = path.join(path.dirname(pkgJsonPath), "bin", exeName);
      if (fs.existsSync(candidate)) {
        return candidate;
      }
    } catch (_) {
      // Optional platform package not installed; fall back to local binary lookup.
    }
  }

  const localCandidates = [
    path.join(__dirname, exeName),
    path.join(__dirname, "..", "vendor", exeName),
  ];
  for (const candidate of localCandidates) {
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }

  process.stderr.write(
    `cotouch: native binary not found for ${targetKey} (expected ${pkgName || "supported target"} or COTOUCH_BINARY_PATH).\n`
  );
  process.exit(1);
}

const binPath = resolveOfflineBinary();
const result = spawnSync(binPath, process.argv.slice(2), { stdio: "inherit" });

if (result.error) {
  process.stderr.write(`cotouch: failed to launch binary (${result.error.message}).\n`);
  process.exit(1);
}

process.exit(result.status === null ? 1 : result.status);
