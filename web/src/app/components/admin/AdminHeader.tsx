"use client";

import { useSession } from "next-auth/react";
import { hasEditorAccess, hasTranscriptBetaAccess } from "@/app/utils/roles";
import Image from "next/image";
import Link from "next/link";
import { usePathname } from "next/navigation";

const navItems = [
  { href: "/admin", label: "控制台", exact: true },
  { href: "/admin/notes-to-sermon/series", label: "講稿整理" },
  { href: "/admin/wang", label: "王教授文庫" },
  { href: "/", label: "網站首頁", exact: true },
];

export const AdminHeader = ({ transcriptCutover = false }: { transcriptCutover?: boolean }) => {
  const pathname = usePathname();
  const isTranscriptEditor = /^\/admin\/(?:transcripts|transcript-beta)\/[^/]+\/?$/.test(pathname);
  const { data: session } = useSession();
  const items = (transcriptCutover ? hasEditorAccess(session?.user?.role) : hasTranscriptBetaAccess(
    session?.user?.email,
    session?.user?.role,
  ))
    ? [
        ...navItems.slice(0, 1),
        { href: transcriptCutover ? "/admin/transcripts" : "/admin/transcript-beta", label: transcriptCutover ? "逐字稿" : "逐字稿 Beta", exact: false },
        ...navItems.slice(1),
      ]
    : navItems;

  const visibleItems =
    hasEditorAccess(session?.user?.role)
      ? [
          ...items.slice(0, 1),
          { href: "/admin/media-batches", label: "批次轉錄", exact: false },
          ...items.slice(1),
        ]
      : items;

  return (
    <header
      className={`${isTranscriptEditor ? "relative lg:sticky" : "sticky"} top-0 z-40 border-b border-gray-200 bg-white/90 backdrop-blur-sm`}
    >
      <div className="container mx-auto flex min-h-14 flex-wrap items-center justify-between gap-3 px-4 py-2 sm:px-6">
        <Link href="/admin" prefetch={false} className="flex items-center gap-3">
          <Image
            src="/dhl_logo.jpg"
            alt="Dallas Holy Logos Church"
            width={140}
            height={60}
            className="h-9 w-auto"
          />
          <span className="text-sm font-semibold text-gray-700">Admin</span>
        </Link>
        <nav
          aria-label="後台主導覽"
          className="flex max-w-full items-center gap-1 overflow-x-auto text-sm font-semibold"
        >
          {visibleItems.map((item) => {
            const isWangLegacy =
              item.href === "/admin/wang" &&
              pathname.startsWith("/admin/canonical-repository");
            const isActive =
              isWangLegacy ||
              (item.exact
                ? pathname === item.href
                : pathname.startsWith(item.href));
            return (
              <Link
                key={item.href}
                href={item.href}
                prefetch={false}
                aria-current={isActive ? "page" : undefined}
                className={`whitespace-nowrap rounded-lg px-3 py-2 transition ${
                  isActive
                    ? "bg-indigo-50 text-indigo-700"
                    : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                }`}
              >
                {item.label}
              </Link>
            );
          })}
        </nav>
      </div>
    </header>
  );
};
