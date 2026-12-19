import { useEffect, useRef, useState } from "react";

export function ViewMenu({
  onFit,
  onRelayout,
  fitLabel,
  relayoutHint,
}: {
  onFit: () => void;
  onRelayout: () => void;
  fitLabel: string;
  relayoutHint?: string;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: PointerEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", esc);
    return () => {
      window.removeEventListener("pointerdown", close);
      window.removeEventListener("keydown", esc);
    };
  }, [open]);
  const pick = (fn: () => void) => () => {
    setOpen(false);
    fn();
  };
  return (
    <div className="view-menu" ref={box}>
      <div className={`split${open ? " on" : ""}`}>
        <button className="split-main" onClick={onFit} title={`${fitLabel} (⇧1)`}>
          Fit
        </button>
        <button className="split-arrow" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-label="More view options">
          <svg viewBox="0 0 12 12" aria-hidden>
            <path d="M3 4.5l3 3 3-3" />
          </svg>
        </button>
      </div>
      {open && (
        <div className="view-pop" role="menu">
          <button role="menuitem" onClick={pick(onFit)}>
            <span>{fitLabel}</span>
            <kbd>⇧1</kbd>
          </button>
          <button role="menuitem" onClick={pick(onRelayout)}>
            <span>Re-layout</span>
            <span className="view-hint">{relayoutHint ?? "re-arrange all frames"}</span>
          </button>
        </div>
      )}
    </div>
  );
}
