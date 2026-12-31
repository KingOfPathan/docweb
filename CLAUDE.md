# DocWeb (package name ftc)

Offline converter for a TrueNAS NAS: writes `<name> - Full Text.md` beside each document and in `TextLibrary/<collection>/...`. Operator docs: `docs/` (INSTALL, WALKTHROUGH, GUIDE, TECHNICAL). Pictures in `docs/images` show made-up data only.

## Invariants (never break)

- Never modify originals. Never overwrite a copy ftc did not make (`is_ftc_file` marker `processor: "ftc `). Never delete: retire into `_Retired/<date>/`. Before writing over a text copy call `keep_version`, before moving one onto a name call `make_room`, so that an edited version is kept.
- Worker has no network. Python standard library plus PyYAML, openpyxl, xlrd from Debian. No pip in the image.
- A file is deleted only if its folder was fully scanned and the file is absent at both `rel_path` and recorded `share_rel`. Identity guard stops a collection whose entries do not match the configured folders. Do not weaken these.
- The place of the library copies is per collection. Always go through `Worker.lib_of(coll)` or `library_places()`, never `library_root` directly. `library_at` in the settings is a wish, the state `library_at:<collection>` is where the copies are.
- Register schema changes need a migration and rollback note. Keep the package name `ftc`, the copy marker, ASCII slugs, output suffix and `share_rel` semantics stable.
- Updates change only the version in the `image:` lines. `install.yaml` uses `docweb:stable`, which the release build moves to the newest version as its last step, never backwards. A release that needs other Compose changes must say so in the changelog. Every release needs its own version number and a fresh `MANIFEST.sha256`, because `deploy/update.py` refuses a package with changed or unlisted files:
  `find . -type f ! -name MANIFEST.sha256 ! -path '*__pycache__*' ! -path './.git/*' | sort | sed 's#^\./##' | xargs -d '\n' sha256sum -t > MANIFEST.sha256`
- Uninstalling must never touch documents, copies or settings. `compose.yaml` and `install-limited.yaml` mount only NAS folders. `install.yaml` has one Docker volume, `setup`, because an unedited file cannot know a pool. TrueNAS Delete removes it, so it may hold only `place.json`, the live user database and what may be lost (the error log of the web page and its codes), and the worker keeps a copy of the users in the settings folder (`setup.keep_users`). Never install anything on the host, only into the image.
- `deploy/install.yaml` is the main way: pasted without any edit, everything else is asked by the setup page (`ftc/setup.py`). It mounts `/mnt`. The owner decided that on 22 Dec 2026, so the access warning must stay in the YAML, on the app page, on the setup page, in README and INSTALL. Never write a value there that a person must change. Existing installations with `FTC_ADDRESS` must keep working.
- With `FTC_SETUP`, `/host` is `/mnt` of the NAS. The settings place missing at a start means wait, never a new setup. The Text Library is known by its file `.docweb-library`, without it nothing is written (`library_ready`).
- `deploy/install-limited.yaml` and `deploy/compose.yaml` describe the same app. A test compares them. The first mounts the whole folder of the shares, the second one folder. `deploy/install-form.html` fills in `install-limited.yaml`, so a new placeholder there needs a change in its `build()`. Publishing: `docs/PUBLISH.md`, only with an explicit yes of the owner.
- With the whole pool at `/shares`, DocWeb's own folders are seen among the documents. Every new way to choose or walk a folder goes through `is_own` or `inside_own`. Files that vanish together with a mounted dataset are held, never retired (`mounts:<source>` in the register state).
- New documents are registered during a scan, so a scan can end anywhere. What later judges a loss (`scanned_id:<collection>:<source>`, `mounts:<source>`) must be in the register before the first new row. Only the main thread touches the register, conversion threads only fill `Worker.running`. A step that can take long calls `step()` and `pulse()`.
- Never give the web or worker container access to Docker or TrueNAS, also not for updates.
- `Worker.READ_AGAIN` names the types whose copies are made again once after an update. Change it only when their text really got better. Hand-made and edited copies stay.
- The error log never holds passwords, sessions, the setup code, searched words, addresses of people or the output of a program. Everything new in the ZIP goes through `Names`, and `tests/test_error_log.py` looks for made-up names in every file of it.
- The test report changes nothing. In `ftc/assess.py` a name gets into a text only through `mark()` and a message only through `said()`, or it would stand in the file without names. The request `self_test` runs in its own thread and must never end a scan or a batch (`command_waits`).
- Writing style in docs and messages: no semicolons (except list item ends), no em dashes.

## Commands

```sh
python3 -m unittest -v tests/test_regression.py                     # 229 tests, including 2 optional comparisons
python3 -m ftc --help                                                # CLI (commands listed at the top of ftc/__main__.py)
```

Tests need poppler-utils, tesseract-ocr (eng, ara), pandoc, Python 3.11. When a test runs `python -m ftc` for another package, set `cwd` to that package folder.

## Layout

`ftc/common.py` settings and collection identity, `ftc/worker.py` scan, queue, moves, retirement, validate, migrate-register, `ftc/extract.py` engines, `ftc/pdffonts.py` Arabic letters from embedded fonts when a PDF's letter table is wrong, `ftc/oldoffice.py` old Word and PowerPoint files, `ftc/errorlog.py` errors in full and the ZIP for the download, `ftc/assess.py` test report (checks, verdicts, file without names), `ftc/trial.py` its live trial, `ftc/output.py` copy format and safe writes, `ftc/register.py` SQLite, `ftc/web.py` web page, `ftc/setup.py` setup page and first start of `install.yaml`, `ftc/relations.py` how documents relate (fixed rules, worked out on request, nothing stored), `ftc/static/` its style, script and artwork (no inline styles or scripts, the page policy blocks them), `ftc/health.py`, `docs/pdf/` the two documents for the page Guides (made again after every change of `docs`, a test compares), `deploy/` Compose and settings templates with example values, `setup.py` that fills them, `update.py` (update, undo, history, runs on the NAS) and `send.cmd` (sends it from Windows). `research/` holds studied projects, OCR measurements, open ideas and the bench. Read it before changing OCR, and add to its log. It is not part of the image.

Never add real company names, addresses, users, documents or file names to the repository or to tests. Also no hints: no country, trade, numbering or folder layout of a real installation. Examples are about an office building (contracts, lifts, cleaning). `T26NothingPersonal` finds only patterns such as addresses and keys, so read every new example yourself. Publishing starts in a private repository, and a private repository is never switched to public.
