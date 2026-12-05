import { execFileSync } from "node:child_process";

/**
 * Local runs repeat logins many times. Clear only this app's rate-limit counters (exact `rl:`
 * prefix) in the Compose Redis; never FLUSHDB.
 */
export function resetRateLimits(): void {
  if (process.env.E2E_KEEP_RATE_LIMITS) return;
  execFileSync(
    "docker",
    [
      "compose",
      "exec",
      "-T",
      "redis",
      "sh",
      "-c",
      "redis-cli --scan --pattern 'rl:*' | xargs -r redis-cli del > /dev/null",
    ],
    { cwd: "..", stdio: "inherit" },
  );
}

export default function globalSetup(): void {
  resetRateLimits();
}
