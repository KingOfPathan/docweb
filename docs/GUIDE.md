# How DocWeb works

## 1. Containers, cycle and formats

**Before you install**

DocWeb gets access to `/mnt`, so technically to every pool and folder on this NAS, whatever the share permissions say. It needs this so that you can choose folders by clicking and never edit this file. It reads documents only in folders you choose, and writes only text copies and its own files. The part that writes has no network. The data of other apps under `/mnt/.ix-apps` is hidden from it, but app data in ordinary folders is not. If that is too much, use `install-limited.yaml`.

1. Open [install.yaml](https://github.com/kingofpathan/docweb/releases/latest/download/install.yaml). If it downloads, open it in a text editor. Copy everything with **Ctrl+A**, then **Ctrl+C**. Leave it unchanged.
2. In TrueNAS open **Apps**, **Discover Apps**, the three dots, then **Install via YAML**. Name it `docweb`, paste with **Ctrl+V** and press **Save**.
3. When it says **Running**, press **Open DocWeb**. Check that the address is your NAS before accepting the browser warning. DocWeb made its own certificate.
4. In TrueNAS open **Apps**, **docweb**, **Workloads**, **docweb-web**, **View Logs**. Type the latest setup code into DocWeb.
5. On one page choose the folder holding your shares, the settings folder and the Text Library. Check the NAS address and time zone, enter an optional company name and create an administrator with a password of at least 10 characters. Submit and sign in.

### Limited access

Only if you want to restrict access, open the [limited install form](https://kingofpathan.github.io/docweb/) or open `install-form.html` from the release offline. It fills in `install-limited.yaml` in your browser. Choose one folder of shares or **Only the folders I list here**. DocWeb can also reach its settings and Text Library. See [INSTALL A3](INSTALL.md).

Stop DocWeb before locking or exporting any pool it uses. TrueNAS may leave it running. If you see **Waiting for the settings folder**, unlock or import the pool and check the path. DocWeb waits without creating replacement settings. If the Text Library or its hidden `.docweb-library` marker is missing, writes wait. Bring back the original library with its marker before restarting.

### Containers

Two containers run from the same image. Both use the `setup` volume in the normal installation.

| Container | Network | Mounts | Job |
|---|---|---|---|
| `docweb-worker` | **none** | `/mnt` read-write by default. With limited access, the whole folder that holds the shares or the listed folders read-write (or read-only for library-only collections), TextLibrary read-write, `<DocWeb folder>` read-write | Scans, converts, writes both copies, keeps register and search indexes. |
| `docweb-web` | Your network, port 8095 | Same folders, TextLibrary, register and config **read-only**. Writes to `setup` or, with limited access, `control/`. | Status, search, admin commands queued for the worker. |

Both use a read-only container file system, `no-new-privileges`, and drop every Linux capability except the few they need (section 6).

### Processing cycle

1. Every 15 minutes the worker checks each source folder. A folder that is missing, empty while the register lists documents, not on a mounted folder, or resolving outside the shares is skipped with an error, and nothing is changed for it. A folder with unreadable subfolders is scanned, but its deletions are not processed. If register entries do not match the configured folders, the whole collection stops until `migrate-register` is run.
2. A new or changed file must stay unchanged for 2 minutes before it is read. DocWeb refuses links, pipes and devices even if a file changes after the scan. It checks size and time again before conversion. A file that falls below the size limit can return to the queue.
3. The SHA-256 of the file is compared with the register. A known hash under a new path or name is a move: both copies move and their location header is updated, without converting again.
4. Conversion runs 2 jobs in parallel. Files needing more than `ocr_daytime_max_pages` OCR pages wait for the OCR window (21:00 to 07:00). With 0, no OCR runs by day. Each page in a picture counts, including pictures inside Office files. Extra OCR for broken text or an Arabic column uses the same allowance. Unknown page counts wait for the night window.
5. If the source changes while it is being read, nothing is written and it is retried after the settle time.
6. DocWeb publishes each finished copy at a free name. The old name can disappear briefly during the check. A file that DocWeb did not make is never overwritten. A copy that a person edited moves to `_Retired` as `(edited copy) <name>` before a new one is written.
7. Failures are retried after 10 and 20 minutes, then shown on the Problems page.
8. A document counts as deleted only if its folder was scanned completely and its file is absent under both its register path and its recorded source path. If either check fails, DocWeb logs the error and skips retirement for that folder during this scan. When a source is deleted, its library copy and its generated beside copy move to `TextLibrary/_Retired/<date>/` (section 3). If many sources vanish at once, nothing is retired until an admin allows it.
9. A daily report is written at 07:00 to `TextLibrary/_Reports/` and `<DocWeb folder>/logs/`.

After a restart, administrators can review **Problems** for unfinished files older than one day. **Move unfinished files to _Retired** keeps them with the prefix `(unfinished) `. Files changed since the check stay in place. For certificate warnings on **System**, see [INSTALL A4](INSTALL.md).

### Extraction

| Type | Method |
|---|---|
| PDF with text | Poppler, page by page. Columns of running text one after the other, tables in layout blocks. Broken ligatures repaired. |
| Scanned PDF or page under 40 characters | Tesseract `eng+ara` at 300 dpi, confidence recorded. Pages scanned sideways, upside down or crooked are put right. A scan with a short digital line is read too. |
| Bilingual English and Arabic pages | English and Arabic columns split into `#### English` and `#### Arabic`. Garbled Arabic text layers re-read by OCR line by line, numbers kept from the text layer. |
| docx, odt, rtf, html | pandoc. From docx also the words at the top and bottom of the pages, once each |
| doc, ppt | own reader for Office 97 to 2003 files. A newer or simpler format under the old name is noticed |
| xlsx / xls | openpyxl / xlrd, one table per sheet, dates as dates |
| pptx | slides in the order of the show with tables and speaker notes, `### Slide N` |
| Charts in docx, pptx, xlsx | Title, names and numbers as a table |
| Pictures in docx, odt, pptx, xlsx | Tesseract, written as `[image: text]` |
| eml | headers and body, attachments listed |
| png, jpg, jpeg, jfif, tif, tiff, bmp, gif, webp, jp2 | Tesseract, as for a scanned PDF |
| xlsb, msg, pages, numbers, key | Not converted, listed as unsupported |

Office files that expand beyond `max_unzipped_mb` are refused as too large.

### The copy format

A YAML header (source file, folder, SMB path, collection, source SHA-256, size, dates, processor, method, pages, OCR pages, languages, status, warnings, "the original is authoritative"), then `### Page N of M` sections. After a move, the location fields are updated and a `relocated_at` line is added. The text, source hash and `processed_at` stay as they were.

Existing hand-made `- Full Text.md` copies are adopted, never moved and never rewritten. Only `reprocess --include-manual` replaces one, and the hand-made copy then moves to `_Retired`.

## 2. Choosing folders (collections)

A collection is one logical group, shown as one top folder in the Text Library, with one or more source folders at any level of the shares.

```yaml
collections:
  - name: Contracts                   # one folder
    path: Documents/Contracts
  - name: Lift Service                   # several folders
    paths:
      - Office/.../North tower
      - Office/.../South tower
```

- **One folder:** documents keep their subfolders: `TextLibrary/<collection>/<subfolders>/`.
- **Several folders:** each folder has a label (its last folder name, or `label:` when two would repeat). Documents appear under `TextLibrary/<collection>/<label>/<subfolders>/`, and the label is part of each document's identity, so identical file names in different folders never collide.
- **Same name twice:** entries with the same name are merged into one collection with several folders. The web page says so when you add a folder under an existing name.
- **Changing the folder list** of a collection that already has documents (one folder to several, or removing a folder) stops that collection, with an alert, until `migrate-register` is run. Adding another folder to a collection that already has several needs nothing.

If a dataset is locked or not mounted, the start page reports missing originals. DocWeb holds missing files and retires nothing from that dataset. It must have read the folder completely once before, with the dataset there. Unlock or mount it and restart the app.

### Adding a folder later

Only DocWeb administrators choose folders. Only chosen folders are converted. For changes to the shares root or settings location see [INSTALL A3](INSTALL.md).

1. Normally, or with **Everything in that folder**, a new folder needs no change in TrueNAS. Restart the app once for a new dataset. With **Only the folders I list here**, a folder outside the listed paths needs two lines. Paste its path under **Folders** to get them. Add one line per container in the Compose file and update the app (see A3 in [INSTALL.md](INSTALL.md)). Use `/shares/<Share>/<same folders>` and end the web line with `:ro`. For a library-only collection (`beside: false`), the worker line can also end with `:ro` to prevent writes.
2. Open **Folders**, then **Add a folder**. Open the folder, or paste its path from Windows Explorer, check the number of documents, choose a new or existing collection and press **Add this folder**. Conversion starts by itself. To look first, press Pause before adding, run `audit`, then Resume. Editing `ftc.yaml` still works.

Name rules: up to 100 characters, no `/ \ < > : " | ? *`, not starting with `_` or `.`, not a reserved name. Paths are relative to the shares, without `..`. Refused entries are shown on the System page and in the log. A folder inside another configured folder is processed once, by the first.

### The place of the second copy

DocWeb writes up to two copies of each text: one beside the original, and one in the Text Library. The second can go to another folder, chosen for each collection.

1. Create the folder first. If DocWeb already has access, check that the worker can write there. Otherwise add both lines shown by the page. Use `:ro` only for the web page.
2. On the web page open **Folders**, then **Change the place** at the collection. Open the folder or paste its path, and press **Keep the copies here**. For a new collection, the form of **Add a folder** has a field called **Place for the second copy**.
3. After the next check DocWeb moves its copies to `<folder>/<collection>/<subfolders>/`. Nothing is converted again. **Back to the Text Library** undoes it.

- **Who can read it:** everyone who can open that folder on the NAS can read the full text of every document in the collection. Check the rights of the folder first. DocWeb does not change them.
- Only copies that the register lists are moved, each one to the same subfolder. Between two datasets a copy is written, compared and only then removed from the old place. Other files stay where they are.
- If another file already has the name of a copy in the new place, nothing at all is moved, and the copies stay in use where they are. Move that file away, and DocWeb tries again at the next scan.
- The folder may not lie inside a watched folder or contain one at the place of the copies.
- If the folder disappears or cannot be written, the collection waits, with an alert. Nothing is written somewhere else.
- `_Retired` copies of this collection go to `<folder>/_Retired/` from then on. Older ones stay where they were. Reports and `README-for-AI.md` stay in the Text Library.
- In `ftc.yaml` the setting is `library_at: Share/Folder`, relative to the shares.

### Connected documents

| Shown as | Rule |
|---|---|
| Mentions, Mentioned by | The text holds the reference number in the other document's file name (57/2026, No. (9) of 2027, رقم (9) لسنة 2027, also with Arabic digits), or its full file name without the ending, if that has at least three words and 14 characters. If DocWeb knows the kind of document on both sides, for example a notice or a decision, it must be the same kind. A contract is not such a kind. |
| Identical files | Same SHA-256. |
| Other editions | Same file name apart from numbers, dates and words such as final or v2. |
| Similar content | At least four of the 20 most telling words are shared. The words are shown. |

Give files names with their reference number, for example `Contract No. 57-2026 Lift inspection.pdf`. A file named `Scan001.pdf` cannot be recognised when another document mentions it. A number up to 12 without a word such as No., Ref. or Notice before it is taken for a month (12/2021). A connection is a hint, the original stays authoritative. Readers see connections only inside their own collections.

Before replacing a marked copy with no recorded hash, DocWeb saves it in `_Retired`. For catalogs, daily reports and `README-for-AI.md`, the exact first line identifies the generated file. DocWeb saves files with a different first line in `_Retired`. Keep personal notes in a separate file because edits below an unchanged heading can be replaced.

Spreadsheet copies include up to 100,000 rows and 100 columns per sheet and 20 MB of text per workbook. Check the original when a warning says the copy was truncated.

If search reports an unavailable index, the named collection could not be searched. Other matches may still appear. Try again and tell the administrator if the warning persists.

## 3. Deleted sources and retired copies

| Copy | What happens when its source is deleted |
|---|---|
| Library copy | Moves to `_Retired/<date>/<collection>/<folders>/<name>`. |
| Generated beside copy, unchanged | Moves to the same retired folder as `(beside copy) <name>` (setting `orphan_beside: retire`, the default). `keep` leaves it in place. |
| Beside copy edited by someone | Stays in place. The event says so. |
| Hand-made beside copy | Stays in place. |

**Moved documents and hand-made copies:** if a converted document is moved into a folder that already holds a hand-made copy with the same name, the hand-made copy is kept and the generated copy gets the file extension in its name (`Lease.pdf - Full Text.md`). If a person moves a document together with its hand-made copy, DocWeb follows both.

Retired copies are removed from search and catalogs. Nothing is deleted. If the same file comes back, it is converted again and becomes active. Retired files are kept until someone decides to remove them.

**Mass-retirement guard:** if more than 10 sources and more than 20% of a collection disappear in one scan (`retire_guard_min`, `retire_guard_ratio`), or more than 25 in any case (`retire_guard_max`), nothing is retired. Smaller losses are retired at once, unless they disappeared together with a known dataset that is not mounted, and can be taken back from `_Retired`. The Home page shows the hold. After checking the folder, press "They were deleted on purpose" or run `allow-retire "Collection"`. The release counts for the next scan of that collection only, used or not. If the files come back, the hold clears by itself at the next complete scan.

## 4. Daily operation

Home shows the progress of each collection you may open. Administrators also see the next scan and the oldest waiting time. The collections take turns, and within each the oldest and the newest waiting document. Pause lets running documents finish and stops new starts until Resume.

**Is it working or stuck?** Administrators open **Live activity** (**System**, or **Watch it live** on Home). "Last sign of life" says that the program runs. "Last progress" says that the work gets on: a file was read, a page or a document finished. If it stands still for more than 10 minutes, a notice appears. The programs that read one document may take about 2 hours together (`per_document_timeout`), then DocWeb keeps what it has and goes on with the next. The page only shows, it cannot change anything.

**Only some file types.** Type `pdf` under **File type** on the search page, or pick from the list. Several work too: `pdf, docx`. `word`, `excel`, `powerpoint`, `image` and `email` stand for all endings of that kind. Leave the field empty to search everything. **Browse** has the same field.

Search suggestions stay within the selected collection, the file type and your access rights. When the page says "showing up to", use **All matches in this document** to read more results in page order. If you see "text from an earlier version", check the original. On restart the worker restores interrupted search updates from matching copies. Run `validate` to check for different page counts.

Use **Previous page** and **Next page** to read text. Long sections are split into smaller parts. **Plain text** sends the full copy in pieces. If 16 requests are already running, the page says "busy, try again".

```sh
docker exec docweb-worker python3 -m ftc <command>
```

| Command | What it does |
|---|---|
| `audit` | Dry run, writes nothing. |
| `status` | Counts by status, heartbeat, paused or not. |
| `run` / `missing` | One pass now / only create missing copies. |
| `validate [--deep]` | Checks every copy against register and source and lists findings. Changes no copy. Exit code 3 when there are findings. `--deep` re-hashes every source. |
| `repair-metadata [--confirm]` | Rewrites stale location headers of DocWeb copies from the register, without extraction. Dry run without `--confirm`. Skips hand-made and edited copies. |
| `allow-retire "Collection"` | Releases a held mass retirement once. |
| `migrate-register [--confirm]` | Matches every register entry to the configured folders through its recorded source path. Re-keys, restores wrongly retired entries, re-queues mismatched hashes, detaches entries outside every folder. Dry run without `--confirm`. Backs up the register first. |
| `search "fire safety"` | Full-text search. AND, OR, NOT, "phrases", brackets and `maint*` for the beginning of a word. A number is found in Western and Arabic digits, and 3500 also as 3,500. |
| `pause` / `resume` | Stop or restart conversion. |
| `reprocess "Collection/path/file.pdf"` | Regenerate named files. `--include-manual` replaces a hand-made copy, which moves to `_Retired`. |
| `rebuild --confirm` | Regenerate every copy DocWeb made. |
| `health` | Exit 0 when the heartbeat is recent (Docker health check). |
| `check-db` | SQLite integrity check of all databases. |

### Monitoring

- `https://<NAS address>:8095/healthz` needs no login and returns only status, heartbeat age, last cycle age, paused and version. Uptime Kuma: HTTP keyword monitor, keyword `"status": "ok"`, ignore TLS errors or trust the DocWeb certificate. `paused` returns 200, `stale` and `attention` (held retirement, refused collection or a folder without a complete scan for more than three scan intervals) return 503.
- Docker health checks mark either container unhealthy in `docker ps`.

### Where to look

| What | Where |
|---|---|
| Is all well, and where is it stuck | **System**, **Test report**, see below |
| Everything about errors in one file | **System**, **Error log**, see below |
| Worker log | `<DocWeb folder>/logs/ftc-YYYY-MM.log` |
| Daily report | `TextLibrary/_Reports/YYYY-MM-DD DocWeb report.md` |
| Catalog per collection | `TextLibrary/<collection>/_CATALOG.md`, or in the place chosen for the collection |
| Guide for AI tools | `TextLibrary/README-for-AI.md` |
| Register and search | `<DocWeb folder>/register/` |
| Users, commands, audit trail | Live in `setup` for normal installations, copied by the worker to `<DocWeb folder>/control/control.db` |

### The test report

Administrators open **System**, **Test report** and press **Run the test**. It usually takes less than a minute, and about five when the reading service is busy or does not answer. The page shows the result by itself.

| Verdict | Meaning |
|---|---|
| **OK** | Nothing to do |
| **Needs attention** | It works, but something is slow, on hold or failing more often than it should |
| **Stuck or broken** | Something stands still or cannot be reached |

Open a part to see what was found. The names of documents are links. The live trial reads five made-up documents in a temporary folder, so it shows if reading works, separate from your own files. The test changes no document, copy or setting.

**Download the report** makes one text file for somebody who helps you. Files, folders and collections have the same codes as in the error log without names. Look through it before you pass it on: a name that DocWeb does not know can stand in a message. The result is kept until the next test or until the web page starts again. The report cannot see TrueNAS itself, and it cannot tell if a real document was read rightly.

### The error log

Administrators can download one ZIP file under **System**, to keep or to give to someone who helps. DocWeb makes it on the spot and sends it nowhere.

- **Download without names** replaces the names of files, folders, collections and users with codes. The same file always has the same code, so it can still be followed. Look through it before you pass it on: a name that DocWeb does not know, or a folder named with a short number, can stand in a message.
- **Download everything** holds the names of your files and folders. Never post it publicly.

Start with `SUMMARY.md` in it. `errors.jsonl` has every error (the same one after 20 times in short) with the step, the page, the program that failed, its message and the place in the code. `MISSING.md` says what is not in the file. Never in it: passwords, the text of documents, what people searched for and their network addresses. The message of a program can quote a few letters of a document. If the register is damaged, fewer names are known, and `SUMMARY.md` says so.

When a page says that something went wrong, it shows a number. The same number is in the file.

## 5. HTTPS

DocWeb reads a certificate and key from `certs/docweb.crt` and `certs/docweb.key` in its folder. When installed via YAML, DocWeb creates them itself and never starts without them. Otherwise `INSTALL.md` step 3 creates them. When the settings name a certificate that is missing, the page does not start and its log says which file is missing. It never falls back to plain HTTP. TLS 1.2 or newer, session cookie marked Secure, HSTS.

## 6. Security summary

- The worker has no network. The normal web page listens on every NAS address. Restrict port 8095 to your trusted network.
- **Both containers run as root** with a read-only file system, `no-new-privileges` and almost all capabilities dropped. The worker keeps DAC_OVERRIDE, DAC_READ_SEARCH and FOWNER so it can work in folders with any permissions without changing them. This means it can read and write everything inside the folders you mount. Use limited access to restrict these mounts.
- The web container has read-only NAS access with a writable `setup` volume, or a writable `control` folder for limited access. It keeps DAC_READ_SEARCH only.
- Every write and move is checked against its root after resolving symbolic links. Files DocWeb did not make are never overwritten.
- Web: scrypt password hashes, hashed session tokens, HttpOnly SameSite=Strict cookies, CSRF tokens, limits on wrong passwords per user and per address, a collection check on every request, admin pages for admins only, an audit trail of logins, views, searches and commands.
- **The Text Library and the copies beside the originals hold the full text of your documents.** Give the Text Library share only to people who may read everything in it. DocWeb does not read the permissions of your shares: what a viewer sees on the web page is decided by the collections you give that user.

## 7. Known limitations

- No two-factor sign in, no single sign on, and passwords are changed on the command line only. Not made for the internet.
- Languages: English and Arabic. Others need their Tesseract package in the Dockerfile and `ocr: languages:` in `ftc.yaml`.
- Unsupported formats as listed above. Pictures on digital PDF pages are not read.
- OCR takes a few seconds per page. Every page is read in two ways and the better one is kept. Handwriting, blurred pages and complex tables read poorly. Always check amounts, dates and numbers against the original.
- The database can be rebuilt from the documents and copies. Users and the audit trail cannot, so take snapshots of the DocWeb folder.
- Debian package versions in the image are not pinned. Every update builds the image with the latest security fixes. The image of the version before stays, so you can go back.
