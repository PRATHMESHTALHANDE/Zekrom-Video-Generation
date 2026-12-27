import React, { useEffect, useRef, useState } from "react";
import { api, watchJob } from "../api/client";
import type { ComputeDevice, JobSnapshot, MotionClass, ProjectManifest, StylePreset } from "../types/api";

interface Props {
  onAssembled: () => void;
}

export const StoryboardTab: React.FC<Props> = ({ onAssembled }) => {
  const [projects, setProjects] = useState<ProjectManifest[]>([]);
  const [active, setActive] = useState<ProjectManifest | null>(null);
  const [title, setTitle] = useState("");
  const [premise, setPremise] = useState("");
  const [charBible, setCharBible] = useState("");
  const [style, setStyle] = useState<StylePreset>("anime");
  const [device, setDevice] = useState<ComputeDevice>("gpu");
  const [targetDur, setTargetDur] = useState(24);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [job, setJob] = useState<JobSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const unsubRef = useRef<(() => void) | null>(null);

  const refresh = async (selectId?: string) => {
    const list = await api.listProjects();
    setProjects(list);
    if (selectId === "") {
      setActive(null);
      setSelectedIds(new Set());
      setJob(null);
      return;
    }
    if (selectId) {
      const found = list.find((p) => p.project_id === selectId) ?? null;
      if (active?.project_id !== selectId) {
        setSelectedIds(new Set());
        setJob(null);
      }
      setActive(found);
    } else if (active) {
      const found = list.find((p) => p.project_id === active.project_id) ?? null;
      setActive(found);
    }
  };

  useEffect(() => {
    refresh().catch(() => {});
    return () => unsubRef.current?.();
  }, []);

  const track = (jobId: string, projectId: string, refreshGallery = false) => {
    unsubRef.current?.();
    unsubRef.current = watchJob(
      jobId,
      (snap) => {
        setJob(snap);
        if (snap.status === "done" || snap.status === "failed" || snap.status === "paused" || snap.status === "cancelled") {
          refresh(projectId).catch(() => {});
          if (refreshGallery && snap.status === "done") onAssembled();
        }
      },
      (msg) => setError(msg)
    );
  };

  const handleCreate = async () => {
    if (!premise.trim()) return;
    setError(null);
    try {
      const res = await api.createProject({
        title: title.trim() || "Untitled Story",
        premise: premise.trim(),
        style,
        device,
        character_bible: charBible.trim(),
        target_duration_sec: targetDur,
      });
      setSelectedIds(new Set());
      setActive(res.project);
      track(res.job_id, res.project.project_id);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const handleShotPatch = async (shotId: string, patch: Record<string, unknown>) => {
    if (!active) return;
    try {
      const updated = await api.patchShot(active.project_id, shotId, patch);
      setActive(updated);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const isRunning = job && !["done", "failed", "cancelled", "paused"].includes(job.status);

  return (
    <div className="stack">
      <section className="card">
        <h2>Create Long Video / Anime Storyboard</h2>
        <p className="hint">
          Two-stage workflow: <strong>Pass 1 (Animatic)</strong> renders keyframes + Ken Burns rough cut in minutes.
          Then <strong>Pass 2 (Promote Shots)</strong> animates only chosen shots — saves hours on a 4 GB laptop.
        </p>
        <div className="row-3">
          <label className="field">
            <span>Title</span>
            <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Rainy Rooftop Duel" />
          </label>
          <label className="field">
            <span>Style</span>
            <select value={style} onChange={(e) => setStyle(e.target.value as StylePreset)}>
              <option value="anime">Anime</option>
              <option value="realistic">Realistic</option>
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
            <span>Target Duration (sec)</span>
            <input
              type="number"
              min={6}
              max={600}
              value={targetDur}
              onChange={(e) => setTargetDur(Number(e.target.value))}
            />
          </label>
        </div>
        <label className="field">
          <span>Character Bible (locked look injected into every shot)</span>
          <input
            value={charBible}
            onChange={(e) => setCharBible(e.target.value)}
            placeholder="e.g. young swordsman, silver messy hair, dark trench coat, crimson scarf"
          />
        </label>
        <label className="field">
          <span>Premise / Script</span>
          <textarea
            rows={3}
            value={premise}
            onChange={(e) => setPremise(e.target.value)}
            placeholder="Describe the story arc, mood, scenes, and ending..."
          />
        </label>
        {error && <div className="error-box">{error}</div>}
        <button className="btn primary" disabled={Boolean(isRunning) || !premise.trim()} onClick={handleCreate}>
          Plan Storyboard (Uncensored LLM)
        </button>
      </section>

      {projects.length > 0 && (
        <section className="card">
          <div className="row-between">
            <h2>Projects</h2>
            <select value={active?.project_id ?? ""} onChange={(e) => refresh(e.target.value)}>
              <option value="">Select project...</option>
              {projects.map((p) => (
                <option key={p.project_id} value={p.project_id}>
                  {p.title} ({p.shots.length} shots)
                </option>
              ))}
            </select>
          </div>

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

          {active && (
            <>
              <div className="actions">
                <button
                  className="btn primary"
                  disabled={Boolean(isRunning)}
                  onClick={async () => {
                    setError(null);
                    try {
                      const r = await api.renderAnimatic(active.project_id);
                      track(r.job_id, active.project_id, true);
                    } catch (err) {
                      setError((err as Error).message);
                    }
                  }}
                >
                  Pass 1: Render Animatic
                </button>
                <button
                  className="btn secondary"
                  disabled={Boolean(isRunning) || selectedIds.size === 0}
                  onClick={async () => {
                    setError(null);
                    try {
                      const r = await api.promoteShots(active.project_id, Array.from(selectedIds));
                      track(r.job_id, active.project_id);
                    } catch (err) {
                      setError((err as Error).message);
                    }
                  }}
                >
                  Pass 2: Animate Selected ({selectedIds.size})
                </button>
                <button
                  className="btn secondary"
                  disabled={Boolean(isRunning)}
                  onClick={async () => {
                    setError(null);
                    try {
                      const r = await api.resumeProject(active.project_id);
                      track(r.job_id, active.project_id, true);
                    } catch (err) {
                      setError((err as Error).message);
                    }
                  }}
                >
                  Resume
                </button>
                <button
                  className="btn primary"
                  disabled={Boolean(isRunning)}
                  onClick={async () => {
                    setError(null);
                    try {
                      const r = await api.assembleProject(active.project_id);
                      track(r.job_id, active.project_id, true);
                    } catch (err) {
                      setError((err as Error).message);
                    }
                  }}
                >
                  Assemble Final MP4
                </button>
                {isRunning && job && (
                  <button
                    className="btn danger"
                    onClick={async () => {
                      await api.cancelJob(job.job_id).catch(() => {});
                    }}
                  >
                    Cancel
                  </button>
                )}
              </div>

              {job?.artifact_url && job.artifact_kind === "video" && (
                <video src={job.artifact_url} controls className="media-preview wide" />
              )}

              <div className="shots-table">
                {active.shots.map((shot) => (
                  <div key={shot.shot_id} className="shot-row">
                    <input
                      type="checkbox"
                      checked={selectedIds.has(shot.shot_id)}
                      onChange={() => toggleSelect(shot.shot_id)}
                    />
                    <div className="shot-meta">
                      <strong>#{shot.shot_index + 1}</strong>
                      <span className={`badge badge-${shot.status}`} title={shot.error || shot.degraded_reason || ""}>
                        {shot.status}
                      </span>
                      <span className="hint">{shot.duration_sec}s</span>
                    </div>
                    <input
                      className="shot-action"
                      defaultValue={shot.action}
                      onBlur={(e) => {
                        if (e.target.value !== shot.action) {
                          handleShotPatch(shot.shot_id, { action: e.target.value });
                        }
                      }}
                    />
                    <select
                      value={shot.motion_class}
                      onChange={(e) => handleShotPatch(shot.shot_id, { motion_class: e.target.value as MotionClass })}
                    >
                      <option value="still_kb">still_kb (fast)</option>
                      <option value="loop_hold">loop_hold</option>
                      <option value="limited_anime">limited_anime</option>
                      <option value="hero_i2v">hero_i2v</option>
                    </select>
                  </div>
                ))}
              </div>
            </>
          )}
        </section>
      )}
    </div>
  );
};
