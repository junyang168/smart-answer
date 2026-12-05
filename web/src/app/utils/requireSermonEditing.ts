import { redirect } from "next/navigation";
import { getSessionWithDevFallback } from "./auth";
import { canUseSermonEditing } from "./roles";

export async function requireSermonEditing() {
  const session = await getSessionWithDevFallback();
  if (!canUseSermonEditing(session?.user?.role)) redirect("/resources/wang-repository");
}
