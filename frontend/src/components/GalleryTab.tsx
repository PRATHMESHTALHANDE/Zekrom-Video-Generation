import React, { useState } from "react";
import { api } from "../api/client";
import type { AssetRecord } from "../types/api";

interface Props {
  assets: AssetRecord[];
  onRefresh: () => void;
  onUseAsReference: (asset: AssetRecord) => void;
  onDeleted?: (asset: AssetRecord) => void;
}

export const GalleryTab: React.FC<Props> = ({ assets, onRefresh, onUseAsReference, onDeleted }) => {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handleDelete = async (asset: AssetRecord) => {
    if (!window.confirm(`Delete "${asset.filename}" permanently from disk?`)) return;
    setError(null);
    setBusyId(asset.asset_id);
    try {
      await api.deleteAsset(asset.source, asset.filename);
      onDeleted?.(asset);
      onRefresh();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <section className="card">
      <div className="row-between">
        <h2>Gallery & Uploads ({assets.length})</h2>
        <button className="btn secondary" onClick={onRefresh}>
          Refresh
        </button>
      </div>
      {error && <div className="error-box">{error}</div>}
      {assets.length === 0 ? (
        <p className="hint">No outputs yet. Generate an image, clip, or storyboard animatic first.</p>
      ) : (
        <div className="gallery-grid">
          {assets.map((a) => (
            <div key={a.asset_id} className="gallery-item">
              {a.kind === "video" ? (
                <video src={a.url} controls preload="metadata" />
              ) : (
                <img src={a.url} alt={a.filename} loading="lazy" />
              )}
              <div className="gallery-foot">
                <span className="ellipsis" title={a.filename}>
                  {a.filename}
                </span>
                <div style={{ display: "flex", gap: "8px", flexShrink: 0 }}>
                  {a.kind === "image" && (
                    <button className="btn-link" onClick={() => onUseAsReference(a)}>
                      Use as Ref
                    </button>
                  )}
                  <button
                    className="btn-link"
                    style={{ color: "var(--danger)" }}
                    disabled={busyId === a.asset_id}
                    onClick={() => handleDelete(a)}
                  >
                    {busyId === a.asset_id ? "..." : "Delete"}
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
};
