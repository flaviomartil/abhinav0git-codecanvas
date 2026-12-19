import { useEffect, useRef, useState } from "react";
import type { XY } from "./types";

export type LayoutProfile = {
  name: string;
  version?: number;
  mode?: string;
  frames: Record<string, XY>;
  default?: boolean;
};

export function ProfilesMenu({
  profiles,
  active,
  onApply,
  onSaveAs,
  onRename,
  onDelete,
  onSetDefault,
  onClearDefault,
}: {
  profiles: LayoutProfile[];
  active: string | null;
  onApply: (name: string) => void;
  onSaveAs: (name: string) => void;
  onRename: (oldName: string, newName: string) => void;
  onDelete: (name: string) => void;
  onSetDefault: (name: string) => void;
  onClearDefault: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [confirming, setConfirming] = useState<string | null>(null);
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

  const saveAs = () => {
    const name = draft.trim();
    if (!name) return;
    onSaveAs(name);
    setDraft("");
    setOpen(false);
  };
  const commitRename = () => {
    const next = renameDraft.trim();
    if (renaming && next && next !== renaming) onRename(renaming, next);
    setRenaming(null);
  };
  const label = active ?? profiles.find((p) => p.default)?.name ?? null;

  return (
    <div className="profiles" ref={box}>
      <button
        className={`btn${open ? " on" : ""}`}
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        title="Saved frame layouts (.codecanvas/profiles)"
      >
        Layout{label ? `: ${label}` : ""}
      </button>
      {open && (
        <div className="profiles-menu" role="dialog" aria-label="Layout profiles">
          <form
            className="profiles-save"
            onSubmit={(e) => {
              e.preventDefault();
              saveAs();
            }}
          >
            <input
              aria-label="Save layout as"
              placeholder="Save layout as…"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
            />
            <button className="btn" type="submit" disabled={!draft.trim()}>
              Save
            </button>
          </form>
          <div className="profiles-scroll">
            {profiles.length === 0 && <p className="profiles-empty">No saved layouts yet. Arrange the frames, then save this layout.</p>}
            {profiles.map((p) => (
              <div key={p.name}>
                {renaming === p.name ? (
                  <form
                    className="profiles-rename"
                    onSubmit={(e) => {
                      e.preventDefault();
                      commitRename();
                    }}
                  >
                    <input
                      autoFocus
                      aria-label={`Rename ${p.name}`}
                      value={renameDraft}
                      onChange={(e) => setRenameDraft(e.target.value)}
                      onKeyDown={(e) => e.key === "Escape" && setRenaming(null)}
                    />
                    <button className="btn" type="submit" disabled={!renameDraft.trim() || renameDraft.trim() === p.name}>
                      Rename
                    </button>
                    <button className="btn" type="button" onClick={() => setRenaming(null)}>
                      Cancel
                    </button>
                  </form>
                ) : (
                  <div className="profiles-item">
                    <button
                      className="profiles-main"
                      onClick={() => {
                        onApply(p.name);
                        setOpen(false);
                      }}
                      title={`Switch to layout ${p.name}`}
                    >
                      <span className="profiles-name">
                        {p.name}
                        {active === p.name && <span className="profiles-badge">current</span>}
                        {p.default && <span className="profiles-badge">default</span>}
                      </span>
                      <span className="profiles-meta">{Object.keys(p.frames ?? {}).length} frames</span>
                    </button>
                    <span className="profiles-actions">
                      <button
                        onClick={() => {
                          setRenaming(p.name);
                          setRenameDraft(p.name);
                          setConfirming(null);
                        }}
                        title={`Rename ${p.name}`}
                      >
                        Rename
                      </button>
                      {p.default ? (
                        <button onClick={onClearDefault} title="Re-layout will use the generated layout again">
                          Clear default
                        </button>
                      ) : (
                        <button onClick={() => onSetDefault(p.name)} title="Re-layout restores this layout">
                          Set default
                        </button>
                      )}
                      {confirming === p.name ? (
                        <button className="profiles-del confirm" onClick={() => { onDelete(p.name); setConfirming(null); }}>
                          Delete
                        </button>
                      ) : (
                        <button className="profiles-del" onClick={() => setConfirming(p.name)} aria-label={`Delete layout ${p.name}`} title="Delete">
                          ×
                        </button>
                      )}
                    </span>
                  </div>
                )}
              </div>
            ))}
          </div>
          <p className="profiles-hint">Re-layout restores the default layout, or the generated one when there is none.</p>
        </div>
      )}
    </div>
  );
}
