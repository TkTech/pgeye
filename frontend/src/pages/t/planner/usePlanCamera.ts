import { useEffect, useRef, useState, type RefObject, type PointerEvent } from 'react';

interface Camera { x: number; y: number; scale: number }

export function usePlanCamera(viewport: RefObject<HTMLDivElement | null>, tree: boolean, width: number, height: number) {
  const [size, setSize] = useState({ width: 640, height: 700 });
  const [position, setPosition] = useState<Camera>();
  const drag = useRef<{ pointer: number; startX: number; startY: number; camera: Camera } | null>(null);
  const fit = Math.min(1, (size.width - 20) / width, (size.height - 20) / height);
  const initialScale = Math.max(0.45, fit);
  const centered = (scale: number): Camera => ({ scale, x: (size.width - width * scale) / 2,
    y: Math.max(12, (size.height - height * scale) / 2) });
  const camera = position ?? centered(initialScale);
  useEffect(() => {
    const el = viewport.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setSize({ width: entry.contentRect.width, height: entry.contentRect.height });
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [viewport]);
  const { x, y, scale } = camera;
  useEffect(() => {
    const el = viewport.current;
    if (!el || !tree) return;
    function wheel(event: WheelEvent) {
      event.preventDefault();
      const rect = el!.getBoundingClientRect();
      const px = event.clientX - rect.left, py = event.clientY - rect.top;
      const units = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? rect.height : 1;
      const multiplier = Math.exp(-Math.max(-450, Math.min(450, event.deltaY * units)) / 470);
      setPosition(previous => anchored(previous ?? { x, y, scale }, multiplier, px, py));
    }
    el.addEventListener('wheel', wheel, { passive: false });
    return () => el.removeEventListener('wheel', wheel);
  }, [viewport, tree, x, y, scale]);
  return {
    camera,
    fit: () => setPosition(centered(fit)), reset: () => setPosition(undefined),
    zoom: (factor: number) => setPosition(anchored(camera, factor, size.width / 2, size.height / 2)),
    start: (event: PointerEvent<HTMLDivElement>) => {
      if (!tree || event.button !== 0 || !event.isPrimary || (event.target as Element).closest('button')) return;
      drag.current = { pointer: event.pointerId, startX: event.clientX, startY: event.clientY, camera };
      event.currentTarget.setPointerCapture(event.pointerId);
      event.currentTarget.dataset.dragging = 'true';
    },
    move: (event: PointerEvent<HTMLDivElement>) => {
      const start = drag.current;
      if (start?.pointer !== event.pointerId) return;
      setPosition({ scale: start.camera.scale, x: start.camera.x + event.clientX - start.startX,
        y: start.camera.y + event.clientY - start.startY });
    },
    end: (event: PointerEvent<HTMLDivElement>) => {
      drag.current = null;
      delete event.currentTarget.dataset.dragging;
    },
  };
}

function anchored(camera: Camera, multiplier: number, px: number, py: number): Camera {
  const scale = Math.max(0.05, Math.min(4, camera.scale * multiplier));
  const factor = scale / camera.scale;
  return { scale, x: px - (px - camera.x) * factor, y: py - (py - camera.y) * factor };
}
