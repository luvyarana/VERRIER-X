import type { NextConfig } from "next";

// The API runs on Render. In production the site forwards /api/* there, so the page and
// its API share one address (no cross-site requests). BACKEND_URL overrides the target.
const BACKEND_URL = (process.env.BACKEND_URL || "https://verrier-x-api.onrender.com").replace(/\/$/, "");

const nextConfig: NextConfig = {
  async rewrites() {
    if (process.env.NODE_ENV !== "production") return [];
    return [{ source: "/api/:path*", destination: `${BACKEND_URL}/api/:path*` }];
  },
  cacheComponents: true,
  partialPrefetching: true,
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
