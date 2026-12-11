# MD-zip_fs

ZIP files for MessyDesk. The user help is [help/index.md](help/index.md) (served at `/help`); the
tasks are in [service.json](service.json) (served at `/config`).

| Task | Input | Output |
|---|---|---|
| `unzip` | a ZIP file | every file in it (`label` = its name, `type` by extension: pdf, image, json, csv, zip, text) |
| `zip` (internal, set download) | `set_files`, `zip_output_name`, `db_name`, optional `readme_markdown` | `data/<db>/tmp/<zip_output_name>`, no output file |

`unzip`:

- `params.allowed_extensions` (optional): `"pdf, txt"` or `["pdf", "txt"]`; empty unpacks every
  file (`ZIP_ALLOWED_EXTENSIONS` sets a default).
- Folders are flattened; files are written as `zipfs_<uuid>_<name>`, labelled with their name.
- `__MACOSX/`, `._*`, hidden files, `Thumbs.db` and `desktop.ini` are skipped.
- Names stored without the UTF-8 flag (Windows tools) are decoded as UTF-8 when they are.
- Limits: `ZIP_MAX_FILES` (20 000), `ZIP_MAX_TOTAL_BYTES` (20 GB unpacked) and `ZIP_MAX_RATIO`
  (200:1, for files over 10 MB) answer 413. A failed unzip leaves no files behind.

`zip` is what MessyDesk's set download (`POST /api/sets/{rid}/files/zip/jobs`) publishes. The
archive is written as `<name>.part` and renamed when complete, since MessyDesk serves it as soon
as it exists. Files keep their labels (`name (2).ext` for duplicates). The root `README.md` combines
the processing history supplied by MessyDesk with a count of the archived files. An input named
`README.md` is renamed like a duplicate. The
answer has no output files, so the consumer only reports the job done; the archive is not a file
of the desk.

## Storage modes

- **Disk** (`elg_fs`) when `MD_PATH` points at the MessyDesk root (the directory with `data/`):
  the ZIP is read from `message.file.path`, files go to `MD_PATH/data/<db>/tmp/`.
- **HTTP** (`elg`) only when explicitly selected with `STORAGE_MODE=http`: the ZIP is the `content` upload and the
  files are served once from `/files/<id>/<name>`. `zip` needs disk mode.

Startup requires a valid `MD_PATH` in both modes. MD-zip_fs refuses to start if the shared `data/`
directory cannot be found, rather than falling back to HTTP mode.

`/config` reports the adapter of the mode; `SERVICE_ID`, `SERVICE_NAME`, `SERVICE_ADAPTER` and
`SERVICE_LOCAL_URL` override its fields (`md_service.py`, shared by the Python services).

## Running

```bash
make build
make start      # disk mode: mounts $MD_PATH/data at /md/data
```

The service listens on port 9004. `make` uses podman; `CONTAINER_RUNTIME=docker make build` for
Docker. `nomad.hcl` runs it in disk mode with MessyDesk's data at `/md`.

### Example call (disk mode)

	curl -F 'message={"task":{"id":"unzip"},"file":{"@rid":"#1:1","label":"a.zip","path":"data/messydesk/projects/1_1/files/a.zip"}};type=application/json' \
	  http://localhost:9004/process

## Tests

```bash
make test
```

Runs `test/test_api.py` in the service image: unzip in both modes, junk and Windows names, the
filter, the limits, bad input and paths, the set ZIP, and the routes.
