import { useState } from "react";
import { api, type ImageT } from "../lib/api";
import { ALLOWED_TYPES, initialStates, uploadFiles, type FileState } from "../lib/uploader";
import "./BulkUpload.css";

const LABEL: Record<FileState["status"], string> = {
  queued: "waiting",
  uploading: "uploading",
  verifying: "checking",
  ready: "added",
  duplicate: "skipped",
  failed: "failed",
};

/** Pick many images; each goes straight to object storage with its own progress and verdict. */
export function BulkUpload({
  projectId,
  onAdded,
}: {
  projectId: number;
  onAdded: (images: ImageT[]) => void;
}) {
  const [rows, setRows] = useState<FileState[]>([]);
  const [busy, setBusy] = useState(false);

  const start = async (files: File[]) => {
    setBusy(true);
    setRows(initialStates(files));
    await uploadFiles(
      projectId,
      files,
      api,
      (i, patch) => {
        setRows((all) => all.map((r, n) => (n === i ? { ...r, ...patch } : r)));
      },
      onAdded,
    );
    setBusy(false);
  };

  return (
    <div className="bulk">
      <input
        type="file"
        multiple
        accept={ALLOWED_TYPES.join(",")}
        aria-label="upload"
        disabled={busy}
        onChange={(e) => {
          const files = Array.from(e.target.files ?? []);
          e.target.value = "";
          if (files.length) void start(files);
        }}
      />
      {rows.length > 0 && (
        <ul className="bulk-list" aria-label="upload progress">
          {rows.map((r, i) => (
            <li key={i} className={`bulk-row ${r.status}`}>
              <span className="bulk-name">{r.name}</span>
              <progress max={1} value={r.progress} aria-label={`progress ${r.name}`} />
              <span className="bulk-status">{LABEL[r.status]}</span>
              {r.error && <span className="bulk-error">{r.error}</span>}
            </li>
          ))}
        </ul>
      )}
      {rows.length > 0 && !busy && (
        <button
          type="button"
          onClick={() => {
            setRows([]);
          }}
        >
          Clear list
        </button>
      )}
    </div>
  );
}
