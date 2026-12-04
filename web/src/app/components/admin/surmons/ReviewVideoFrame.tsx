"use client";

import { useEffect, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from "react";

/** One media element: changing the picture's layout never restarts its audio. */
export function ReviewVideoFrame({ enabled, closed, onClose, header, children }: {
  enabled: boolean;
  closed: boolean;
  onClose: () => void;
  header: RefObject<HTMLElement | null>;
  children: (mini: boolean) => ReactNode;
}) {
  const frame = useRef<HTMLDivElement>(null);
  const [small, setSmall] = useState(false);
  const [position, setPosition] = useState({ x: 0, y: 0 });
  const positionRef = useRef(position);
  const moved = useRef(false);
  const drag = useRef<{ id: number; x: number; y: number; startX: number; startY: number }>();

  const place = (x: number, y: number) => {
    const box = frame.current?.getBoundingClientRect();
    const viewport = window.visualViewport;
    const left = viewport?.offsetLeft ?? 0;
    const top = viewport?.offsetTop ?? 0;
    const width = viewport?.width ?? window.innerWidth;
    const height = viewport?.height ?? window.innerHeight;
    const next = {
      x: Math.max(left + 8, Math.min(x, left + width - (box?.width ?? 180) - 8)),
      y: Math.max(top + 8, Math.min(y, top + height - (box?.height ?? 135) - 8)),
    };
    positionRef.current = next;
    setPosition((old) => old.x === next.x && old.y === next.y ? old : next);
  };

  useEffect(() => {
    const query = window.matchMedia("(max-width: 1023px)");
    const update = () => setSmall(query.matches);
    update();
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  useEffect(() => {
    if (!enabled || !small || closed) return;
    const update = () => {
      if (moved.current) place(positionRef.current.x, positionRef.current.y);
      else place(window.innerWidth, (header.current?.getBoundingClientRect().bottom ?? 0) + 8);
    };
    update();
    const resize = new ResizeObserver(update);
    if (frame.current) resize.observe(frame.current);
    if (header.current) resize.observe(header.current);
    window.addEventListener("resize", update);
    window.addEventListener("scroll", update, { passive: true });
    window.visualViewport?.addEventListener("resize", update);
    window.visualViewport?.addEventListener("scroll", update);
    return () => {
      resize.disconnect();
      window.removeEventListener("resize", update);
      window.removeEventListener("scroll", update);
      window.visualViewport?.removeEventListener("resize", update);
      window.visualViewport?.removeEventListener("scroll", update);
    };
  }, [enabled, small, closed, header]);

  const mini = enabled && small;
  return (
    <div
      ref={frame}
      aria-label={enabled ? "講道小畫面" : undefined}
      className={enabled
        ? `${closed ? "hidden lg:block" : "fixed lg:relative"} left-0 top-0 z-30 w-[46vw] min-w-[150px] max-w-[240px] overflow-hidden rounded-lg border border-slate-300 bg-black shadow-lg translate-x-[var(--mini-x)] translate-y-[var(--mini-y)] lg:z-auto lg:w-full lg:min-w-0 lg:max-w-none lg:translate-x-0 lg:translate-y-0 lg:rounded-none lg:border-0 lg:shadow-none`
        : "relative"}
      style={{ "--mini-x": `${position.x}px`, "--mini-y": `${position.y}px` } as CSSProperties}
    >
      {children(mini)}
      {enabled && <div className="lg:hidden">
        <button
          type="button"
          aria-label="移動小畫面"
          title="拖動，或用方向鍵移動"
          className="absolute inset-x-9 top-0 flex h-8 touch-none cursor-move items-start justify-center pt-1.5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-400"
          onPointerDown={(event) => {
            if (event.button !== 0) return;
            event.preventDefault();
            moved.current = true;
            drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY, startX: positionRef.current.x, startY: positionRef.current.y };
            event.currentTarget.setPointerCapture(event.pointerId);
          }}
          onPointerMove={(event) => {
            const origin = drag.current;
            if (origin?.id === event.pointerId) place(origin.startX + event.clientX - origin.x, origin.startY + event.clientY - origin.y);
          }}
          onPointerUp={() => { drag.current = undefined; }}
          onPointerCancel={() => { drag.current = undefined; }}
          onLostPointerCapture={() => { drag.current = undefined; }}
          onKeyDown={(event) => {
            const steps: Record<string, [number, number]> = { ArrowLeft: [-16, 0], ArrowRight: [16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16] };
            const step = steps[event.key];
            if (!step) return;
            event.preventDefault(); moved.current = true;
            place(positionRef.current.x + step[0], positionRef.current.y + step[1]);
          }}
        ><span className="h-1 w-8 rounded bg-white/65 shadow" /></button>
        <button type="button" aria-label="關閉小畫面" title="關閉畫面，繼續聆聽" onClick={onClose}
          className="absolute right-0 top-0 flex h-9 w-9 items-center justify-center rounded-bl bg-black/30 text-2xl leading-none text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-400">×</button>
      </div>}
    </div>
  );
}
