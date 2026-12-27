import type { AssetRecord, JobSnapshot, ProjectManifest, SystemStatus } from "../types/api";

async function reqJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, { credentials: "same-origin", ...init });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      msg = body?.detail?.message || body?.detail || msg;
    } catch {
      /* ignore */
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

export const api = {
  systemStatus: () => reqJson<SystemStatus>("/api/system/status"),
  freeMemory: () => reqJson<{ ok: boolean; vram_used_mb: number }>("/api/system/free", { method: "POST" }),
  models: () =>
    reqJson<{
      ollama_models: string[];
      checkpoints: string[];
      motion_modules: string[];
      defaults: Record<string, string>;
    }>("/api/models"),
  uploadFile: async (file: File): Promise<AssetRecord> => {
    const fd = new FormData();
    fd.append("file", file);
    return reqJson<AssetRecord>("/api/upload", { method: "POST", body: fd });
  },
  listAssets: () => reqJson<AssetRecord[]>("/api/assets"),
  deleteAsset: (source: "upload" | "output" | "project", filename: string) =>
    reqJson<{ deleted: boolean }>(`/api/assets/${encodeURIComponent(source)}/${encodeURIComponent(filename)}`, {
      method: "DELETE",
    }),
  generate: (payload: Record<string, unknown>) =>
    reqJson<{ job_id: string; status: string }>("/api/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  cancelJob: (jobId: string) => reqJson<{ cancelled: boolean }>(`/api/jobs/${jobId}/cancel`, { method: "POST" }),
  listProjects: () => reqJson<ProjectManifest[]>("/api/projects"),
  getProject: (id: string) => reqJson<ProjectManifest>(`/api/projects/${id}`),
  createProject: (payload: Record<string, unknown>) =>
    reqJson<{ job_id: string; project: ProjectManifest }>("/api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  patchShot: (projectId: string, shotId: string, payload: Record<string, unknown>) =>
    reqJson<ProjectManifest>(`/api/projects/${projectId}/shots/${shotId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  renderAnimatic: (projectId: string) =>
    reqJson<{ job_id: string }>(`/api/projects/${projectId}/render-animatic`, { method: "POST" }),
  promoteShots: (projectId: string, shotIds: string[], promoteAll = false) =>
    reqJson<{ job_id: string }>(`/api/projects/${projectId}/promote-shots`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ shot_ids: shotIds, promote_all_non_still: promoteAll }),
    }),
  resumeProject: (projectId: string) =>
    reqJson<{ job_id: string }>(`/api/projects/${projectId}/resume`, { method: "POST" }),
  assembleProject: (projectId: string) =>
    reqJson<{ job_id: string }>(`/api/projects/${projectId}/assemble`, { method: "POST" }),
};

export function watchJob(
  jobId: string,
  onUpdate: (snap: JobSnapshot) => void,
  onDisconnect?: (reason: string) => void
): () => void {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  let terminal = false;
  let manualClose = false;
  const ws = new WebSocket(`${proto}://${location.host}/ws/jobs/${jobId}`);
  ws.onmessage = (ev) => {
    try {
      const data = JSON.parse(ev.data);
      if (data.type === "snapshot" || data.type === "update") {
        const snap = data as JobSnapshot;
        if (["done", "failed", "cancelled", "paused"].includes(snap.status)) {
          terminal = true;
        }
        onUpdate(snap);
      }
    } catch {
      /* ignore */
    }
  };
  ws.onerror = () => {
    if (!terminal && !manualClose) onDisconnect?.("WebSocket connection error.");
  };
  ws.onclose = () => {
    if (!terminal && !manualClose) onDisconnect?.("Live connection closed before job finished.");
  };
  return () => {
    manualClose = true;
    ws.close();
  };
}
