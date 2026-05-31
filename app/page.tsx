"use client";

import { ChangeEvent, DragEvent, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  FileArchive,
  FileImage,
  FileText,
  FileUp,
  Loader2,
  RotateCcw,
  UploadCloud,
  X,
} from "lucide-react";

type UploadState = "idle" | "ready" | "uploading" | "complete" | "error";

const MAX_SIZE_MB = 250;
const MAX_SIZE_BYTES = MAX_SIZE_MB * 1024 * 1024;

function formatBytes(bytes: number) {
  if (bytes === 0) return "0 B";

  const units = ["B", "KB", "MB", "GB"];
  const size = Math.floor(Math.log(bytes) / Math.log(1024));
  return `${(bytes / 1024 ** size).toFixed(size === 0 ? 0 : 1)} ${units[size]}`;
}

function iconForFile(file: File | null) {
  if (!file) return FileUp;
  if (file.type.startsWith("image/")) return FileImage;
  if (file.type.includes("zip") || file.type.includes("compressed")) return FileArchive;
  if (file.type.startsWith("text/") || file.name.endsWith(".pdf")) return FileText;
  return FileUp;
}

export default function Home() {
  const inputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [status, setStatus] = useState<UploadState>("idle");
  const [progress, setProgress] = useState(0);
  const [message, setMessage] = useState("Choose a file or drop it here.");

  const FileIcon = useMemo(() => iconForFile(file), [file]);

  const chooseFile = (selectedFile: File | undefined) => {
    if (!selectedFile) return;

    setProgress(0);

    if (selectedFile.size > MAX_SIZE_BYTES) {
      setFile(null);
      setStatus("error");
      setMessage(`File is too large. Maximum upload size is ${MAX_SIZE_MB} MB.`);
      return;
    }

    setFile(selectedFile);
    setStatus("ready");
    setMessage("Ready to upload.");
  };

  const onInputChange = (event: ChangeEvent<HTMLInputElement>) => {
    chooseFile(event.target.files?.[0]);
  };

  const onDrop = (event: DragEvent<HTMLLabelElement>) => {
    event.preventDefault();
    setIsDragging(false);
    chooseFile(event.dataTransfer.files?.[0]);
  };

  const simulateUpload = () => {
    if (!file || status === "uploading") return;

    setStatus("uploading");
    setMessage("Uploading file...");
    setProgress(8);

    const interval = window.setInterval(() => {
      setProgress((current) => {
        if (current >= 100) {
          window.clearInterval(interval);
          setStatus("complete");
          setMessage("Upload complete.");
          return 100;
        }

        return Math.min(current + 12, 100);
      });
    }, 220);
  };

  const resetUpload = () => {
    setFile(null);
    setStatus("idle");
    setProgress(0);
    setMessage("Choose a file or drop it here.");
    if (inputRef.current) inputRef.current.value = "";
  };

  return (
    <main className="page-shell">
      <section className="upload-panel" aria-labelledby="upload-title">
        <div className="panel-header">
          <div>
            <p className="eyebrow">Secure intake</p>
            <h1 id="upload-title">Upload File</h1>
          </div>
          <div className={`status-pill ${status}`}>
            {status === "uploading" ? <Loader2 aria-hidden /> : <CheckCircle2 aria-hidden />}
            <span>{status === "idle" ? "Waiting" : status}</span>
          </div>
        </div>

        <label
          className={`drop-zone ${isDragging ? "dragging" : ""} ${status === "error" ? "has-error" : ""}`}
          onDragEnter={() => setIsDragging(true)}
          onDragOver={(event) => event.preventDefault()}
          onDragLeave={() => setIsDragging(false)}
          onDrop={onDrop}
        >
          <input ref={inputRef} type="file" onChange={onInputChange} />
          <span className="upload-mark">
            <UploadCloud aria-hidden />
          </span>
          <span className="drop-title">Drop your file here</span>
          <span className="drop-copy">or select a file from your computer</span>
          <span className="browse-button">Browse file</span>
        </label>

        <div className="file-row" aria-live="polite">
          <div className="file-icon">
            <FileIcon aria-hidden />
          </div>
          <div className="file-meta">
            <strong>{file ? file.name : "No file selected"}</strong>
            <span>{file ? `${formatBytes(file.size)} · ${file.type || "Unknown type"}` : message}</span>
          </div>
          {file ? (
            <button className="icon-button" type="button" onClick={resetUpload} aria-label="Remove file">
              <X aria-hidden />
            </button>
          ) : null}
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
            onClick={simulateUpload}
            disabled={!file || status === "uploading" || status === "complete"}
          >
            {status === "uploading" ? <Loader2 aria-hidden /> : <UploadCloud aria-hidden />}
            Upload
          </button>
        </div>
      </section>
    </main>
  );
}
