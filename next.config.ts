import type { NextConfig } from "next";

// The browser only ever talks to this origin; /api/v1 is proxied to the FastAPI backend.
// BACKEND_URL defaults to a local backend; docker-compose sets it to http://backend:8000.
const backend = process.env.BACKEND_URL || "http://localhost:8000";

const nextConfig: NextConfig = {
  compress: false, // keep NDJSON answer streams unbuffered through the proxy
  async rewrites() {
    return [{ source: "/api/v1/:path*", destination: `${backend}/api/v1/:path*` }];
  },
};

export default nextConfig;
