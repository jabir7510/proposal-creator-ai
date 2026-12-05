import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router";

import { GUIDE, type GuideKey } from "./content";

/** The "i" button: explains what to do on this screen. Non-modal; Escape or outside click closes. */
export function InfoButton({ guideKey }: { guideKey: GuideKey }) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const wrapper = useRef<HTMLSpanElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const entry = GUIDE[guideKey];

  useEffect(() => {
    if (!open) return;
    panel.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        button.current?.focus();
      }
    };
    const onClick = (e: MouseEvent) => {
      if (!wrapper.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onClick);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onClick);
    };
  }, [open]);

  return (
    <span className="guide-info" ref={wrapper}>
      <button
        ref={button}
        type="button"
        className="guide-i"
        aria-label={`About this screen: ${entry.title}`}
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((v) => !v)}
      >
        i
      </button>
      {open && (
        <div
          ref={panel}
          id={panelId}
          className="guide-panel"
          role="dialog"
          aria-label={entry.title}
          tabIndex={-1}
        >
          <GuideBody guideKey={guideKey} />
          <p className="guide-foot">
            <Link to="/guide" onClick={() => setOpen(false)}>
              See the whole workflow
            </Link>
            <button type="button" className="link" onClick={() => setOpen(false)}>
              Close
            </button>
          </p>
        </div>
      )}
    </span>
  );
}

export function GuideBody({ guideKey, heading = true }: { guideKey: GuideKey; heading?: boolean }) {
  const e = GUIDE[guideKey];
  return (
    <>
      {heading && <h3>{e.title}</h3>}
      <p>{e.purpose}</p>
      <p className="guide-label">What you do</p>
      <ol>
        {e.steps.map((s) => (
          <li key={s}>{s}</li>
        ))}
      </ol>
      <p className="guide-label">Who</p>
      <p>{e.who}</p>
      {e.safety && (
        <p className="guide-safety">
          <strong>Safeguard:</strong> {e.safety}
        </p>
      )}
      {e.next && (
        <p className="guide-next">
          <strong>Next:</strong> {e.next}
        </p>
      )}
    </>
  );
}
