import type { NextConfig } from "next";

// On Vercel this must be the Render API URL (e.g. https://apex-api.onrender.com); it is baked
// into the rewrites at build time, so a missing value would silently point at localhost.
if (process.env.VERCEL && !process.env.API_ORIGIN) {
  throw new Error("Set API_ORIGIN in the Vercel project to the backend URL, then redeploy.");
}
const API_ORIGIN = (process.env.API_ORIGIN ?? "http://localhost:8000").replace(/\/+$/, "");

const nextConfig: NextConfig = {
  output: "standalone",
  // Browser talks to same-origin /api/*; Next proxies to FastAPI (no CORS, one origin).
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${API_ORIGIN}/api/:path*` }];
  },
};

export default nextConfig;
