/** GET → which SSO providers are configured in this deployment. The login form reads this to
 * decide whether the Google/Microsoft buttons are enabled or honestly disabled. */
import { NextResponse } from "next/server";

import { ApiError, publicApiGet } from "@/server/api-client";
import type { SsoProviderStatus } from "@/lib/types";

export async function GET() {
  try {
    const providers = await publicApiGet<SsoProviderStatus[]>("/v1/auth/sso/providers");
    return NextResponse.json(providers);
  } catch (error) {
    if (error instanceof ApiError) {
      return NextResponse.json(
        error.problem ?? { title: "SSO status failed", status: error.status, detail: error.message },
        { status: error.status },
      );
    }
    return NextResponse.json(
      { title: "Upstream unavailable", status: 502, detail: "Could not reach the API." },
      { status: 502 },
    );
  }
}
