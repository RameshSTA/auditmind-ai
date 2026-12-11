import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { FindingEvidence } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; findingId: string }>;
}

/** GET → the citations attached to one finding (Wave A: image evidence
 * carries document_id + bbox). */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, findingId } = await context.params;
    const evidence = await apiFetch<FindingEvidence[]>(
      persona,
      `/v1/engagements/${engagementId}/findings/${findingId}/evidence`,
    );
    return NextResponse.json(evidence);
  });
}

/** POST {chunk_id, citation_text, document_id?, bbox?} → attach one citation
 * to a finding (the citation graph FR-8.1/AC-05 require). API enforces
 * CAN_AUTHOR_FINDINGS. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, findingId } = await context.params;
    const body = (await request.json()) as unknown;
    const evidence = await apiFetch<FindingEvidence>(
      persona,
      `/v1/engagements/${engagementId}/findings/${findingId}/evidence`,
      { method: "POST", body },
    );
    return NextResponse.json(evidence, { status: 201 });
  });
}
