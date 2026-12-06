import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PORT = 8787;

// Run Code Mode Wrangler's JS entry point directly via Node (avoids Windows .cmd spawn EINVAL in Node v24)
const WRANGLER_JS = path.join(__dirname, "node_modules", "wrangler", "bin", "wrangler.js");
const NPX_CLI_JS = path.join(path.dirname(process.execPath), "node_modules", "npm", "bin", "npx-cli.js");

function cleanLog(chunk) {
  return chunk
    .toString("utf8")
    // Replace UTF-8 arrows with clean ASCII arrows before stripping non-ASCII
    .replace(/\u2192/g, "->")
    .replace(/\u2190/g, "<-")
    // Strip ANSI color escape codes
    .replace(/\x1B\[[0-9;]*[A-Za-z]/g, "")
    // Strip emojis, box-drawing characters, and any remaining non-ASCII bytes
    .replace(/[^\x09\x0A\x0D\x20-\x7E]/g, "");
}

async function isServerReady(port) {
  try {
    const res = await fetch(`http://127.0.0.1:${port}/mcp`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    return res.status > 0;
  } catch {
    return false;
  }
}

async function waitForServer(port, timeoutMs = 20000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    if (await isServerReady(port)) return;
    await new Promise((r) => setTimeout(r, 400));
  }
  throw new Error(`Timed out waiting for Wrangler dev server on port ${port}`);
}

let wranglerProc = null;

if (!(await isServerReady(PORT))) {
  wranglerProc = spawn(process.execPath, [WRANGLER_JS, "dev", "--port", String(PORT)], {
    cwd: __dirname,
    env: { ...process.env, NO_COLOR: "1" },
    stdio: ["ignore", "pipe", "pipe"],
  });
  wranglerProc.stdout.on("data", (d) => process.stderr.write(cleanLog(d)));
  wranglerProc.stderr.on("data", (d) => process.stderr.write(cleanLog(d)));
  await waitForServer(PORT);
}

const remoteProc = spawn(
  process.execPath,
  [NPX_CLI_JS, "-y", "mcp-remote", `http://127.0.0.1:${PORT}/mcp`, "--allow-http"],
  {
    cwd: __dirname,
    env: { ...process.env, NO_COLOR: "1" },
    stdio: ["inherit", "inherit", "pipe"],
  }
);
remoteProc.stderr.on("data", (d) => process.stderr.write(cleanLog(d)));

const cleanup = () => {
  if (wranglerProc) wranglerProc.kill();
  process.exit(0);
};

process.on("SIGINT", cleanup);
process.on("SIGTERM", cleanup);
remoteProc.on("exit", cleanup);
