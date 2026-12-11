"""ZIP files for MessyDesk.

unzip  (user task) extracts the files of a ZIP as new files of the desk. In disk mode the ZIP is
       read from message.file.path and the files are written to MessyDesk's data/<db>/tmp; over
       HTTP the ZIP is the `content` upload and the files are served from /files.
zip    (internal) packs the files of a set into data/<db>/tmp/<zip_output_name> for a set
       download; MessyDesk serves the file when it appears. Disk mode only.

See md_storage.py for the storage modes and md_service.py for /config, /help and /health.
"""
import json
import logging
import os
import shutil
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

import md_service
import md_storage

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper())
logger = logging.getLogger("md-zip-fs")

OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", "./output")).resolve()
COPY_CHUNK_SIZE = int(os.getenv("COPY_CHUNK_SIZE", str(1024 * 1024)))
# Limits against ZIP bombs: files and bytes after extraction, and the compression ratio.
MAX_FILES = int(os.getenv("ZIP_MAX_FILES", "20000"))
MAX_TOTAL_BYTES = int(os.getenv("ZIP_MAX_TOTAL_BYTES", str(20 * 1024 ** 3)))
MAX_RATIO = float(os.getenv("ZIP_MAX_RATIO", "200"))
OUTPUT_MAX_AGE_SECONDS = int(os.getenv("OUTPUT_MAX_AGE_SECONDS", str(24 * 3600)))

@asynccontextmanager
async def lifespan(_app: FastAPI):
    if md_storage.configured_md_root() is None:
        raise RuntimeError("MD-zip_fs requires MD_PATH pointing to the MessyDesk root containing the shared data/ directory.")
    log_event("info", "service_start", storage=md_storage.describe_mode())
    yield


app = FastAPI(title="MD-zip_fs", description="ZIP files for MessyDesk", lifespan=lifespan)


def log_event(level: str, event: str, **fields):
    getattr(logger, level, logger.info)(json.dumps({"event": event, **fields}, default=str))


# ---- unzip --------------------------------------------------------------------------------


def parse_extensions(value: Any) -> Optional[set]:
    """allowed_extensions: "pdf, txt" or ["pdf", "txt"]; None (everything) when empty."""
    if isinstance(value, str):
        raw = value.strip()
        if raw.startswith("[") and raw.endswith("]"):
            try:
                value = json.loads(raw)
            except json.JSONDecodeError:
                value = raw
        if isinstance(value, str):
            value = value.replace(";", ",").replace(" ", ",").split(",")
    if not isinstance(value, list):
        return None
    found = {str(v).strip().lower().lstrip(".") for v in value if str(v).strip().strip(".")}
    return found or None


def entry_name(info: zipfile.ZipInfo) -> str:
    """The entry's file name. ZIPs made on Windows store names in the old DOS code page (cp437)
    unless they set the UTF-8 flag; names that are really UTF-8 are recovered (ä, ö, å)."""
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return name


def is_junk(name: str) -> bool:
    """macOS resource forks and folders, and hidden files, are not files of the desk."""
    parts = name.replace("\\", "/").split("/")
    return any(p == "__MACOSX" for p in parts) or os.path.basename(name).startswith(".") or os.path.basename(name) in ("Thumbs.db", "desktop.ini")


def file_type(name: str) -> str:
    ext = os.path.splitext(name)[1].lower().lstrip(".")
    if ext in {"jpg", "jpeg", "png", "gif", "webp", "bmp", "tif", "tiff"}:
        return "image"
    if ext in {"json", "csv", "pdf", "zip"}:
        return ext
    return "text"


def select_entries(archive: zipfile.ZipFile, allowed: Optional[set]) -> List[tuple]:
    """(entry, name) of the files to extract, after the junk, the extension filter and the limits."""
    chosen = []
    for info in archive.infolist():
        if info.is_dir():
            continue
        name = entry_name(info)
        base = os.path.basename(name.replace("\\", "/"))
        if not base or is_junk(name):
            continue
        if allowed is not None and os.path.splitext(base)[1].lower().lstrip(".") not in allowed:
            continue
        chosen.append((info, base))
    if len(chosen) > MAX_FILES:
        raise HTTPException(413, f"The ZIP has {len(chosen)} files; at most {MAX_FILES} are extracted")
    total = sum(info.file_size for info, _ in chosen)
    if total > MAX_TOTAL_BYTES:
        raise HTTPException(413, f"The ZIP expands to {total} bytes; the limit is {MAX_TOTAL_BYTES}")
    for info, base in chosen:
        # small files can compress very well (blank text); only large ones are checked
        if info.file_size > 10 * 1024 ** 2 and info.compress_size and info.file_size / info.compress_size > MAX_RATIO:
            raise HTTPException(413, f"{base} is compressed {info.file_size // info.compress_size}:1, which looks like a ZIP bomb")
    return chosen


def extract(zip_path: Path, target_dir: Path, allowed: Optional[set]) -> List[Dict[str, Any]]:
    """Extracts into target_dir under unique names; on failure nothing is left behind."""
    written: List[Path] = []
    outputs = []
    try:
        with zipfile.ZipFile(zip_path) as archive:
            chosen = select_entries(archive, allowed)
            if not chosen:
                raise HTTPException(404, "No files to extract" + (f" with the extensions {', '.join(sorted(allowed))}" if allowed else ""))
            for info, base in chosen:
                target = target_dir / f"zipfs_{uuid.uuid4().hex}_{base}"
                written.append(target)
                with archive.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=COPY_CHUNK_SIZE)
                ext = os.path.splitext(base)[1].lower().lstrip(".")
                outputs.append({"path": target.name, "label": base, "type": file_type(base), "extension": ext or "bin"})
    except zipfile.BadZipFile:
        for path in written:
            path.unlink(missing_ok=True)
        raise HTTPException(400, "Invalid or corrupted ZIP file")
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        raise
    return outputs


# ---- zip (set download) -------------------------------------------------------------------


def safe_zip_name(name: Any) -> str:
    base = os.path.basename(str(name or "")).strip()
    if not base:
        base = f"set_{uuid.uuid4().hex}.zip"
    return base if base.lower().endswith(".zip") else base + ".zip"


def unique_arcname(name: str, used: set) -> str:
    """Two files of a set can have the same label; the second becomes name (2).ext."""
    if name not in used:
        used.add(name)
        return name
    stem, ext = os.path.splitext(name)
    n = 2
    while f"{stem} ({n}){ext}" in used:
        n += 1
    used.add(f"{stem} ({n}){ext}")
    return f"{stem} ({n}){ext}"


def create_set_zip(message: Dict[str, Any]) -> Dict[str, Any]:
    set_files = message.get("set_files")
    if not isinstance(set_files, list) or not set_files:
        raise HTTPException(400, "Missing required field: set_files")
    lineage = message.get("readme_markdown")
    if lineage is not None and (not isinstance(lineage, str) or not lineage.strip()):
        raise HTTPException(400, "Invalid readme_markdown")
    db_name = str(message.get("db_name") or os.getenv("DB_NAME", "messydesk"))
    if "/" in db_name or db_name.startswith("."):
        raise HTTPException(400, "Invalid db_name")
    tmp_dir = md_storage.MD_ROOT / "data" / db_name / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    name = safe_zip_name(message.get("zip_output_name"))
    final_path = tmp_dir / name
    partial_path = tmp_dir / (name + ".part")

    readme_name = "README.md"
    zipped, skipped, used = 0, 0, {readme_name}
    try:
        with zipfile.ZipFile(partial_path, "w", compression=zipfile.ZIP_STORED) as archive:
            for entry in set_files:
                try:
                    source = md_storage.resolve_input_path(entry.get("path") if isinstance(entry, dict) else None)
                except md_storage.StorageError:
                    skipped += 1
                    continue
                filename = os.path.basename(str(entry.get("original_filename") or entry.get("label") or source.name))
                arcname = unique_arcname(readme_name if filename.lower() == readme_name.lower() else filename, used)
                archive.write(source, arcname=arcname)
                zipped += 1
            if not zipped:
                raise HTTPException(404, "No files of the set were found")
            readme = [
                (lineage or "# MessyDesk set\n\nProcessing history was not supplied for this export.").rstrip(),
                "", "## About this export", "",
                f"Exported on {time.strftime('%Y-%m-%d at %H:%M UTC', time.gmtime())}. "
                f"Files included: {zipped}." + (f" Files not found: {skipped}." if skipped else ""),
            ]
            archive.writestr(readme_name, "\n".join(readme) + "\n")
        # MessyDesk serves the ZIP as soon as it exists, so it appears only when complete
        os.replace(partial_path, final_path)
    finally:
        partial_path.unlink(missing_ok=True)
    return {"zip_output_name": name, "zipped_files": zipped, "skipped_files": skipped}


# ---- routes -------------------------------------------------------------------------------


def sweep_stale_outputs() -> None:
    """HTTP-mode outputs nobody downloaded (a failed consumer job leaves them behind)."""
    limit = time.time() - OUTPUT_MAX_AGE_SECONDS
    for entry in OUTPUT_DIR.iterdir() if OUTPUT_DIR.is_dir() else []:
        try:
            if entry.is_dir() and entry.stat().st_mtime < limit:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            pass


@app.get("/")
async def root():
    return {"message": "zip API for MessyDesk"}


@app.post("/process")
async def process_files(message: UploadFile = File(...), content: Optional[UploadFile] = File(None)):
    started = time.time()
    try:
        msg = json.loads((await message.read()).decode("utf-8"))
        if isinstance(msg, str):
            msg = json.loads(msg)
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise HTTPException(400, f"Invalid message: {err}")
    if not isinstance(msg, dict):
        raise HTTPException(400, "The message must be a JSON object")
    task = msg.get("task") if isinstance(msg.get("task"), dict) else {}
    task_id = task.get("id")
    params = task.get("params") if isinstance(task.get("params"), dict) else {}

    try:
        if task_id == "zip":
            if not md_storage.DISK_MODE:
                raise HTTPException(400, "Packing a set needs disk mode (MD_PATH)")
            result = await run_in_threadpool(create_set_zip, msg)
            log_event("info", "zip_done", set=msg.get("set_rid"), seconds=round(time.time() - started, 2), **result)
            # No output file: MessyDesk serves the ZIP from tmp/ itself (a set download is not
            # a file of the desk), so the consumer only reports the job done.
            return {"task": "zip", "response": {"type": "disk", "files": [], **result}}

        if task_id != "unzip":
            raise HTTPException(400, f"Unsupported task: {task_id}")
        allowed = parse_extensions(params.get("allowed_extensions") or os.getenv("ZIP_ALLOWED_EXTENSIONS"))

        if content is not None:
            # HTTP mode: the ZIP is the upload, the files are served from /files/<id>/
            sweep_stale_outputs()
            output_id = uuid.uuid4().hex
            out_dir = OUTPUT_DIR / output_id
            out_dir.mkdir(parents=True)
            upload = out_dir / ".input.zip"
            try:
                with open(upload, "wb") as handle:
                    shutil.copyfileobj(content.file, handle, COPY_CHUNK_SIZE)
                files = await run_in_threadpool(extract, upload, out_dir, allowed)
            except BaseException:
                shutil.rmtree(out_dir, ignore_errors=True)
                raise
            finally:
                upload.unlink(missing_ok=True)
            log_event("info", "unzip_done", mode="http", files=len(files), seconds=round(time.time() - started, 2))
            return {"task": "unzip", "response": {"type": "stored", "uri": [
                {"uri": f"/files/{output_id}/{f['path']}", "label": f["label"], "type": f["type"]} for f in files
            ]}}

        zip_path = md_storage.message_input_path(msg)
        files = await run_in_threadpool(extract, zip_path, md_storage.tmp_dir(msg), allowed)
        log_event("info", "unzip_done", mode="disk", file=str(zip_path), files=len(files), seconds=round(time.time() - started, 2))
        return {"task": "unzip", **md_storage.disk_response(files)}
    except md_storage.StorageError as err:
        raise HTTPException(400, str(err))
    except HTTPException:
        raise
    except Exception as err:
        log_event("error", "process_failed", task=task_id, error=str(err))
        raise HTTPException(500, f"Processing failed: {err}")


@app.get("/files/{output_id}/{filename}")
def serve_file(output_id: str, filename: str, background_tasks: BackgroundTasks):
    path = (OUTPUT_DIR / output_id / filename).resolve()
    if path.parent.parent != OUTPUT_DIR or not path.is_file() or filename.startswith("."):
        raise HTTPException(404, "File not found")

    def remove(p: Path) -> None:
        p.unlink(missing_ok=True)
        try:
            p.parent.rmdir()  # the job dir goes with its last file
        except OSError:
            pass

    background_tasks.add_task(remove, path)
    return FileResponse(path)


# /config (service.json with the adapter of the storage mode), /help (help/index.md), /health
md_service.add_routes(app)


if __name__ == "__main__":
    import uvicorn

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "9004")))
