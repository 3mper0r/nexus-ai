import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Cache Components (partial prerendering) is off (M6, amendment A.1): a nonce-based
  // CSP needs every page rendered per request; the prerendered static shell's scripts
  // carry no nonce and were blocked (11 violations, no hydration, spike M6-S1).
  // Every page here is per-user anyway, so the static shell was only a skeleton.
  output: "standalone",
  poweredByHeader: false, // no "X-Powered-By: Next.js" (M6)
  experimental: {
    serverActions: {
      // Uploads go browser -> Server Action -> API. The API limit is 20 MiB; the
      // default 1 MB would reject almost every PDF. Includes multipart overhead.
      bodySizeLimit: "21mb",
    },
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
