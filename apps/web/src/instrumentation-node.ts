/**
 * Server start (M6, ADR 0037, amendment A.7): a production web server refuses unsafe
 * configuration before it serves anything. Messages name the variable, never a value.
 */

export function productionProblems(env: Record<string, string | undefined>): string[] {
  const problems: string[] = [];
  if (env.SESSION_COOKIE_INSECURE === "true") {
    problems.push("SESSION_COOKIE_INSECURE must not be set in production (cookies need Secure)");
  }
  const hops = env.TRUSTED_PROXY_HOPS ?? "0";
  if (hops !== "0" && hops !== "1") {
    problems.push("TRUSTED_PROXY_HOPS must be 0 or 1 (one trusted edge proxy at most)");
  }
  const base = env.API_BASE_URL;
  if (!base) {
    problems.push("API_BASE_URL must be set to the API's internal address");
  } else {
    try {
      const url = new URL(base);
      if (url.protocol !== "http:" && url.protocol !== "https:") throw new Error("scheme");
      if (url.username || url.password) problems.push("API_BASE_URL must not contain credentials");
    } catch {
      problems.push("API_BASE_URL is not a valid http(s) URL");
    }
  }
  return problems;
}

/** Node.js runtime only (imported by instrumentation.ts). */
export function checkProductionConfiguration(): void {
  if (process.env.NODE_ENV !== "production" || process.env.NEXT_PHASE === "phase-production-build") {
    return;
  }
  const problems = productionProblems(process.env);
  if (problems.length > 0) {
    console.error(`nexus-web: unsafe production configuration: ${problems.join("; ")}`);
    process.exit(1);
  }
}
