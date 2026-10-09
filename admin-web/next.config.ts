import type { NextConfig } from "next";
const adminPaths = ["overview", "orders", "pending-delivery", "products", "categories", "inventory", "customers", "wallet-transactions", "deposits", "coupons", "broadcasts", "reports", "customer-tiers", "replacements", "bot-studio", "admins", "audit-logs", "settings", "health"];
const config: NextConfig = {
  output: "standalone",
  async rewrites() {
    return { beforeFiles: [
      ...adminPaths.map((section) => ({ source: `/${section}`, destination: "/" })),
      ...["orders", "products", "customers", "deposits", "coupons", "broadcasts", "replacements"].map((section) => ({ source: `/${section}/:id`, destination: "/" })),
    ] };
  },
};
export default config;
