import { PbcPanel } from "@/components/PbcPanel";

export default async function PbcTab({
  params,
}: {
  params: Promise<{ engagementId: string }>;
}) {
  const { engagementId } = await params;
  return <PbcPanel engagementId={engagementId} />;
}
