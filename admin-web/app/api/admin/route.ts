import { createHmac, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";
import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";

const COOKIE_NAME = "nova_admin_session";

function matches(left: string, right: string): boolean {
  const a = Buffer.from(left);
  const b = Buffer.from(right);
  return a.length === b.length && timingSafeEqual(a, b);
}

async function proxyAdminRequest(request: NextRequest) {
  const token = process.env.ADMIN_API_TOKEN;
  const cookie = (await cookies()).get(COOKIE_NAME)?.value;
  if (!token || !cookie || !matches(cookie, createHmac("sha256", token).update("nova-admin-session-v1").digest("hex"))) {
    return NextResponse.json({ error: "Admin session required." }, { status: 401 });
  }

  const resource = request.nextUrl.searchParams.get("resource");
  const paths: Record<string, string> = {
    overview: "/api/v1/admin/overview",
    payments: "/api/v1/admin/payments",
    catalog: "/api/v1/admin/products",
    categories: "/api/v1/admin/categories",
    stock: "/api/v1/admin/products",
    "bot-ui": "/api/v1/admin/bot-ui",
    orders: "/api/v1/admin/orders",
    customers: "/api/v1/admin/customers",
    "wallet-credit": "/api/v1/admin/wallet-credit-by-username",
    walletTransactions: "/api/v1/admin/wallet-transactions",
    coupons: "/api/v1/admin/coupons",
    tiers: "/api/v1/admin/tiers",
    broadcasts: "/api/v1/admin/broadcasts",
    replacements: "/api/v1/admin/replacements",
    audit: "/api/v1/admin/audit-logs",
    roles: "/api/v1/admin/roles",
    admins: "/api/v1/admin/admins",
    reports: "/api/v1/admin/reports",
    settings: "/api/v1/admin/settings",
    "reseller-api": "/api/v1/admin/reseller-api",
    maintenance: "/api/v1/admin/maintenance",
    health: "/api/v1/admin/health",
    search: "/api/v1/admin/search",
    "deposit-bnb-recoveries": "/api/v1/admin/deposit-bnb-recoveries",
  };
  let path = resource ? paths[resource] : undefined;
  if (resource === "deposit-sweep-all" && request.method === "POST") {
    path = "/api/v1/admin/deposit-sweeps";
  }
  if (resource === "payments") {
    const params = new URLSearchParams({
      limit: request.nextUrl.searchParams.get("limit") ?? "20",
      offset: request.nextUrl.searchParams.get("offset") ?? "0",
      search: request.nextUrl.searchParams.get("search") ?? "",
    });
    path = `${paths.payments}?${params.toString()}`;
    const id = request.nextUrl.searchParams.get("id");
    if (id) {
      if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid deposit id." }, { status: 400 });
      path = `${paths.payments}/${id}`;
    }
  }
  if (resource === "orders") {
    const params = new URLSearchParams();
    for (const key of ["limit", "offset", "search", "status", "pending", "customer_id"]) {
      const value = request.nextUrl.searchParams.get(key);
      if (value) params.set(key, value);
    }
    path = `${paths.orders}?${params.toString()}`;
    const id = request.nextUrl.searchParams.get("id");
    if (id) {
      if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid order id." }, { status: 400 });
      path = `${paths.orders}/${id}`;
      if (request.nextUrl.searchParams.get("action") === "deliver") path += "/deliver";
    }
  }
  if (resource === "customers" || resource === "wallet-transactions") {
    const key = resource === "customers" ? "customers" : "walletTransactions";
    const params = new URLSearchParams();
    for (const name of ["limit", "offset", "search", "sort", "activity", "status", "kind"]) {
      const value = request.nextUrl.searchParams.get(name);
      if (value) params.set(name, value);
    }
    path = `${paths[key]}?${params.toString()}`;
    if (resource === "customers" && request.method === "GET" && request.nextUrl.searchParams.get("id")) {
      const id = request.nextUrl.searchParams.get("id")!;
      if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid customer id." }, { status: 400 });
      path = `${paths.customers}/${id}`;
      if (request.nextUrl.searchParams.get("action") === "activity") path += `/activity?${params.toString()}`;
      else if (request.nextUrl.searchParams.get("include_history") === "false") path += "?include_history=false";
    }
    if (resource === "customers" && request.method === "POST") {
      const id = request.nextUrl.searchParams.get("id") ?? "";
      if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid customer id." }, { status: 400 });
      path = `${paths.customers}/${id}/wallet-adjust`;
    }
  }
  const simpleResources: Record<string, keyof typeof paths> = {
    coupons: "coupons", tiers: "tiers", broadcasts: "broadcasts", replacements: "replacements",
    "audit-logs": "audit", roles: "roles", admins: "admins", reports: "reports",
    settings: "settings", health: "health", search: "search",
  };
  if (resource && simpleResources[resource]) {
    const basePath = paths[simpleResources[resource]];
    const id = request.nextUrl.searchParams.get("id");
    path = basePath;
    if (id && resource !== "reports" && resource !== "settings" && resource !== "health" && resource !== "search" && resource !== "audit-logs") {
      if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid record id." }, { status: 400 });
      path += `/${id}`;
    }
    if (resource === "reports") path += `?days=${encodeURIComponent(request.nextUrl.searchParams.get("days") ?? "30")}`;
    if (resource === "search") path += `?q=${encodeURIComponent(request.nextUrl.searchParams.get("q") ?? "")}`;
    if (resource === "replacements" && request.nextUrl.searchParams.get("status")) path += `?status=${encodeURIComponent(request.nextUrl.searchParams.get("status")!)}`;
    if (resource === "coupons") {
      const action = request.nextUrl.searchParams.get("action");
      if (id && (action === "customers" || action === "redemptions")) {
        path += `/${action}`;
        const claimId = request.nextUrl.searchParams.get("claim_id");
        if (action === "customers" && claimId) {
          if (!/^[0-9a-f-]{36}$/i.test(claimId)) return NextResponse.json({ error: "Invalid coupon customer id." }, { status: 400 });
          path += `/${claimId}`;
        }
      }
      const params = new URLSearchParams();
      for (const name of ["search", "include_archived", "limit", "offset"]) {
        const value = request.nextUrl.searchParams.get(name);
        if (value) params.set(name, value);
      }
      if (params.size) path += `?${params}`;
    }
    if (resource === "broadcasts" && request.nextUrl.searchParams.get("action") === "audience") {
      const tierId = request.nextUrl.searchParams.get("tier_id");
      path += `/audience${tierId ? `?tier_id=${encodeURIComponent(tierId)}` : ""}`;
    }
  }
  if (resource === "bot-ui-emojis") {
    const pack = request.nextUrl.searchParams.get("pack") ?? "";
    path = `/api/v1/admin/bot-ui/emojis?pack=${encodeURIComponent(pack)}`;
  }
  if (resource === "catalog" && request.method === "PATCH") {
    const id = request.nextUrl.searchParams.get("id") ?? "";
    if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid product id." }, { status: 400 });
    path = `${paths.catalog}/${id}${request.nextUrl.searchParams.get("action") === "status" ? "/status" : ""}`;
  }
  if (resource === "catalog" && request.method === "DELETE") {
    const id = request.nextUrl.searchParams.get("id") ?? "";
    if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid product id." }, { status: 400 });
    path = `${paths.catalog}/${id}`;
  }
  if (resource === "categories" && request.method === "PATCH") {
    const id = request.nextUrl.searchParams.get("id") ?? "";
    if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid category id." }, { status: 400 });
    path = `${paths.categories}/${id}${request.nextUrl.searchParams.get("action") === "status" ? "/status" : ""}`;
  }
  if (resource === "categories" && request.method === "DELETE") {
    const id = request.nextUrl.searchParams.get("id") ?? "";
    if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid category id." }, { status: 400 });
    path = `${paths.categories}/${id}`;
  }
  if (resource === "stock" && request.method === "POST") {
    const id = request.nextUrl.searchParams.get("id") ?? "";
    if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid product id." }, { status: 400 });
    path = `${paths.stock}/${id}/stock`;
  }
  if (resource === "stock" && request.method === "GET") {
    const id = request.nextUrl.searchParams.get("id") ?? "";
    if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid product id." }, { status: 400 });
    const params = new URLSearchParams({
      limit: request.nextUrl.searchParams.get("limit") ?? "100",
      offset: request.nextUrl.searchParams.get("offset") ?? "0",
    });
    path = `${paths.stock}/${id}/stock?${params.toString()}`;
  }
  if (resource === "stock" && request.method === "DELETE" && request.nextUrl.searchParams.get("all") === "true") {
    const id = request.nextUrl.searchParams.get("id") ?? "";
    if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "Invalid product id." }, { status: 400 });
    path = `${paths.stock}/${id}/stock`;
  }
  if (resource === "stock" && ["PATCH", "DELETE"].includes(request.method) &&
      !(request.method === "DELETE" && request.nextUrl.searchParams.get("all") === "true")) {
    const id = request.nextUrl.searchParams.get("id") ?? "";
    const itemId = request.nextUrl.searchParams.get("item_id") ?? "";
    if (!/^[0-9a-f-]{36}$/i.test(id) || !/^[0-9a-f-]{36}$/i.test(itemId)) {
      return NextResponse.json({ error: "Invalid stock item id." }, { status: 400 });
    }
    path = `${paths.stock}/${id}/stock/${itemId}`;
  }
  if (!path) return NextResponse.json({ error: "Unknown admin resource." }, { status: 400 });

  try {
    // Railway hostnames are often entered without a scheme. Public Railway
    // domains require HTTPS; private service hostnames use HTTP internally.
    const configuredBase = process.env.API_INTERNAL_URL?.trim();
    const base = configuredBase || "http://127.0.0.1:8000";
    const defaultScheme = /\.up\.railway\.app(?::\d+)?(?:\/|$)/i.test(base) ? "https" : "http";
    const normalizedBase = /^[a-z][a-z\d+.-]*:\/\//i.test(base) ? base : `${defaultScheme}://${base}`;
    const apiBase = new URL(normalizedBase);
    if (apiBase.protocol !== "http:" && apiBase.protocol !== "https:") {
      throw new Error("API_INTERNAL_URL must use http:// or https://");
    }
    const headers: Record<string, string> = { Authorization: `Bearer ${token}`, Accept: "application/json" };
    let body: string | undefined;
    if (["POST", "PATCH", "PUT"].includes(request.method)) {
      headers["Content-Type"] = "application/json";
      try {
        body = JSON.stringify(await request.json());
      } catch {
        return NextResponse.json({ error: "Request body must be valid JSON." }, { status: 400 });
      }
    }
    if (!["GET", "POST", "PATCH", "PUT", "DELETE"].includes(request.method) ||
        (request.method !== "GET" && resource !== "catalog" && resource !== "bot-ui" &&
          !(request.method === "POST" && (resource === "stock" || resource === "categories" || resource === "broadcasts" ||
            resource === "coupons" || resource === "tiers" || resource === "roles" || resource === "admins" || resource === "wallet-credit" ||
            (resource === "orders" && request.nextUrl.searchParams.get("action") === "deliver") || resource === "customers" || resource === "deposit-sweep-all" || resource === "deposit-bnb-recoveries")) &&
          !(request.method === "PATCH" && ["orders", "coupons", "replacements", "admins", "categories", "stock"].includes(resource ?? "")) &&
          !(request.method === "PUT" && ["tiers", "roles", "maintenance", "reseller-api"].includes(resource ?? "")) &&
          !(request.method === "DELETE" && ["catalog", "categories", "stock", "coupons"].includes(resource ?? "")))) {
      return NextResponse.json({ error: "Unsupported admin operation." }, { status: 405 });
    }
    const upstream = await fetch(new URL(path, apiBase), {
      method: request.method,
      headers,
      body,
      cache: "no-store",
      signal: AbortSignal.timeout(30_000),
    });
    const responseBody = await upstream.text();
    if (!responseBody) return new NextResponse(null, { status: upstream.status });
    try {
      const data = JSON.parse(responseBody);
      // FastAPI validation errors are arrays; present their messages in the web
      // forms instead of turning them into "[object Object]".
      if (Array.isArray(data?.detail)) {
        data.detail = data.detail.map((issue: { loc?: (string | number)[]; msg?: string }) =>
          `${(issue.loc ?? []).filter((part) => part !== "body").join(".")}: ${issue.msg ?? "Invalid value"}`
        ).join("; ");
      }
      if (data?.error_reference && typeof data.detail === "string") {
        data.detail += ` (Reference: ${data.error_reference})`;
      }
      return NextResponse.json(data, { status: upstream.status });
    } catch {
      // FastAPI/proxies can return plain text or HTML for unhandled errors. Keep
      // the upstream status visible instead of replacing it with a JSON parse error.
      console.error("[admin-api] upstream returned non-JSON response", {
        resource: resource ?? "unknown",
        method: request.method,
        status: upstream.status,
        contentType: upstream.headers.get("content-type") ?? "unknown",
      });
      return NextResponse.json({
        error: `The API returned a non-JSON response (HTTP ${upstream.status}). Check the API service logs.`,
      }, { status: upstream.status >= 400 ? upstream.status : 502 });
    }
  } catch (error) {
    // Keep auth headers and response bodies out of logs; the error message identifies
    // connection failures and non-JSON upstream responses without exposing credentials.
    console.error("[admin-api] upstream request failed", {
      resource: resource ?? "unknown",
      method: request.method,
      error: error instanceof Error ? `${error.name}: ${error.message}` : String(error),
    });
    return NextResponse.json({ error: "Could not reach the Nova Keys API." }, { status: 502 });
  }
}

export const GET = proxyAdminRequest;
export const POST = proxyAdminRequest;
export const PATCH = proxyAdminRequest;
export const PUT = proxyAdminRequest;
export const DELETE = proxyAdminRequest;
