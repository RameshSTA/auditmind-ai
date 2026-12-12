import { redirect } from "next/navigation";

import { getSessionPersona } from "@/server/session";
import { SecurityPanel } from "@/components/SecurityPanel";

export default async function SecuritySettingsPage() {
  const persona = await getSessionPersona();
  if (!persona) redirect("/login");

  return (
    <div>
      <p className="kicker">Preferences</p>
      <h1 className="mt-1 mb-5">Security</h1>
      <SecurityPanel />
    </div>
  );
}
