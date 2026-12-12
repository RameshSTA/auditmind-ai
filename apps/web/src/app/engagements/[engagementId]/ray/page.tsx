import { RayPanel } from "@/components/RayPanel";

export default async function RayTab({
  params,
}: {
  params: Promise<{ engagementId: string }>;
}) {
  const { engagementId } = await params;
  return <RayPanel engagementId={engagementId} pageContext="Ray — standalone chat" />;
}
