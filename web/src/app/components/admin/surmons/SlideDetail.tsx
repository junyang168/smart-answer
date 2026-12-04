import type { ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { remarkSlideColors } from "./slide-markdown";

/** Shared mobile/desktop detail: one source image, its text, and pending review. */
export function SlideDetail({
  imageUrl,
  markdown,
  imageOverlays,
  review,
}: {
  imageUrl: string;
  markdown?: string | null;
  imageOverlays?: ReactNode;
  review?: ReactNode;
}) {
  return (
    <div className="space-y-3" aria-label="投影片詳情">
      <a
        href={imageUrl}
        target="_blank"
        rel="noreferrer"
        title="在新分頁開啟原圖"
        className="relative block"
      >
        <img className="block h-auto w-full rounded" src={imageUrl} alt="影片中的原始投影片" />
        {imageOverlays}
      </a>
      {markdown?.trim() && (
        <div aria-label="投影片 Markdown" className="prose prose-sm max-w-none break-words rounded border bg-stone-50 p-3">
          <ReactMarkdown
            remarkPlugins={[remarkGfm, remarkSlideColors]}
            components={{ img: ({ alt }) => <span>{alt}</span>, a: ({ children }) => <span>{children}</span> }}
            skipHtml
          >
            {markdown}
          </ReactMarkdown>
        </div>
      )}
      {review}
    </div>
  );
}
