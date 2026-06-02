"use client";

import { ChangeEvent, FormEvent, useEffect, useMemo, useState } from "react";
import {
  CalendarDays,
  Camera,
  CheckCircle2,
  FileVideo,
  Lock,
  Loader2,
  LogOut,
  RotateCcw,
  Store,
  UploadCloud,
  UserPlus,
  X,
} from "lucide-react";

type UploadState = "idle" | "ready" | "uploading" | "complete" | "error";
type AuthMode = "login" | "signup";
type CameraField = "entry_cam" | "billing_cam" | "rest_all_cam";

type StoreSession = {
  id: string;
  store_name: string;
  created_at: string;
};

type AuthResponse = {
  store: StoreSession;
  message: string;
};

type CameraFiles = {
  entry_cam: File | null;
  billing_cam: File | null;
  rest_all_cam: File[];
};

const MAX_SIZE_MB = 250;
const MAX_SIZE_BYTES = MAX_SIZE_MB * 1024 * 1024;
const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const SESSION_STORAGE_KEY = "cctv_store_session";

const CAMERA_FIELDS: Array<{ key: CameraField; label: string }> = [
  { key: "entry_cam", label: "Entry cam" },
  { key: "billing_cam", label: "Billing cam" },
  { key: "rest_all_cam", label: "Rest all cam" },
];

function formatBytes(bytes: number) {
  if (bytes === 0) return "0 B";

  const units = ["B", "KB", "MB", "GB"];
  const size = Math.floor(Math.log(bytes) / Math.log(1024));
  return `${(bytes / 1024 ** size).toFixed(size === 0 ? 0 : 1)} ${units[size]}`;
}

function todayAsInputValue() {
  return new Date().toISOString().slice(0, 10);
}

function emptyCameraFiles(): CameraFiles {
  return {
    entry_cam: null,
    billing_cam: null,
    rest_all_cam: [],
  };
}

export default function Home() {
  const [cameraFiles, setCameraFiles] = useState<CameraFiles>(emptyCameraFiles);
  const [uploadDate, setUploadDate] = useState(todayAsInputValue);
  const [status, setStatus] = useState<UploadState>("idle");
  const [progress, setProgress] = useState(0);
  const [message, setMessage] = useState("Choose videos for each camera.");
  const [storeSession, setStoreSession] = useState<StoreSession | null>(null);
  const [authMode, setAuthMode] = useState<AuthMode>("login");
  const [storeName, setStoreName] = useState("");
  const [password, setPassword] = useState("");
  const [authMessage, setAuthMessage] = useState("");
  const [isAuthLoading, setIsAuthLoading] = useState(false);

  const requiresAuth = !storeSession;
  const selectedFiles = useMemo(
    () => [cameraFiles.entry_cam, cameraFiles.billing_cam, ...cameraFiles.rest_all_cam].filter(Boolean) as File[],
    [cameraFiles],
  );
  const isReady = Boolean(cameraFiles.entry_cam && cameraFiles.billing_cam && cameraFiles.rest_all_cam.length && uploadDate);

  useEffect(() => {
    const savedSession = window.localStorage.getItem(SESSION_STORAGE_KEY);

    if (!savedSession) return;

    try {
      setStoreSession(JSON.parse(savedSession) as StoreSession);
    } catch {
      window.localStorage.removeItem(SESSION_STORAGE_KEY);
    }
  }, []);

  useEffect(() => {
    if (isReady && status === "idle") {
      setStatus("ready");
      setMessage("Ready to upload all camera videos.");
    }
  }, [isReady, status]);

  const chooseCameraFile = (camera: CameraField, selectedFiles: FileList | null) => {
    if (!selectedFiles?.length) return;

    setProgress(0);

    const files = Array.from(selectedFiles);
    const oversizedFile = files.find((file) => file.size > MAX_SIZE_BYTES);

    if (oversizedFile) {
      setCameraFiles((current) => ({ ...current, [camera]: camera === "rest_all_cam" ? [] : null }));
      setStatus("error");
      setMessage(`File is too large. Maximum upload size is ${MAX_SIZE_MB} MB per video.`);
      return;
    }

    setCameraFiles((current) => ({
      ...current,
      [camera]: camera === "rest_all_cam" ? files : files[0],
    }));
    setStatus("ready");
    setMessage("Ready to upload all camera videos.");
  };

  const onFileChange = (camera: CameraField, event: ChangeEvent<HTMLInputElement>) => {
    chooseCameraFile(camera, event.target.files);
  };

  const removeCameraFile = (camera: CameraField) => {
    setCameraFiles((current) => ({ ...current, [camera]: camera === "rest_all_cam" ? [] : null }));
    setStatus("idle");
    setProgress(0);
    setMessage("Choose videos for each camera.");
  };

  const uploadVideos = async () => {
    if (!storeSession || !isReady || status === "uploading") return;

    const formData = new FormData();
    formData.append("store_id", storeSession.id);
    formData.append("upload_date", uploadDate);

    CAMERA_FIELDS.forEach((field) => {
      if (field.key === "rest_all_cam") {
        cameraFiles.rest_all_cam.forEach((video) => formData.append(field.key, video));
        return;
      }

      const video = cameraFiles[field.key];
      if (video) formData.append(field.key, video);
    });

    setStatus("uploading");
    setProgress(15);
    setMessage("Uploading videos...");

    try {
      const response = await fetch(`${API_BASE_URL}/upload`, {
        method: "POST",
        body: formData,
      });
      const data = await response.json();

      if (!response.ok) {
        setStatus("error");
        setProgress(0);
        setMessage(data.detail ?? "Upload failed.");
        return;
      }

      setStatus("complete");
      setProgress(100);
      setMessage(data.message ?? "Videos uploaded successfully.");
    } catch {
      setStatus("error");
      setProgress(0);
      setMessage("Backend is not reachable. Start FastAPI and try again.");
    }
  };

  const resetUpload = () => {
    setCameraFiles(emptyCameraFiles());
    setUploadDate(todayAsInputValue());
    setStatus("idle");
    setProgress(0);
    setMessage("Choose videos for each camera.");
  };

  const submitAuth = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setIsAuthLoading(true);
    setAuthMessage("");

    try {
      const response = await fetch(`${API_BASE_URL}/auth/${authMode}`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          store_name: storeName,
          password,
        }),
      });
      const data = await response.json();

      if (!response.ok) {
        setAuthMessage(data.detail ?? "Authentication failed.");
        return;
      }

      const authResponse = data as AuthResponse;
      setStoreSession(authResponse.store);
      window.localStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(authResponse.store));
      setStoreName("");
      setPassword("");
      setAuthMessage(authResponse.message);
    } catch {
      setAuthMessage("Backend is not reachable. Start FastAPI and try again.");
    } finally {
      setIsAuthLoading(false);
    }
  };

  const logout = () => {
    window.localStorage.removeItem(SESSION_STORAGE_KEY);
    setStoreSession(null);
    resetUpload();
    setAuthMode("login");
    setAuthMessage("");
  };

  return (
    <main className="page-shell">
      {requiresAuth ? (
        <div className="auth-overlay" role="presentation">
          <section className="auth-dialog" role="dialog" aria-modal="true" aria-labelledby="auth-title">
            <div className="auth-icon">
              {authMode === "login" ? <Lock aria-hidden /> : <UserPlus aria-hidden />}
            </div>
            <p className="eyebrow">Store access</p>
            <h2 id="auth-title">{authMode === "login" ? "Login" : "Sign up"}</h2>

            <div className="auth-tabs" aria-label="Authentication mode">
              <button
                className={authMode === "login" ? "active" : ""}
                type="button"
                onClick={() => {
                  setAuthMode("login");
                  setAuthMessage("");
                }}
              >
                Login
              </button>
              <button
                className={authMode === "signup" ? "active" : ""}
                type="button"
                onClick={() => {
                  setAuthMode("signup");
                  setAuthMessage("");
                }}
              >
                Sign up
              </button>
            </div>

            <form className="auth-form" onSubmit={submitAuth}>
              <label>
                <span>Store name</span>
                <input
                  autoComplete="username"
                  minLength={3}
                  maxLength={64}
                  name="store_name"
                  onChange={(event) => setStoreName(event.target.value)}
                  required
                  type="text"
                  value={storeName}
                />
              </label>

              <label>
                <span>{authMode === "login" ? "Password" : "New password"}</span>
                <input
                  autoComplete={authMode === "login" ? "current-password" : "new-password"}
                  minLength={8}
                  maxLength={128}
                  name="password"
                  onChange={(event) => setPassword(event.target.value)}
                  required
                  type="password"
                  value={password}
                />
              </label>

              {authMessage ? <p className="auth-message">{authMessage}</p> : null}

              <button className="primary-button auth-submit" type="submit" disabled={isAuthLoading}>
                {isAuthLoading ? (
                  <Loader2 className="spinning" aria-hidden />
                ) : authMode === "login" ? (
                  <Lock aria-hidden />
                ) : (
                  <UserPlus aria-hidden />
                )}
                {authMode === "login" ? "Login" : "Create store"}
              </button>
            </form>
          </section>
        </div>
      ) : null}

      <section className="upload-panel" aria-labelledby="upload-title">
        <div className="panel-header">
          <div>
            <p className="eyebrow">Camera intake</p>
            <h1 id="upload-title">Upload Videos</h1>
          </div>
          <div className="header-actions">
            <div className="store-pill">
              <Store aria-hidden />
              <span>{storeSession?.store_name ?? "Locked"}</span>
            </div>
            {storeSession ? (
              <button className="icon-button" type="button" onClick={logout} aria-label="Logout">
                <LogOut aria-hidden />
              </button>
            ) : null}
            <div className={`status-pill ${status}`}>
              {status === "uploading" ? <Loader2 aria-hidden /> : <CheckCircle2 aria-hidden />}
              <span>{status === "idle" ? "Waiting" : status}</span>
            </div>
          </div>
        </div>

        <div className="upload-form-grid">
          {CAMERA_FIELDS.map((field) => {
            const selectedFilesForField =
              field.key === "rest_all_cam"
                ? cameraFiles.rest_all_cam
                : cameraFiles[field.key]
                  ? [cameraFiles[field.key]]
                  : [];
            const fieldFileText = selectedFilesForField.length
              ? field.key === "rest_all_cam"
                ? `${selectedFilesForField.length} videos selected`
                : (selectedFilesForField[0]?.name ?? "Select video")
              : field.key === "rest_all_cam"
                ? "Select videos"
                : "Select video";

            return (
              <label className="camera-field" key={field.key}>
                <span className="field-label">
                  <Camera aria-hidden />
                  {field.label}
                </span>
                <input
                  accept="video/*"
                  multiple={field.key === "rest_all_cam"}
                  type="file"
                  onChange={(event) => onFileChange(field.key, event)}
                />
                <span className="field-file">
                  <FileVideo aria-hidden />
                  <span>{fieldFileText}</span>
                </span>
                {selectedFilesForField.length ? (
                  <button
                    className="remove-file"
                    type="button"
                    onClick={(event) => {
                      event.preventDefault();
                      removeCameraFile(field.key);
                    }}
                    aria-label={`Remove ${field.label} video`}
                  >
                    <X aria-hidden />
                  </button>
                ) : null}
              </label>
            );
          })}

          <label className="date-field">
            <span className="field-label">
              <CalendarDays aria-hidden />
              Date
            </span>
            <input type="date" value={uploadDate} onChange={(event) => setUploadDate(event.target.value)} required />
          </label>
        </div>

        <div className="file-row" aria-live="polite">
          <div className="file-icon">
            <FileVideo aria-hidden />
          </div>
          <div className="file-meta">
            <strong>{selectedFiles.length ? `${selectedFiles.length} videos selected` : "No videos selected"}</strong>
            <span>
              {selectedFiles.length
                ? `${formatBytes(selectedFiles.reduce((total, video) => total + video.size, 0))} total`
                : message}
            </span>
          </div>
        </div>

        <div className="progress-area">
          <div className="progress-header">
            <span>{message}</span>
            <strong>{progress}%</strong>
          </div>
          <div className="progress-track" aria-hidden>
            <span style={{ width: `${progress}%` }} />
          </div>
        </div>

        <div className="actions">
          <button className="secondary-button" type="button" onClick={resetUpload}>
            <RotateCcw aria-hidden />
            Reset
          </button>
          <button
            className="primary-button"
            type="button"
            onClick={uploadVideos}
            disabled={!storeSession || !isReady || status === "uploading"}
          >
            {status === "uploading" ? <Loader2 className="spinning" aria-hidden /> : <UploadCloud aria-hidden />}
            Upload
          </button>
        </div>
      </section>
    </main>
  );
}
