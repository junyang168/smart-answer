import { getServerSession } from "next-auth";
import { notFound, redirect } from "next/navigation";
import { getUserByEmail } from "@/app/utils/user-db";
import { hasEditorAccess } from "@/app/utils/roles";
import { authConfig } from "@/app/utils/auth";
import { reviewActor } from "@/app/utils/review-actor";
export default async function Layout({
  children,
}: {
  children: React.ReactNode;
}) {
  const session = await getServerSession(authConfig);
  const actor = reviewActor(session?.user?.email, process.env.NODE_ENV, process.env.TRANSCRIPT_REVIEW_DEV_ACTOR);
  if (!actor) redirect(`/api/auth/signin?callbackUrl=${encodeURIComponent("/admin/media-batches")}`);
  const user = await getUserByEmail(actor);
  if (!hasEditorAccess(user?.role)) notFound();
  return <>{children}</>;
}
