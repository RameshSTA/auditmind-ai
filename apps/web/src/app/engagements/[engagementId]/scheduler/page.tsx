import { SchedulerPanel } from "@/components/SchedulerPanel";

export default async function SchedulerTab({
  params,
}: {
  params: Promise<{ engagementId: string }>;
}) {
  const { engagementId } = await params;
  return <SchedulerPanel engagementId={engagementId} />;
}
