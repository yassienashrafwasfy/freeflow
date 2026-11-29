import { useRef, useState } from "react";
import { api, type ProjectT } from "../lib/api";
import { useLabeler } from "../lib/useLabeler";
import { BulkUpload } from "./BulkUpload";
import "./Labeler.css";

const EXPORT_FORMATS = ["coco", "yolo", "voc"] as const;

function ClassAdder({ onAdd }: { onAdd: (name: string) => Promise<boolean> }) {
  const [name, setName] = useState("");
  const add = async () => {
    if (name && (await onAdd(name))) setName("");
  };
  return (
    <div className="row">
      <input
        aria-label="new class"
        value={name}
        onChange={(e) => {
          setName(e.target.value);
        }}
      />
      <button
        type="button"
        onClick={() => {
          void add();
        }}
      >
        +
      </button>
    </div>
  );
}

export function Labeler({ project, onExit }: { project: ProjectT; onExit: () => void }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const lb = useLabeler(project, canvasRef);
  return (
    <div className="labeler">
      <div className="side">
        <button type="button" onClick={onExit}>
          ← Projects
        </button>
        <BulkUpload projectId={project.id} onAdded={lb.addImages} />
        {lb.images.map((im, i) => (
          <button
            type="button"
            key={im.id}
            className={`thumb ${i === lb.idx ? "active" : ""}`}
            onClick={() => {
              lb.goTo(i);
            }}
          >
            {im.thumbnail_url ? (
              <img className="thumb-img" src={im.thumbnail_url} alt="" loading="lazy" />
            ) : (
              <span className="thumb-blank" />
            )}
            <span className="thumb-name">{im.filename}</span>
            <span>{im.annotation_count || ""}</span>
          </button>
        ))}
      </div>
      <div className="canvas-wrap">
        <canvas
          ref={canvasRef}
          aria-label="canvas"
          onMouseDown={lb.onMouseDown}
          onMouseMove={lb.onMouseMove}
          onMouseUp={lb.onMouseUp}
          onMouseLeave={lb.onMouseUp}
        />
      </div>
      <div className="side">
        {lb.error && <p role="alert">{lb.error}</p>}
        {lb.classes.map((c, i) => (
          <button
            type="button"
            key={c.id}
            className={`cls ${lb.activeClass === c.id ? "active" : ""}`}
            style={{ borderColor: c.color }}
            onClick={() => {
              lb.selectClass(c.id);
            }}
          >
            {i + 1}. {c.name}
          </button>
        ))}
        <ClassAdder onAdd={lb.addClass} />
        <p className="hint">
          drag: draw box · 1-9: class · ←/→ or A/D: prev/next · Del: delete · Ctrl+Z / Ctrl+Shift+Z:
          undo/redo · R: repeat previous boxes · Esc: deselect. Autosaves.
        </p>
        <p>
          Export:{" "}
          {EXPORT_FORMATS.map((f) => (
            <a key={f} href={api.exportUrl(project.id, f)} style={{ marginRight: 8 }}>
              {f}
            </a>
          ))}
        </p>
      </div>
    </div>
  );
}
