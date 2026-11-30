/**
 * Server start (M6, ADR 0037, amendment A.7): a production web server refuses unsafe
 * configuration before it serves anything. The check uses Node.js APIs, so it is
 * imported only in the Node.js runtime (as the Next.js instrumentation guide advises).
 */
export async function register(): Promise<void> {
  if (process.env.NEXT_RUNTIME === "nodejs") {
    const { checkProductionConfiguration } = await import("./instrumentation-node");
    checkProductionConfiguration();
  }
}
