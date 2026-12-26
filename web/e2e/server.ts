import { spawn } from "node:child_process";
import { createInterface } from "node:readline";

// Playwright's signal-based webServer teardown is not portable to Windows.
export default async function startServer() {
  const child = spawn(
    process.env.PDFTRANS_PYTHON || "python",
    ["-m", "tests.browser_server", "--parent-pipe"],
    {
      cwd: new URL("../../", import.meta.url),
      stdio: ["pipe", "pipe", "inherit"],
      windowsHide: true,
    },
  );
  const exited = new Promise<number | null>((resolve, reject) => {
    child.once("error", reject);
    child.once("exit", resolve);
  });
  const stop = async () => {
    child.stdin.end();
    const kill = setTimeout(() => child.kill(), 30000);
    try {
      const code = await exited;
      if (code !== 0) throw new Error("Browser fixture terminated unexpectedly (" + code + ")");
    } finally {
      clearTimeout(kill);
    }
  };
  const lines = createInterface({ input: child.stdout });
  const timeout = setTimeout(() => child.kill(), 120000);
  try {
    await Promise.race([
      new Promise<void>((ready) => {
        lines.on("line", (line) => {
          if (line === "fixture-ready") ready();
          else console.log(line);
        });
      }),
      exited.then((code) => {
        throw new Error("Browser fixture failed to start (" + code + ")");
      }),
    ]);
    return stop;
  } finally {
    clearTimeout(timeout);
  }
}
