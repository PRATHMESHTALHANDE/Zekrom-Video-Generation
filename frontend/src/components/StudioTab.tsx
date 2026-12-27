import React, { useEffect, useRef, useState } from "react";
import { api, watchJob } from "../api/client";
import type { AssetRecord, ComputeDevice, GenerationMode, JobSnapshot, StylePreset } from "../types/api";

interface Props {
  ollamaModels: string[];
  checkpoints: string[];
  defaultLlm: string;
  refAsset: AssetRecord | null;
  onSelectRef: (asset: AssetRecord | null) => void;
  onGenerated: () => void;
}

export const StudioTab: React.FC<Props> = ({ ollamaModels, checkpoints, defaultLlm, refAsset, onSelectRef, onGenerated }) => {
  const [prompt, setPrompt] = useState("");
  const [mode, setMode] = useState<GenerationMode>("auto");
  const [style, setStyle] = useState<StylePreset>("anime");
  const [device, setDevice] = useState<ComputeDevice>("gpu");
  const [modelKey, setModelKey] = useState("");
  const [llmModel, setLlmModel] = useState(defaultLlm);
  const [llmTouched, setLlmTouched] = useState(false);

  useEffect(() => {
    if (!llmTouched && defaultLlm) setLlmModel(defaultLlm);
  }, [defaultLlm, llmTouched]);

  useEffect(() => () => unsubRef.current?.(), []);
  const [enhance, setEnhance] = useState(true);
  const [rawOverride, setRawOverride] = useState(false);
  const [manualDesc, setManualDesc] = useState("");
  const [width, setWidth] = useState(512);
  const [height, setHeight] = useState(512);
  const [duration, setDuration] = useState(2.0);
  const [denoise, setDenoise] = useState(0.65);
  const [job, setJob] = useState<JobSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const unsubRef = useRef<(() => void) | null>(null);

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setError(null);
    try {
      const asset = await api.uploadFile(file);
      onSelectRef(asset);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const handleGenerate = async () => {
    if (!prompt.trim()) return;
    setError(null);
    unsubRef.current?.();
    try {
      const effectiveMode = mode === "auto" ? (refAsset ? "i2i" : "t2i") : mode;
      const res = await api.generate({
        mode: effectiveMode,
        prompt: prompt.trim(),
        style,
        device,
        model_key: modelKey || null,
        enhance_prompt: enhance,
        raw_prompt_override: rawOverride,
        input_image_id: refAsset?.asset_id ?? null,
        manual_image_description: manualDesc.trim() || null,
        width,
        height,
        duration_sec: duration,
        denoise,
        llm_model: llmModel || undefined,
      });
      unsubRef.current = watchJob(
        res.job_id,
        (snap) => {
          setJob(snap);
          if (snap.status === "done") onGenerated();
        },
        (msg) => setError(msg)
      );
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const handleCancel = async () => {
    if (job?.job_id) await api.cancelJob(job.job_id);
  };

  const isRunning = job && !["done", "failed", "cancelled", "paused"].includes(job.status);

  return (
    <div className="panel-grid">
      <section className="card">
        <h2>Generate Image or Short Clip</h2>
        <p className="hint">
          4 GB VRAM laptop mode: SD 1.5 images (~10–25s) and AnimateDiff clips (~1–3 min).
          Ollama unloads before ComfyUI renders so VRAM never collides.
        </p>

        <label className="field">
          <span>Prompt</span>
          <textarea
            rows={4}
            placeholder="Describe any anime or realistic scene, character, lighting, action..."
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
          />
        </label>

        <div className="row-3">
          <label className="field">
            <span>Mode</span>
            <select value={mode} onChange={(e) => setMode(e.target.value as GenerationMode)}>
              <option value="auto">Auto (T2I / I2I)</option>
              <option value="t2i">Text → Image</option>
              <option value="i2i">Image → Image</option>
              <option value="t2v">Text → Video (2–3s)</option>
              <option value="i2v">Image → Video (2–3s)</option>
            </select>
          </label>
          <label className="field">
            <span>Style</span>
            <select value={style} onChange={(e) => setStyle(e.target.value as StylePreset)}>
              <option value="anime">Anime (Counterfeit V3)</option>
              <option value="realistic">Realistic (Vision V6)</option>
            </select>
          </label>
          <label className="field">
            <span>Device</span>
            <select value={device} onChange={(e) => setDevice(e.target.value as ComputeDevice)}>
              <option value="gpu">GPU (RTX 3050 4 GB)</option>
              <option value="cpu">CPU (System RAM)</option>
            </select>
          </label>
          <label className="field">
            <span>Checkpoint (Auto or Any)</span>
            <select value={modelKey} onChange={(e) => setModelKey(e.target.value)}>
              <option value="">Auto by Style</option>
              {checkpoints.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Uncensored LLM</span>
            <select
              value={llmModel}
              onChange={(e) => {
                setLlmTouched(true);
                setLlmModel(e.target.value);
              }}
            >
              <option value={defaultLlm}>{defaultLlm} (default)</option>
              {ollamaModels
                .filter((m) => m !== defaultLlm)
                .map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
            </select>
          </label>
        </div>

        <div className="row-3">
          <label className="field">
            <span>Width</span>
            <select value={width} onChange={(e) => setWidth(Number(e.target.value))}>
              <option value={512}>512 px</option>
              <option value={384}>384 px</option>
              <option value={640}>640 px</option>
            </select>
          </label>
          <label className="field">
            <span>Height</span>
            <select value={height} onChange={(e) => setHeight(Number(e.target.value))}>
              <option value={512}>512 px</option>
              <option value={320}>320 px (wide video)</option>
              <option value={768}>768 px (portrait)</option>
            </select>
          </label>
          <label className="field">
            <span>Clip Length / Denoise</span>
            <div className="inline-inputs">
              <input
                type="number"
                min={1}
                max={3}
                step={0.5}
                value={duration}
                onChange={(e) => setDuration(Number(e.target.value))}
                title="Duration seconds (video)"
              />
              <input
                type="number"
                min={0.2}
                max={1}
                step={0.05}
                value={denoise}
                onChange={(e) => setDenoise(Number(e.target.value))}
                title="Denoise strength (I2I/I2V)"
              />
            </div>
          </label>
        </div>

        <div className="checks">
          <label>
            <input type="checkbox" checked={enhance} onChange={(e) => setEnhance(e.target.checked)} disabled={rawOverride} />
            Enhance with uncensored Ollama LLM
          </label>
          <label>
            <input type="checkbox" checked={rawOverride} onChange={(e) => setRawOverride(e.target.checked)} />
            Raw prompt override (exact tags)
          </label>
        </div>

        <div className="upload-box">
          <label className="btn secondary">
            Upload Sample Image (optional)
            <input type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={handleUpload} />
          </label>
          {refAsset && (
            <div className="ref-chip">
              <span>{refAsset.filename}</span>
              <button className="btn-link" onClick={() => onSelectRef(null)}>
                Remove
              </button>
            </div>
          )}
        </div>

        {refAsset && (
          <label className="field">
            <span>Manual image description (optional bypass if standard VLM declines)</span>
            <input
              type="text"
              placeholder="Leave blank to analyze automatically with qwen3-vl:4b"
              value={manualDesc}
              onChange={(e) => setManualDesc(e.target.value)}
            />
          </label>
        )}

        {error && <div className="error-box">{error}</div>}

        <div className="actions">
          <button className="btn primary" onClick={handleGenerate} disabled={Boolean(isRunning) || !prompt.trim()}>
            {isRunning ? "Rendering..." : "Generate"}
          </button>
          {isRunning && (
            <button className="btn danger" onClick={handleCancel}>
              Cancel
            </button>
          )}
        </div>
      </section>

      <section className="card preview-card">
        <h2>Preview</h2>
        {job && (
          <div className="progress-wrap">
            <div className="progress-meta">
              <span>{job.phase}</span>
              <span>{Math.round(job.progress * 100)}%</span>
            </div>
            <div className="progress-bar">
              <div className="progress-fill" style={{ width: `${Math.round(job.progress * 100)}%` }} />
            </div>
            <p className="hint">{job.message || job.error}</p>
          </div>
        )}
        {job?.artifact_url ? (
          job.artifact_kind === "video" ? (
            <video src={job.artifact_url} controls autoPlay loop className="media-preview" />
          ) : (
            <img src={job.artifact_url} alt="Generated output" className="media-preview" />
          )
        ) : (
          <div className="empty-preview">Output will appear here.</div>
        )}
      </section>
    </div>
  );
};
