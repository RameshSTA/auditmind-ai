import { NextResponse } from "next/server";

import { clearRefreshToken, clearSession } from "@/server/session";

export async function POST(request: Request) {
  await clearSession();
  await clearRefreshToken();
  return NextResponse.redirect(new URL("/", request.url), { status: 303 });
}
