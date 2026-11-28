import { WidgetWorkspace } from "@/features/widget/components/widget-workspace";

// The authenticated dashboard shell can block route validation during client
// hydration; this page must render its workspace instead of being dropped by
// Next's development instant-navigation validator.
export const instant = false;

export default function WidgetPage() {
  return <WidgetWorkspace />;
}
