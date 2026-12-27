import React from "react";
import type { AssetRecord } from "../types/api";

interface Props {
  assets: AssetRecord[];
  onRefresh: () => void;
  onUseAsReference: (asset: AssetRecord) => void;
}

export const GalleryTab: React.FC<Props> = ({ assets, onRefresh, onUseAsReference }) => (
  <section className="card">
    <div className="row-between">
      <h2>Gallery & Uploads ({assets.length})</h2>
      <button className="btn secondary" onClick={onRefresh}>
        Refresh
      </button>
    </div>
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
              {a.kind === "image" && (
                <button className="btn-link" onClick={() => onUseAsReference(a)}>
                  Use as Ref
                </button>
              )}
            </div>
          </div>
        ))}
      </div>
    )}
  </section>
);
