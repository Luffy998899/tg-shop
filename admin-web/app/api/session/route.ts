import { createHmac, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";
import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";

const COOKIE_NAME = "nova_admin_session";

function sessionDigest(token: string): string {
  return createHmac("sha256", token).update("nova-admin-session-v1").digest("hex");
}

function matches(left: string, right: string): boolean {
  const a = Buffer.from(left);
  const b = Buffer.from(right);
  return a.length === b.length && timingSafeEqual(a, b);
}

export async function GET() {
  const token = process.env.ADMIN_API_TOKEN;
  const session = (await cookies()).get(COOKIE_NAME)?.value;
  return NextResponse.json({ authenticated: Boolean(token && session && matches(session, sessionDigest(token))) });
}

export async function POST(request: NextRequest) {
  const expected = process.env.ADMIN_API_TOKEN;
  if (!expected) return NextResponse.json({ error: "Admin authentication is not configured." }, { status: 503 });

  let supplied = "";
  try {
    const body = await request.json();
    supplied = typeof body.token === "string" ? body.token : "";
  } catch {
    return NextResponse.json({ error: "Enter the admin token." }, { status: 400 });
  }
  if (!supplied || !matches(supplied, expected)) {
    return NextResponse.json({ error: "That admin token was not accepted." }, { status: 401 });
  }

  const response = NextResponse.json({ authenticated: true });
  const forwardedProto = request.headers.get("x-forwarded-proto")?.split(",")[0]?.trim();
  const requestProto = forwardedProto ?? request.nextUrl.protocol.replace(":", "");
  response.cookies.set(COOKIE_NAME, sessionDigest(expected), {
    httpOnly: true,
    sameSite: "strict",
    secure: requestProto === "https",
    path: "/",
    maxAge: 8 * 60 * 60,
  });
  return response;
}

export async function DELETE() {
  const response = NextResponse.json({ authenticated: false });
  response.cookies.set(COOKIE_NAME, "", { httpOnly: true, sameSite: "strict", path: "/", maxAge: 0 });
  return response;
}
