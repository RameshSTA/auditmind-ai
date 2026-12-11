import { redirect } from "next/navigation";

import { getSessionPersona } from "@/server/session";
import { TrustCentrePanel } from "@/components/TrustCentrePanel";

export default async function TrustCentrePage() {
  const persona = await getSessionPersona();
  if (!persona) redirect("/login");

  return (
    <div>
      <p className="kicker">Trust Centre</p>
      <h1 className="mt-1 mb-1">Trust Centre</h1>
      <p className="lede mb-6">
        SOC 2 readiness, model cards, published eval reports, sub-processors
        and disclosures — measured numbers only, and no claim this product
        has not earned yet.
      </p>
      <TrustCentrePanel />
    </div>
  );
}
