import { spawn } from "node:child_process";
import { mkdtemp } from "node:fs/promises";
import { createServer, type Server } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it } from "vitest";

const CLI = fileURLToPath(new URL("../dist/cli.js", import.meta.url));

// MCP stdio shutdown: the host closes the server's stdin and waits for it to
// exit before signalling. crowdcode-mcp 0.13.10 never exited while its backend
// connection was open, and under `npx` on npm 10 (Node 22) the host's SIGTERM
// reaches npx, not the server: OpenCrowd's `doctor` and headless runs hung on
// the orphan holding their pipe, and the orphan ran on.
describe("crowdcode-mcp serve", () => {
  let backend: Server | undefined;
  afterEach(() => {
    backend?.closeAllConnections();
    backend?.close();
  });

  it("exits when the host closes stdin, even with a backend request open", async () => {
    // A backend that takes the request and never answers (a cold start).
    backend = createServer(() => {});
    await new Promise<void>((resolve) => backend!.listen(0, "127.0.0.1", resolve));
    const { port } = backend.address() as { port: number };
    const home = await mkdtemp(join(tmpdir(), "crowdcode-serve-"));

    const child = spawn(process.execPath, [CLI], {
      env: {
        ...process.env,
        HOME: home,
        CROWDCODE_HOME: join(home, ".crowdcode"),
        CROWDCODE_DISABLE_MODEL: "1",
        CROWDCODE_BACKEND_URL: `http://127.0.0.1:${port}/mcp`,
      },
      stdio: ["pipe", "ignore", "ignore"],
    });
    // Let it start and reach the backend, then hang up the way a host does.
    await new Promise((resolve) => setTimeout(resolve, 1_500));
    child.stdin.end();

    const exited = await new Promise<boolean>((resolve) => {
      const timer = setTimeout(() => resolve(false), 8_000);
      child.once("exit", () => { clearTimeout(timer); resolve(true); });
    });
    if (!exited) child.kill("SIGKILL");
    expect(exited).toBe(true);
  }, 20_000);
});
