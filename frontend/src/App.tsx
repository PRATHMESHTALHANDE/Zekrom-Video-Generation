import React, { useEffect, useState } from "react";
import { api } from "./api/client";
import type { AssetRecord, SystemStatus } from "./types/api";
import { GalleryTab } from "./components/GalleryTab";
import { StoryboardTab } from "./components/StoryboardTab";
import { StudioTab } from "./components/StudioTab";

type Tab = "studio" | "storyboard" | "gallery";

export const App: React.FC = () => {
  const [tab, setTab] = useState<Tab>("studio");
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [ollamaModels, setOllamaModels] = useState<string[]>([]);
  const [checkpoints, setCheckpoints] = useState<string[]>([]);
  const [defaultLlm, setDefaultLlm] = useState("huihui_ai/qwen3-abliterated:4b");
  const [assets, setAssets] = useState<AssetRecord[]>([]);
  const [refAsset, setRefAsset] = useState<AssetRecord | null>(null);

  const loadStatus = async () => {
    try {
      const s = await api.systemStatus();
      setStatus(s);
    } catch {
      /* backend offline */
    }
  };

  const loadModels = async () => {
    try {
      const m = await api.models();
      setOllamaModels(m.ollama_models);
      setCheckpoints(m.checkpoints);
      if (m.defaults?.llm_model) setDefaultLlm(m.defaults.llm_model);
    } catch {
      /* ignore */
    }
  };

  const loadAssets = async () => {
    try {
      setAssets(await api.listAssets());
    } catch {
      /* ignore */
    }
  };

  useEffect(() => {
    loadStatus();
    loadModels();
    loadAssets();
    const timer = window.setInterval(loadStatus, 6000);
    return () => window.clearInterval(timer);
  }, []);

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <span className="logo">Z</span>
          <div>
            <h1>Zekrom Studio</h1>
            <small>Local 4 GB VRAM Image & Video Orchestrator</small>
          </div>
        </div>
        <nav className="tabs">
          <button className={tab === "studio" ? "active" : ""} onClick={() => setTab("studio")}>
            Studio
          </button>
          <button className={tab === "storyboard" ? "active" : ""} onClick={() => setTab("storyboard")}>
            Storyboard
          </button>
          <button
            className={tab === "gallery" ? "active" : ""}
            onClick={() => {
              setTab("gallery");
              loadAssets();
            }}
          >
            Gallery
          </button>
        </nav>
        <div className="sys-strip">
          {status ? (
            <>
              <span>
                VRAM {status.vram_used_mb}/{status.vram_total_mb} MB
              </span>
              <span>RAM Free {status.ram_avail_gb} GB</span>
              <span>{status.active_gpu_owner ? `Busy: ${status.active_gpu_owner}` : "GPU Idle"}</span>
              <button
                className="btn secondary tiny"
                onClick={async () => {
                  await api.freeMemory();
                  loadStatus();
                }}
              >
                Free VRAM
              </button>
            </>
          ) : (
            <span>Connecting...</span>
          )}
        </div>
      </header>

      {status && status.warnings.length > 0 && (
        <div className="warn-bar">{status.warnings.join(" • ")}</div>
      )}

      <main className="content">
        {tab === "studio" && (
          <StudioTab
            ollamaModels={ollamaModels}
            checkpoints={checkpoints}
            defaultLlm={defaultLlm}
            refAsset={refAsset}
            onSelectRef={setRefAsset}
            onGenerated={loadAssets}
          />
        )}
        {tab === "storyboard" && <StoryboardTab onAssembled={loadAssets} />}
        {tab === "gallery" && (
          <GalleryTab
            assets={assets}
            onRefresh={loadAssets}
            onUseAsReference={(asset) => {
              setRefAsset(asset);
              setTab("studio");
            }}
            onDeleted={(asset) => {
              if (refAsset?.asset_id === asset.asset_id) setRefAsset(null);
            }}
          />
        )}
      </main>
    </div>
  );
};
