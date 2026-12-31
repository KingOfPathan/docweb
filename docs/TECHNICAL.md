# DocWeb technical document

For DocWeb 1.17.1. Readers: administrators, security reviewers and developers.

To install, read [INSTALL.md](INSTALL.md). To learn the program step by step, read [WALKTHROUGH.md](WALKTHROUGH.md). For the daily commands, read [GUIDE.md](GUIDE.md).

| Section | About |
|---|---|
| 1 | What DocWeb is, and what it is not |
| 2 | Architecture |
| 3 | From file to text copy |
| 4 | The OCR engine, measured results and limits |
| 5 | Other file formats |
| 6 | Data, register and search |
| 7 | Connected documents |
| 8 | The web application |
| 9 | Security |
| 10 | All settings |
| 11 | Speed and sizing |
| 12 | Platforms other than TrueNAS |
| 13 | Backup, restore and updates |
| 14 | Monitoring |
| 15 | All limitations in one place |
| 16 | Using the text with AI tools and scripts |
| 17 | Troubleshooting |
| 18 | Developing DocWeb |

---

## 1. What DocWeb is, and what it is not

DocWeb watches folders. For every document in them it writes a plain text copy in Markdown, and it offers a web page to search and read those copies.

**It is** a converter, a search page, and a source of clean text for AI tools. It runs on one machine, offline.

**It is not:**

- a document management system. It has no check-out, approval, versions or editing.
- a backup. The text copies cannot recreate the originals.
- a legal archive. The original is always the authority, and every copy says so.
- an AI product. It uses no language model and no cloud service. Text recognition is done by Tesseract on your own machine.
- a place to upload files. Documents arrive through your normal file shares.

Four promises decide the design:

1. Originals are never changed.
2. A text copy that DocWeb did not make is never overwritten. An administrator can replace one for a single document, and the old one then moves to `_Retired`.
3. Nothing is deleted. Copies of deleted documents move to `_Retired/<date>/`.
4. The part that opens documents has no network.

## 2. Architecture

![How DocWeb is built: the web page reads, the worker without network writes, and requests pass through control.db](images/19-app.png)

An arrow points from the part that acts to what it reads or writes.

| Part | Process | Network | Writes to |
|---|---|---|---|
| `docweb-worker` | `python3 -m ftc worker` | none (`network_mode: none`) | Text copies beside the originals, Text Library, register, logs, settings file |
| `docweb-web` | `python3 -m ftc.web` | one TCP port | `setup` or, for limited access, `control/` (users, sessions, requests, audit trail) |

**Before you install**

DocWeb gets access to `/mnt`, so technically to every pool and folder on this NAS, whatever the share permissions say. It needs this so that you can choose folders by clicking and never edit this file. It reads documents only in folders you choose, and writes only text copies and its own files. The part that writes has no network. The data of other apps under `/mnt/.ix-apps` is hidden from it, but app data in ordinary folders is not. If that is too much, use `install-limited.yaml`.

In the normal installation `/mnt` appears at `/host` with `rslave` propagation for the worker. The web mount is read-only. A tmpfs masks `/host/.ix-apps`. HTTPS listens on every NAS address on port 8095. Both services use `FTC_SETUP=/setup`. The shared Docker volume holds `place.json` and the live user database. The worker copies that database to `<DocWeb folder>/control/control.db`. Delete removes the volume. After reinstall, enter the log code and choose **Use these settings** to recover the saved accounts, collections and certificate. All users sign in again.

Stop DocWeb before locking or exporting any pool it uses. TrueNAS may leave it running. If you see **Waiting for the settings folder**, unlock or import the pool and check the path. DocWeb waits without creating replacement settings. If the Text Library or its hidden `.docweb-library` marker is missing, writes wait. Bring back the original library with its marker before restarting.

Both run from one image. They never talk to each other directly. When an administrator presses a button, the web part stores a request in `control.db`. The worker looks there between documents and about every 20 seconds when idle, does the work and stores the result.

Why two parts: a document is untrusted input, and the programs that open it (Poppler, Tesseract, pandoc) are large. If a hostile document took over the worker, it would have no network to send anything to. If the web part were taken over, it could read what it shows, but could not change originals, copies or the register.

### Components

| Component | Job | Version in the image |
|---|---|---|
| Debian 12 slim | Base, pinned by digest | bookworm |
| Python | The program, standard library web server | 3.11 |
| Poppler | Reads text from PDF, turns pages into pictures | Debian 12 package |
| Tesseract | Text recognition | 5.3 |
| pandoc | Word, OpenDocument, RTF, HTML | Debian 12 package |
| PyYAML, openpyxl, xlrd | Settings, new and old Excel files | Debian 12 packages |
| SQLite with FTS5 | Register and full-text search | part of Python |

The file `/opt/ftc/PACKAGES.txt` in the image lists the exact versions. There is no pip, no web framework and no JavaScript library. The page works without JavaScript, which only adds conveniences.

### Source files

| File | Content |
|---|---|
| `ftc/worker.py` | Scan, queue, moves, retirement, checks, register migration |
| `ftc/extract.py` | All extraction and OCR |
| `ftc/oldoffice.py` | Reader for old Word and PowerPoint files |
| `ftc/errorlog.py` | Writes errors down, makes the ZIP for the download |
| `ftc/assess.py`, `ftc/trial.py` | Test report: the checks and verdicts, the live trial with made-up documents |
| `ftc/output.py` | Format of the text copy, safe writing and moving |
| `ftc/register.py` | Database tables, search index, search language |
| `ftc/relations.py` | Connected documents |
| `ftc/web.py`, `ftc/static/` | Web pages, style, script, font, pictures |
| `ftc/common.py` | Settings, collections, shared helpers |
| `ftc/health.py` | Health status |
| `deploy/setup.py` | Asks the questions and writes the two settings files |

## 3. From file to text copy

### 3.1 The cycle

Every `scan_minutes` (15) the worker walks through all configured folders. The picture shows one new or changed file. A file that DocWeb knows and that did not change is left alone.

![The way of one file through a scan, with the checks that stop it](images/23-cycle.png)

1. **Check the folder.** It must exist, lie inside the shares, sit on a mounted folder (`require_mounts`), and not be empty while the register knows documents in it. Otherwise nothing is done for this folder and an alert is shown. This is the protection against a disconnected disk looking like "all documents deleted". Datasets inside the folder are remembered from the last complete scan. Files that vanish together with one of them are held until it is back or an administrator allows it.
2. **Find candidates.** Files with a known extension. Skipped: symbolic links, hidden files, `~$` lock files, recycle bins, snapshot folders, `_Retired`, `_Reports`, files that match `exclude`, and DocWeb's own copies.
3. **Wait until a file is at rest.** It must be unchanged for `settle_seconds` (120).
4. **Compare.** Check the size limit again, including files previously over the limit. For other unchanged files, matching size and time let the scan skip hashing. Otherwise its SHA-256 is worked out.
5. **Recognise moves.** A known hash at a new place, while the old place is empty, is a move or rename. DocWeb skips retirement for that source folder and logs an error if either name cannot be checked. A move can reuse copies whose hashes match the register.
6. **Queue** new and changed files, up to 40 per batch. The collections take turns, and within each the oldest and the newest waiting document. A new file joins the queue at once, unless a known document has the same hash. That one waits for the end of the scan, because it may be a move. During a long scan, conversion goes on beside it. Before each document the worker checks for Pause, a waiting request and a due scan. Running documents finish. A waiting request ends a scan early, and the next one skips what is registered already. Such a scan retires nothing.
7. **Convert** with `workers` (2) jobs in parallel. Before dispatch the worker checks the size and modification time. Each job reads a regular file without following links and converts a private temporary copy after checking its hash.
8. **Check again** that the original did not change while it was read. If it did, nothing is written and it is tried again later.
9. **Write** through a temporary file. DocWeb renames the previous entry to a unique hidden name, checks its hash and saves changes in `_Retired`. A hard link publishes the completed file only at a free name. A move across file systems checks both the destination and the claimed source against the copied bytes before removing the source.
10. **Update** register, search index and catalog.

There is no file system notification. A new document is found at the next scan, so allow about 2 to 17 minutes plus conversion time, or press **Scan now**.

### 3.2 States of a document

| State in the register | Shown as | Meaning |
|---|---|---|
| `queued`, `queued_force` | Waiting | In the queue |
| `deferred` | Waiting for night OCR | Needs more OCR pages than allowed by day |
| `retry` | Will retry | A try failed. Next try after 10, then 20 minutes |
| `success` | Done | |
| `success_with_warnings` | Done with warnings | A copy exists, some pages need a look |
| `skipped_existing` | Existing copy kept | A copy made by a person was found and is used |
| `failed` | Failed | Three tries failed |
| `encrypted` | Password protected | The document needs a password to open |
| `corrupt` | Corrupt | The file cannot be opened |
| `unsupported` | Unsupported type | Known type that DocWeb does not convert |
| `too_large` | Too large | Over `max_file_mb`, or expands beyond `max_unzipped_mb` |
| `orphan` | Source deleted | Copies are in `_Retired` |
| `detached` | Excluded or folder no longer configured | Nothing was moved. An excluded document is also taken out of search |

### 3.3 Decisions for a PDF page

Every page is decided on its own, so one PDF can mix digital and scanned pages. The picture shows the main questions, the list below has the exact rules.

![The questions DocWeb asks about a page of a PDF](images/24-pdf-page.png)

Before the pages are read, DocWeb looks at the Arabic fonts inside the PDF. Some PDF programs embed an Arabic font with a letter table (ToUnicode) that names only part of the letter shapes, many of them wrongly. The font file itself still knows which shape belongs to which letter (its `cmap` and `GSUB` tables). DocWeb reads those and compares. Only when the font proves at least two letters of the table wrong (correct tables showed none), or the table calls a stretching stroke a letter, does DocWeb write a corrected table into a temporary copy of the PDF and read the copy. In a table that is right, DocWeb changes only one thing: a lam-alef written as two letters becomes the one lam-alef character, which means the same, because Poppler swaps the two letters otherwise. Shapes that no table explains keep their old entry, unless their outline in the font is a low flat stroke on the baseline: those are stretching strokes (kashida), and they are left out. The original file is never changed. Pages read this way carry the note "arabic letters read from the embedded fonts". If the copy cannot be written or read, the original is read as before. Also read as before: PDFs over 64 MB, encrypted ones, fonts that share a table, and fonts whose objects sit in compressed object streams or exist twice because the file was saved again. Reading font tables is limited in size and work, so a damaged or hostile font cannot slow the worker down.

```text
 page
  |-- fewer than 40 characters of text inside? --> OCR (section 4)
  |-- letters that cannot be words (hardly any vowels)? --> OCR
  |-- a picture over half the page and fewer than 600 characters? --> OCR, used if it finds clearly more words
  |-- English and Arabic, both more than 30 letters? --> look for a clean gap between columns
  |       |-- gap found ----> "#### English" and "#### Arabic" (lines over both: "#### Across both columns")
  |       |       '-- Arabic text layer garbled? --> each Arabic line read by OCR at its place,
  |       |                                          numbers and references kept from the text layer
  |       '-- no gap -------> kept in page layout, warning "mixed-columns"
  |-- mainly Arabic? --> rebuild lines from word positions, right to left
  |       '-- text layer broken? --> OCR with the Arabic model
  |-- looks like a table or columns? --> columns of running text without lines between rows: column after column
  |       '-- otherwise ----> kept in page layout in a text block
  '-- otherwise --> plain text
 then: lost letter pairs (ti, fi, ft, ...) are repaired with the words of the same document
```

"Text layer broken" matters for Arabic: many PDF programs store Arabic letters reversed, split or repeated. DocWeb normalises the letter forms, joins words that the text layer cut into pieces, turns reversed lines around, and reads the page with OCR when less than 3% of its words are very common Arabic words, or more than 4% hold a letter three times in a row. For text in Latin letters the test is the share of vowels: below 25% the page is read by OCR.

## 4. The OCR engine

### 4.1 How advanced is it?

DocWeb uses **Tesseract 5**, the most widely used free OCR engine. It reads whole text lines with a neural network (LSTM), not letter by letter as older engines did. The language models are the "fast" ones that Linux distributions ship.

In plain words:

| Compared with | DocWeb |
|---|---|
| Older free OCR | Clearly better |
| Commercial OCR (office scanners, PDF suites) on clean printed pages | Similar for English |
| Commercial or cloud OCR on photos, stamps, forms, tables, handwriting | Clearly weaker |
| AI models that read pictures | Weaker on hard pages and layout. But it does not make up sentences that sound right, as such models can. It can still misread, add or lose words. It runs offline without a graphics card, and the same page gives the same result with the same version and settings |

This table is a general judgement. DocWeb was not measured against other products. The numbers in 4.3 are measured.

What DocWeb adds around Tesseract:

- decides per page if OCR is needed, so digital pages keep their exact text
- reads every page twice, in two ways of telling ink from paper, and keeps the fuller result
- straightens crooked pages, and turns pages that were scanned upside down or sideways
- notices scans that carry a little digital text, such as a "received" line
- notices text layers whose letters are wrong, takes the letters from the embedded fonts where it can, and reads the page otherwise
- keeps the rows of tables without lines
- reads the pictures inside Word, OpenDocument, PowerPoint and Excel files
- records a confidence for every page and warns below 70
- moves large jobs to the night

What it does **not** do: correct perspective, remove stamps, find form fields, read tick boxes, barcodes or handwriting, or check spelling. The measurements and ideas behind this are in [research/README.md](../research/README.md).

### 4.2 What happens to a scanned page

1. Poppler draws the page as a grey picture at 300 dpi, whatever the resolution of the scan is.
2. Tesseract reads it with `eng+ara`, automatic page layout (`--psm 3`), one processor thread. The confidence is the average over all words.
3. If that is below 70, the page is turned by 180 degrees and read again. Tesseract itself handles a quarter turn in one direction, so both tries together cover all four directions. The turned reading is used only if its confidence is more than 10 points higher and its text is not much shorter.
4. The page is read once more with **local** thresholds (Sauvola), which cope with shadows, photos and stamps. The reading with more certain letters is kept.
5. If the confidence is still below 80, a third method is tried, which copes with speckles.
6. The slope of the text lines is measured. From 1 degree on, the page is straightened and read again.
7. If the words stand in three or more columns of short cells, the page is written row by row as a text table.
8. If the result is below `low_confidence` (70), the document gets a warning and appears on the Problems page.

Image files (png, jpg, jpeg, jfif, tif, tiff, bmp, gif, webp, jp2) go the same way in their own resolution. Every page of a tif becomes a page of the text copy.

**Pictures in Office files** are read when they have 3,000 bytes to 20 MB, up to 50 in one file. Text is kept if the confidence is 60 or more and it holds at least three words. It appears as `[image: ...]` where the picture stands in docx and odt, on its slide in pptx, and at the end in xlsx.

### 4.3 Measured results

Method: generated A4 pages with known text, about 170 words with 15 numbers in English and about 120 words with 9 numbers in Arabic, damaged in a controlled way, saved as a picture in a PDF and read by DocWeb's own code. "Words" is the share of words that are exactly right in the form used for searching. Tesseract 5.5.0, Arial, one page per line, DocWeb 1.7.0. [research/README.md](../research/README.md) compares this with the version before. These are small samples on computer-made pages, so read them as a guide and test your own documents.

| Page | English words | English numbers | Arabic words | Arabic numbers | Confidence shown (en / ar) |
|---|---|---|---|---|---|
| Clean, 300 dpi | 100% | 100% | 91% | 100% | 96 / 93 |
| Clean, 200 dpi | 100% | 100% | 92% | 100% | 96 / 93 |
| Clean, 150 dpi | 100% | 100% | 92% | 100% | 96 / 92 |
| Clean, 100 dpi | 100% | 100% | 89% | 100% | 96 / 93 |
| Clean, 75 dpi | 100% | 100% | 77% | 78% | 95 / 83 |
| Small print, 6 pt, 150 dpi | 100% | 100% | 96% | 100% | 97 / 92 |
| Ordinary office scan, light noise, JPEG | 100% | 100% | 91% | 100% | 96 / 91 |
| Faint print | 100% | 100% | 87% | 100% | 96 / 88 |
| Fax, black and white, 200 x 100 dpi | 100% | 100% | 89% | 100% | 96 / 90 |
| White text on dark | 100% | 100% | 90% | 100% | 96 / 93 |
| Sideways | 100% | 100% | 89% | 100% | 96 / 93 |
| Upside down | 100% | 100% | 89% | 100% | 96 / 93 |
| Crooked by 1 degree | 100% | 100% | 89% | 89% | 96 / 92 |
| Crooked by 3 degrees | 100% | 100% | 88% | 100% | 96 / 91 |
| Crooked by 7 degrees | 100% | 100% | 90% | 89% | 96 / 92 |
| Phone photo with shadow and angle | 100% | 100% | 99% | 100% | 96 / 91 |
| **Stamp and lines over the text** | **84%** | **80%** | **64%** | **67%** | **93 / 89** |
| **Speckled bad copy** | **80%** | **67%** | **35%** | **44%** | **75 / 56** |
| **Out of focus** | **30%** | **13%** | **29%** | **44%** | **53 / 54** |

More cases, English only:

| Page | Words | Numbers | Note |
|---|---|---|---|
| Two columns | 100% | 100% | Reading order correct |
| Table with lines | 99% | 99% | Rows stay together, written as a text table |
| Table without lines | 96% | 94% | Rows stay together. Single digits alone in a cell can be missed |
| Font that looks like handwriting | 90% | 50% | Real handwriting is much worse and not supported |
| French with the English model | 85% | 100% | Accented letters get lost. Add the French model |

Changing the order of the languages to `ara+eng`, or using `ara` alone, changed the Arabic result by one point at most.

### 4.4 Limits you must know

1. **High confidence does not mean complete.** Confidence covers only the words that were found. In the test, the page with a stamp lost 16% of its words and still showed 93. Such a page gets **no warning**. Never use the confidence as proof that a scan was read fully.
2. **Scans with more than 600 characters of digital text are not read by OCR.** A scan with a short digital line, such as "received on", is recognised and read. With more digital text than about 100 words, DocWeb takes the page for a digital one.
3. **An old text layer is mostly trusted.** If your scanner already wrote its own hidden OCR text, DocWeb takes it, unless the letters are clearly nonsense. A layer with many small mistakes is not noticed. To let DocWeb read the page itself, scan without text recognition.
4. **Very crooked pages can fail.** Up to 7 degrees was tested. A page at 10 degrees with little text came out empty, with a warning.
5. **Arabic is weaker than English.** Expect about one wrong word in ten on a good scan. Some Arabic words come out as short Latin nonsense. Vowel marks, decorative fonts and tightly joined letters make it worse. Search with several words, and check quotes against the original.
6. **Numbers are never certain.** One wrong digit in an amount, date or account number gives no sign. Check every number that matters.
7. **Tables on scanned pages become aligned text**, not real tables. Arabic tables are not rebuilt.
8. **Handwriting, signatures, tick boxes, formulas, barcodes and QR codes** are not read.
9. **Pictures on digital PDF pages** are not read, for example a chart next to text. Pictures in Word, PowerPoint and Excel files are.

### 4.5 Getting better results

| Action | Effect |
|---|---|
| Scan at 300 dpi, grey, straight, with the glass clean | The largest effect of all |
| Hold a phone flat over the page, or use a scan app | Shadows are no problem. Strong perspective, folds and blur are |
| Switch off "searchable PDF" on a poor scanner | DocWeb reads the page itself |
| Add the language of your documents | See 4.6 |
| Raise `ocr: dpi` to 400 for tiny print | Slower. Little effect on normal pages |
| Raise `ocr: low_confidence` to 85 | More pages are offered for checking |

After a change, restart the worker and convert the documents again (**Convert again** on a document, or the command `reprocess`).

### 4.6 Other languages

Tesseract has models for more than 100 languages.

1. In the `Dockerfile`, add the Debian package, for example `tesseract-ocr-deu` for German or `tesseract-ocr-fra` for French.
2. Build the image again.
3. In `ftc.yaml`, set `ocr: languages: eng+deu`. Use few languages, because each one costs time and adds confusion.
4. Update the app and convert the affected documents again.

Search works with every language that puts spaces between words. The search index does not split Chinese, Japanese or Thai into words, so searching them is poor. The language filter, the split of two columns and the repair of text layers know only English (Latin letters) and Arabic.

Better but slower models exist (`tessdata_best`). To try them, put the `.traineddata` files over the ones in the image. This was not tested with DocWeb.

## 5. Other file formats

| Format | Read by | Kept | Lost |
|---|---|---|---|
| PDF | Poppler | Text, pages, simple layout | Pictures, form logic, comments, attachments |
| docx, odt | pandoc, charts and page headers by own code | Headings, lists, tables, links, footnotes, text in pictures. From docx also charts as tables, and at the end the words at the top and bottom of the pages, once each | Pictures without text (marked `[image]`), text boxes in part, page numbers, comments |
| doc | own reader | Text, headings with a built-in style, tables, footnotes, comments, text boxes, words at the top and bottom of the pages | Pictures and the text in them, page numbers, lists as plain lines, macros (never looked at). Files from before Word 97 |
| rtf, html, htm | pandoc | Text and simple structure | Styles, scripts |
| xlsx, xlsm | openpyxl | Every sheet as a table, stored results of formulas, text in pictures, charts as tables | Formulas, macros (never run), content beyond 100,000 rows or 100 columns per sheet or 20 MiB of text per workbook (a warning is given) |
| xls | xlrd | Every sheet as a table, dates as dates | The same, also charts and pictures |
| pptx | own reader | Slides in the order of the show, also hidden ones, tables, charts as tables, speaker notes, text in pictures | SmartArt, comments, order of text boxes on a slide can differ |
| ppt | own reader | Text of every slide in the order of the show, speaker notes | Pictures, charts. The cells of a table come one per line. Files from before PowerPoint 97 |
| eml | Python | From, To, Cc, Date, Subject, text, names of attachments | The content of attachments |
| png, jpg, jpeg, jfif, tif, tiff, bmp, gif, webp, jp2 | Tesseract | Text, every page of a tif | Everything that is not text |

**Wrong endings.** Many files named `.doc` or `.ppt` hold another format. DocWeb looks at the content and reads docx, pptx, xlsx, rtf and html under these names too.

**Not converted, but listed as a problem:** xlsb, msg, pages, numbers, key. Save them in a current format.

**Not seen at all:** every other type, for example txt, md, csv, zip, dwg, heic, mp4. They do not appear anywhere in DocWeb.

An Excel file made by a program that never calculated it holds no results, so its formula cells are empty. Open and save it once in Excel.

Charts: up to 100 per document and 1,000 rows each, with a warning when there is more. A part of an Office file that DocWeb reads itself may have 8 MB, and one that declares its own XML entities is refused.

Limits: 300 MB for a file (`max_file_mb`), 500 MB for the unpacked content of an Office file (`max_unzipped_mb`), 600 seconds for every single tool call (`per_file_timeout`), 7200 seconds for all tool calls of one document together (`per_document_timeout`). A PDF that runs out of time keeps the pages read so far, and its later pages get only their digital text with a warning. A tool that prints more than 256 MB is stopped. A file starts only when its snapshot and 256 MB for page images fit in the worker's temporary space beside the files already being converted, otherwise it waits for them without counting as a failed try. Office files stop reading their pictures when the time runs out and say so. Settings are checked when the worker starts: a value of the wrong type or out of range stops it with a message that names the setting.

## 6. Data, register and search

### 6.1 Where everything is

| Place | Content | Can be rebuilt? |
|---|---|---|
| Beside each original | `<name> - Full Text.md` | Yes, except copies made by people |
| `TextLibrary/<collection>/...` | The same copies, plus `_CATALOG.md`. A collection can have another place, see 6.6 | Yes |
| `TextLibrary/README-for-AI.md` | Explains the library to AI tools | Yes |
| `TextLibrary/_Retired/<date>/` | Copies of deleted documents | **No** |
| `TextLibrary/_Reports/` | Daily reports | No |
| `<DocWeb folder>/config/` | `ftc.yaml` with dated backups, plus `compose.yaml` for source builds | Restore from backup |
| `<DocWeb folder>/register/register.db` | One row per document, events, state | Mostly. History is lost |
| `<DocWeb folder>/register/search/*.db` | One search index per collection | Yes |
| `<DocWeb folder>/control/control.db` | Users, sessions, requests, audit trail | **No** |
| `<DocWeb folder>/logs/` | Log per month, reports, `worker-errors.jsonl` with every error, the same one after 20 times in short (5 MB and the 5 MB before) | No |
| Beside `control.db` | `web-errors.jsonl` and `web.log` of the web page, `error-log-codes` for the codes in a log without names. In a normal installation this is the volume `setup`, so Delete removes them | No |
| `<DocWeb folder>/certs/` | Certificate and key of the web page | By making new ones |
| `<DocWeb folder>/updates/` | Copies of settings and databases before each update, received packages, the undo command | No. Needed to go back if the database format changed |

When the web page changes collections, DocWeb writes `ftc.yaml` again. The settings stay, the comments in the file do not. The dated backup beside it keeps them.

### 6.2 The register

`register.db` is an SQLite database with the tables `files`, `runs`, `events` and `state`. The row of a file holds its path, size, time, SHA-256, state, engine, pages, OCR pages, languages, warnings, the place and hash of both copies, who made the copy (`ftc` or `manual`), tries and last error. Keep other programs away from it, or open it read-only.

### 6.3 Identity of a document

A document is known by **collection + path inside the collection**, and recognised after a move by its **SHA-256**. Consequences:

- Moving or renaming inside a collection keeps the copy.
- Moving to **another collection** is a deletion in one and a new document in the other.
- Moving **and** editing a file before the next scan looks like a deletion and a new document.
- The same file in two folders is converted twice, and both are shown as identical.

### 6.4 Changing the folders of a collection

A collection that started with **one** folder stores its documents without a folder label. When a second folder is added, every path would change, so DocWeb stops that collection until you confirm the new paths:

1. Press **Pause** on the System page.
2. In `ftc.yaml`, change `path: A/One` to `paths: [A/One, B/Two]`. Restart both containers.
3. Look at the plan. Nothing is changed yet:
   ```sh
   docker exec docweb-worker python3 -m ftc migrate-register
   ```
4. Carry it out. The databases are copied to `register/backups/` first:
   ```sh
   docker exec docweb-worker python3 -m ftc migrate-register --confirm
   ```
5. Press **Resume**.

Adding a third or later folder needs none of this and works on the web page. If you expect more than one folder, give the collection two from the start, or make a collection for each folder.

### 6.5 The text copy

```markdown
---
source_file: "Contract No. 12-2026 Office cleaning.pdf"
source_folder: "Documents/Contracts/2026"
source_smb_path: "\\\\192.168.1.50\\Documents\\Contracts\\2026\\Contract No. 12-2026 Office cleaning.pdf"
collection: "Contracts"
source_sha256: "4643871413c4..."
source_size_bytes: 1204
source_modified: "2026-12-17T02:11:39+00:00"
processed_at: "2026-12-31T02:12:03+00:00"
processor: "ftc 1.17.1"
extraction: "pdftotext, pdftotext 22.12.0, tesseract 5.3.0, pandoc 2.17.1"
page_count: 2
ocr_pages: []
languages: [eng]
status: "success"
warnings: []
authority: "The source file is authoritative. This copy is for search and reading only."
---

# Contract No. 12-2026 Office cleaning - Full Text

### Page 1 of 2

Contract No. 12/2026 for office cleaning
...
```

`processor: "ftc ` must start the processor field inside the header. A quotation in the body does not count. If the register has no previous copy hash, DocWeb saves the existing marked copy in `_Retired` before writing. A file without it is treated as made by a person. If you edit a DocWeb copy, **remove the whole header**, and your version is kept in its place for good. If you leave the header, or if you change the copy in the Text Library, your version moves to `_Retired` as `(edited copy) <name>` when the original changes or moves. Nothing is lost, but you must look for it there. `validate` reports edited copies.

Special cases in names: two documents that differ only in type get `Plan.pdf - Full Text.md` and `Plan.docx - Full Text.md`. Very long names are shortened to 240 bytes with a short code.

### 6.6 The place of the second copy

Each collection can keep its second copy in a folder of the shares instead of the Text Library. [GUIDE.md](GUIDE.md), section 2, has the steps. How it works:

| Part | Detail |
|---|---|
| `library_at` in `ftc.yaml` | The place you want, relative to the shares. Empty is the Text Library |
| `library_at:<collection>` in the table `state` | The place where the copies are now. It changes only after every copy was moved |
| `library_moving:<collection>` | Places that may hold copies while a move runs. After a stop, DocWeb looks in all of them and goes on |
| `library_past:<collection>` | Earlier places. They still hold `_Retired` copies, which the web page can show |
| `library_path` of a document | Unchanged: the path inside the place, `<collection>/<subfolders>/<name>` |
| Before a move | Both places must be reachable and writable, and no different file may have the name of a copy. Otherwise nothing is moved |
| While a place is out of reach | The collection is neither scanned nor converted, so no copy is written elsewhere and no document counts as deleted |

Versions before 1.10.0 do not know the setting. Go back to the Text Library on the Folders page before you go back to such a version. If you forgot, install 1.10.0 or later again, or move the collection's folder from its place into the Text Library by hand.

### 6.7 Search

Every page of every document is one entry in an SQLite FTS5 index. Before storing and before searching, text is brought to one form: compatible letter forms, lower case, no accents, no Arabic vowel marks, and one form for the variants of alef, yaa and taa marbuta.

| You type | It finds |
|---|---|
| `lease deposit` | Pages that hold both words |
| `"return of the deposit"` | The exact phrase |
| `lease OR rent` | Either |
| `lease NOT car`, `lease -car` | The first without the second |
| `(lease OR rent) deposit` | Groups |
| `rent*` | rent, rental, rented |
| `3500` | 3500 and 3,500, also in Arabic digits |

Results are ordered by BM25, a standard measure of how well a page fits. The best 100 pages per collection are considered and the best 200 are shown, grouped by document, with file name matches on top. A notice identifies capped results. The first four passages per document link to the reader. All matches for one document are available in page order, 100 at a time. Suggestions use the selected collection and current access rights.

The register state holds a pending mark before writing conversion results and a source hash after the collection index commits. Search labels older or pending text. At startup the worker replays pending updates from verified copies. Validation compares the number of searchable pages with the copy.

The reader loads one bounded section at a time. Plain text downloads stream from the open file. The server accepts 16 simultaneous request threads and returns HTTP 503 when busy.

**File types** are compared with the ending of the path inside the query, so the limit of 100 pages counts only pages of the chosen types. Measured with 160,000 made-up pages: 0.2 seconds, with and without a type.

Not possible: word forms (`lift` does not find `lifts`, use `lift*`), meaning or synonyms, spelling mistakes, words that are spread over two pages, the middle of a word, filters by date or amount, and saved alerts.

## 7. Connected documents

Connections are worked out with fixed rules when a page is opened. Nothing is stored and nothing is guessed by AI.

| Shown as | Rule |
|---|---|
| Mentions, Mentioned by | The text holds the number from the other document's file name, with a year, for example `No. 12/2026` or `57/2026`, or its full file name without the ending, if that has at least three words and 14 characters |
| Identical files | Same SHA-256 |
| Other editions | Same file name apart from numbers, dates and words such as final or v2 |
| Similar content | At least four of the 20 most telling words are shared. The words are shown |

**Name files with their number.** A number up to 12 beside a year could be a month, so it counts only after a word such as No., Ref. or Notice. `Contract No. 12-2026 Cleaning.pdf` works. `Contract 12-2026 Cleaning.pdf` does not. `Scan0001.pdf` can never be recognised by name.

Readers see connections only to documents they may open.

## 8. The web application

### 8.1 Pages

| Address | Who | Content |
|---|---|---|
| `/setup/code` | before setup | Check the latest web log code. Ten wrong codes block attempts for five minutes |
| `/setup` | setup cookie | Choose folders and create the administrator or reuse existing settings. After setup this leads to sign in |
| `/setup/folders` | setup cookie | List pools and folders under `/mnt`, excluding links, hidden folders and app directories |
| `/login` | everyone after setup | Sign in |
| `/` | users | Search, collections, new documents, own history |
| `/search` | users | Results |
| `/documents` | users | Browse by collection and folder, with filters |
| `/doc` | users | Text, original, or both, connections, file details |
| `/text`, `/original` | users | The plain text, the original file |
| `/connections` | users | Map of one document, editions, identical files |
| `/problems` | users | Everything that needs a person |
| `/guides`, `/guide` | users | Walkthrough, this document and the diagrams, to open or download. Only the files in the list `GUIDES` of `ftc/web.py`, which are part of the image |
| `/folders`, `/folders/add`, `/folders/place` | admins | Collections, and the place of their second copies |
| `/admin`, `/reports` | admins | State, activity, requests, users, audit trail, reports |
| `/test`, `/test/run`, `/test/report` | admins | Test report: the last result, start a test, download without names |
| `/healthz` | no sign in | State for monitoring, without names or counts |
| `/suggest` | users | File names while typing |

There is no public programming interface. The pages may change in any version. For scripts, use the command line or the text files.

### 8.2 Users

Two roles. An **administrator** sees everything and manages folders. A **reader** sees the named collections only. Every request checks the collection again, also for originals.

| Task | Command |
|---|---|
| New user | `docker exec -it docweb-web python3 -m ftc adduser NAME --role viewer --collections "A,B"` |
| New password or other rights | The same command with the same name. It replaces the old entry, so give role and collections again. Open sessions end |
| Stop a user at once | `docker exec -it docweb-web python3 -m ftc disable-user NAME`. `enable-user NAME` allows them again. The name stays in the list for the audit trail |

Signing in with an existing company account (LDAP, Active Directory, single sign on) is not possible.

**Rights of your file shares are not used.** A person without access to a folder on the share can read its documents in DocWeb if you give them the collection. Make collections along the lines of who may read what.

### 8.3 Browser and devices

Current Edge, Chrome, Firefox and Safari. The layout adapts to phones and tablets. Originals are shown in the page for pdf, png and jpg. Others are downloaded. Phones often cannot show a PDF inside a page, use **Open** there.

## 9. Security

### 9.1 What is protected, and how

| Danger | Protection |
|---|---|
| A hostile document attacks the converter | No network, read-only system, few capabilities, time and size limits. It still has write access to the mounted folders |
| Passwords guessed | scrypt hashes, at least 10 characters, 5 wrong tries per user or 30 per address in 5 minutes |
| Stolen database of users | Passwords and session tokens are stored only as hashes |
| Stolen cookie | HttpOnly, SameSite=Strict, Secure with HTTPS (also when signing out), HSTS, valid for 12 hours |
| Forged requests | A token in every form |
| Script hidden in a document | Everything is escaped, a strict Content Security Policy allows no inline script, originals other than PDF are sandboxed |
| Reading outside the folders | Every path is resolved and must lie inside its folder. Symbolic links are refused |
| A disconnected disk | Section 3.1, and the hold when many documents vanish at once |
| Who read what | Audit trail of sign ins, opened documents, originals, searches and requests |

### 9.2 What is not protected

- **Both containers run as root**, with most rights removed. The worker can read and write everything in the mounted folders. The normal installation therefore exposes every pool to a compromised worker. The optional limited install form offers two ways to reduce access. The whole folder of the shares is convenient, because folders are then chosen in the web page. A document that takes over the worker could then damage everything in it, and a person who takes over the web page could read everything in it. A list of single folders limits both. Take regular snapshots in both cases. A folder mounted with `:ro` cannot be written by anyone in the container. Its collection then needs "Write a text copy next to each original" switched off.
- **The Text Library and the copies beside the originals are plain files.** Whoever can open the share can read them. The rights of the Text Library share, and of every folder you chose for second copies, are your most important setting.
- **Copies beside originals** inherit what your file system gives new files in that folder. Check the rights of one new copy in a sensitive folder after installation.
- **Data on the disk is not encrypted** by DocWeb. Use an encrypted dataset or disk.
- **An administrator of the machine** can read everything.
- **No two-factor sign in, no single sign on.** Do not put DocWeb on the internet. For access from outside, use a VPN.
- **The audit trail can be changed** by someone with root rights on the machine, and it grows without limit. It holds search words and file names, which can be personal data. Decide how long you keep it.
- **DocWeb was not examined by an outside security firm.**

### 9.3 Deleting personal data

When an original must be erased, also erase its library copy, its entry in `_Retired`, and the copy beside it. Snapshots, the register, events, reports and the audit trail can still hold its name. DocWeb has no button for this, because it never deletes.

## 10. All settings

In `config/ftc.yaml`. Restart the worker after a change. "Preset" is the value in the file that the setup writes.

| Setting | Preset | Meaning |
|---|---|---|
| `company` | your answer | Name on the sign in page and in the menu, up to 60 characters |
| `shares_root`, `library_root`, `state_dir` | `/shares`, `/library`, `/state` | Places inside the container. Change them only without containers |
| `smb_host` | your answer | Computer name in the Windows paths that users copy |
| `shares_host_root` | your answer | Folder of the shares on the machine itself, for the Compose lines on the Folders page |
| `timezone` | your answer | For times and windows. Also set `TZ` in `compose.yaml` |
| `workers` | 2 | Documents converted at the same time |
| `scan_minutes` | 15 | Time between scans |
| `settle_seconds` | 120 | How long a file must be unchanged |
| `ocr_window` | `21:00-07:00` | When large OCR jobs run |
| `ocr_daytime_max_pages` | 5 | Pages per document by day, including pages in embedded pictures and fallback OCR for damaged text or Arabic columns. Unknown counts wait until night. 0 disables all daytime OCR |
| `report_time` | `07:00` | Daily report |
| `per_file_timeout` | 600 | Seconds for one tool call |
| `per_document_timeout` | 7200 | Seconds for all tool calls of one document together |
| `max_attempts` | 3 | Tries before a document counts as failed |
| `max_file_mb` | 300 | Larger files are not read |
| `max_unzipped_mb` | 500 | Larger Office content is not read |
| `ocr: languages` | `eng+ara` | Tesseract languages |
| `ocr: dpi` | 300 | Resolution for OCR |
| `ocr: min_chars` | 40 | Pages with fewer characters are read by OCR |
| `ocr: low_confidence` | 70 | Below this, a warning is given |
| `require_mounts` | true | Refuse folders that are not mounted |
| `orphan_beside` | `retire` | `keep` leaves the copy beside a deleted original in place |
| `retire_guard_min`, `retire_guard_ratio` | 10, 0.2 | Hold when more than 10 documents **and** more than 20% vanish at once |
| `retire_guard_max` | 25 | Hold in any case when more than this many vanish at once |
| `health_max_age_minutes` | 15 | Age at which a missing sign of life is reported |

Each entry of `collections` has `name`, `path` or `paths`, `beside`, `library`, `library_at` and `exclude`. See [GUIDE.md](GUIDE.md), section 2.

Environment variables: `FTC_CONFIG` (place of the settings file), `FTC_PORT` (8095), `FTC_TLS_CERT`, `FTC_TLS_KEY`, `TZ`. With `FTC_ADDRESS` the worker makes folders, settings and certificate at the first start (`ftc/first_start.py`), from `FTC_ADDRESS`, `FTC_COMPANY`, `FTC_SHARES` and `TZ`, and never overwrites them later. The web page then waits for them and never starts without HTTPS. `deploy/install-limited.yaml` uses this. Normal setup records the chosen locations instead of relying on the container defaults in the table.

## 11. Speed and sizing

Measured on an ordinary laptop, one page at a time:

| Work | Time |
|---|---|
| Digital page | Far below a second |
| Clean scanned page | 1.5 seconds |
| Page that must be turned or straightened | 2.5 to 3 seconds |
| Blurred or very noisy page | 4 to 13 seconds |

Processors in small NAS devices can be several times slower. Measure 20 of your own pages before you plan.

**Estimate for the first run:** scanned pages x seconds per page / `workers`. Example: 10,000 scanned pages at 3 seconds with 2 workers take about 4 hours. At 13 seconds they take about 18 hours. With the default settings, documents with more than 5 scanned pages run only in the 10 hours of the night window, so spread the estimate over nights, or widen `ocr_window` for the first run.

| Resource | Advice |
|---|---|
| Processor | Each worker job uses one core. Set `workers` no higher than the cores you can spare, and raise `cpus` in `compose.yaml` with it |
| Memory | The limits are 3 GB for the worker and 512 MB for the web page. Tesseract used about 130 MB for an A4 page at 300 dpi. Very large drawings need more |
| Web memory | Originals stream to the browser. Text copies are loaded into memory. Several people who open files of hundreds of MB at once can reach the 512 MB limit |
| Disk | The text exists twice (beside and library) and again in the index. This is small compared with scans |
| Disk type | Put the DocWeb folder on an SSD. Documents can stay on hard disks |
| Graphics card | Not used |

Designed for one office: tens of users and up to some tens of thousands of documents. There is no measured upper limit. The register and the scan work in one process on one machine, and DocWeb cannot be spread over several machines.

## 12. Platforms other than TrueNAS

### 12.1 What every platform needs

1. Linux containers with **Docker Compose v2**, or Linux itself with Python 3.11 or newer.
2. A 64-bit processor. amd64 is tested. The base image and the Debian packages also exist for arm64, so it should build there, but this was not tested. 32-bit is not supported.
3. The documents as **ordinary files** that this machine can open.
4. The DocWeb folder on a **local disk**. SQLite needs dependable file locking, which network shares often do not give.
5. A file system with atomic rename and hard links, file names up to 255 bytes, and real modification times.

### 12.2 Overview

| Platform | State | Remarks |
|---|---|---|
| TrueNAS 24.10 and newer | Made for this | [INSTALL.md](INSTALL.md) |
| TrueNAS SCALE 24.04 and older | Not supported | Its apps use Kubernetes, not Compose. Update first |
| TrueNAS CORE | Not supported | FreeBSD has no Linux containers. Use a Linux virtual machine |
| Linux without containers | Program tested this way, service files not | 12.5. All development tests run like this |
| Linux server with Docker | Should work | 12.4. The simplest choice outside TrueNAS |
| Synology with Container Manager | Should work | 12.6. DSM 7.2 and newer, models with Container Manager |
| QNAP with Container Station 3 | Should work | 12.7 |
| Unraid | Should work | 12.8 |
| OpenMediaVault, Proxmox with a Linux VM | Should work | As Linux with Docker. In Proxmox use a virtual machine, not the host |
| Windows with WSL 2 | Should work | 12.9. Good for trying it or for one person |
| Windows without WSL | Not supported | Not developed or tested for it |
| macOS with Docker Desktop | Should work | 12.10. Good for trying it |
| Podman | Perhaps | 12.11 |
| Kubernetes | Not provided | 12.11 |
| Raspberry Pi 4 or 5, 64-bit | Perhaps | arm64, untested. OCR will be slow |
| Cloud server | Possible | Only behind a VPN. Your documents must then be there too |

"Should work" means: DocWeb uses nothing that is special to TrueNAS for this, but nobody has confirmed it. Please try it with a folder of test copies first.

### 12.3 What changes outside TrueNAS

| TrueNAS | Elsewhere |
|---|---|
| `midclt call app.create` | `docker compose -f compose.yaml up -d` |
| `midclt call app.update` | The same command again |
| Button and notes on the app page (`x-portals`, `x-notes`) | Ignored. If a tool complains, delete both blocks |
| `/mnt/tank/...` | Your own path. The setup script fills it in everywhere |
| Snapshots of a dataset | Your own backup |

All promises, pages and commands are the same on every platform.

**Without Python on the machine**, build the image first and run the setup inside it. Replace `/mnt/user` by the folder that holds both your shares and the future DocWeb folder. It must be the same path on both sides:

```sh
docker build -t docweb:1.17.1 .
docker run --rm -it -v "$PWD":/package:ro -v /mnt/user:/mnt/user docweb:1.17.1 python3 /package/deploy/setup.py
```

### 12.4 Linux server with Docker

Install Docker Engine with the Compose plugin from your distribution or from Docker. Follow [INSTALL.md](INSTALL.md), steps 1 to 3 and 5. In step 4 use:

```sh
docker compose -f /srv/docweb/config/compose.yaml up -d
```

- **A file share from another server** (SMB or NFS) can be mounted on the host and then used as a folder. Mount it before Docker starts. If it drops out, DocWeb sees an empty or missing folder and stops without harm. Scans over the network are slower. With NFS, `root_squash` takes away the rights that the containers need.
- **SELinux** (Fedora, RHEL and relatives) can block the folders. Add `label=disable` to the list `security_opt` in `compose.yaml`. Do not use `:Z` on shared document folders, because it changes their labels.
- **Firewall:** Docker opens published ports past `ufw`. The source installation binds the configured address. Normal `install.yaml` publishes on all addresses.

### 12.5 Linux without containers

For Debian 12 or newer and Ubuntu 24.04 or newer. You lose the separation by containers, so systemd takes over part of it.

```sh
apt install poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-ara pandoc python3-yaml python3-openpyxl python3-xlrd
useradd --system --home /var/lib/docweb --create-home docweb
mkdir -p /opt/docweb /var/lib/docweb/config && cp -r ftc /opt/docweb/
cp deploy/ftc.yaml /var/lib/docweb/config/ftc.yaml && chown -R docweb: /var/lib/docweb
```

In `/var/lib/docweb/config/ftc.yaml` set:

```yaml
shares_root: /srv/shares                    # holds the folder Documents
library_root: /srv/TextLibrary
state_dir: /var/lib/docweb
shares_host_root: /srv/shares
require_mounts: false                       # keep it true if every share is a mount of its own
```

`require_mounts: false` removes one of the protections against a disconnected disk. The checks for a missing or empty folder and the hold for many vanished documents stay.

The user `docweb` needs write access to the Text Library and, for copies beside the originals, to the document folders.

`/etc/systemd/system/docweb-worker.service`:

```ini
[Unit]
Description=DocWeb worker
RequiresMountsFor=/srv/shares

[Service]
User=docweb
WorkingDirectory=/opt/docweb
Environment=FTC_CONFIG=/var/lib/docweb/config/ftc.yaml OMP_THREAD_LIMIT=1
ExecStart=/usr/bin/python3 -m ftc worker
Restart=always
PrivateNetwork=yes
PrivateTmp=yes
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=/srv/shares /srv/TextLibrary /var/lib/docweb

[Install]
WantedBy=multi-user.target
```

`/etc/systemd/system/docweb-web.service` is the same with these differences:

```ini
[Service]
Environment=FTC_CONFIG=/var/lib/docweb/config/ftc.yaml FTC_TLS_CERT=/var/lib/docweb/certs/docweb.crt FTC_TLS_KEY=/var/lib/docweb/certs/docweb.key
ExecStart=/usr/bin/python3 -m ftc.web
PrivateNetwork=no
ReadWritePaths=/var/lib/docweb/control
```

Here the web page listens on **all** addresses of the machine. Limit port 8095 with the firewall. Create the folders `certs` and `control` and the certificate as in [INSTALL.md](INSTALL.md), step 3, then:

```sh
cd /opt/docweb && sudo -u docweb FTC_CONFIG=/var/lib/docweb/config/ftc.yaml python3 -m ftc adduser NAME --role admin
systemctl enable --now docweb-worker docweb-web
```

The two service files were written for this document and have not been tested on a live server. The program itself runs this way in every development test.

### 12.6 Synology

- Needs DSM 7.2 or newer with **Container Manager**. Not every model offers it. Look in Package Center.
- Paths start with `/volume1/`, for example shares `/volume1`, documents `/volume1/Documents`, DocWeb folder `/volume1/docker/docweb`.
- Run the setup and the build over SSH with `sudo`. Then start it with `sudo docker compose`, or in Container Manager as a **Project** from `compose.yaml`.
- Some models refuse the processor limit with a message about the CPU CFS scheduler. Then delete the two `cpus:` lines.
- Synology's index folders `@eaDir` and `#recycle` are skipped already.
- Copies made by the container belong to root. If users cannot open a copy, check the rights of the folder.

### 12.7 QNAP

- Needs **Container Station 3**. Paths look like `/share/Documents`. On many models this is a link to a longer real path such as `/share/CACHEDEV1_DATA/Documents`. Use the real path (`readlink -f /share/Documents` shows it).
- Build over SSH, then make an **Application** from `compose.yaml` in Container Station. If its check complains about `x-portals` or `x-notes`, delete both blocks.

### 12.8 Unraid

- Docker is built in. For Compose install a Compose plugin from Community Applications.
- Unraid has no Python of its own. Use the setup inside the image (12.3) with `/mnt/user`.
- Put the DocWeb folder on the cache pool, for example `/mnt/cache/appdata/docweb`, because SQLite works badly on the merged `/mnt/user` path. Use the same path for the `/state` lines in `compose.yaml`.
- The scan every 15 minutes can keep array disks awake. Raise `scan_minutes` to let them sleep.

### 12.9 Windows

Use WSL 2 with Ubuntu, and Docker Desktop with WSL integration or Docker Engine inside Ubuntu. Do everything **in the Ubuntu window**, not in PowerShell.

- A Windows folder `C:\Data` is `/mnt/c/Data` there. Answer the setup with Linux paths.
- For this computer only, give `127.0.0.1` as the address, and open `https://localhost:8095`.
- Put the DocWeb folder **inside Linux**, for example `/home/you/docweb`, for speed and safe databases. The Text Library can be on `C:`.
- A copy that is open in a Windows program can refuse to be replaced. DocWeb tries again by itself.
- Windows must be on and WSL running, so this is no server for an office.
- Files from OneDrive or SharePoint must be kept on the device. "Online only" files would be downloaded one by one or fail.
- Docker Desktop has its own licence terms for companies. Check them.

### 12.10 macOS

Docker Desktop, with the folders allowed under its file sharing settings. Paths start with `/Users/`. Python 3 from Apple's command line tools or python.org is enough for the setup. Use `127.0.0.1` as the address. Mac files with an accent in the name are stored in a split form, which can confuse searching by file name.

### 12.11 Podman and Kubernetes

**Podman:** use it as root. Without root, the containers cannot read files of other users, so copies and originals fail with "permission denied". SELinux: see 12.4.

**Kubernetes:** no files are provided. Anyone who writes them must keep to this: exactly one worker, both containers on the same node or on storage with dependable locks, no network for the worker through a NetworkPolicy, and `strategy: Recreate` so that two versions never run together.

### 12.12 Documents that are not files

| Source | Way |
|---|---|
| SharePoint, OneDrive, Google Drive, Dropbox | Synchronise to a folder with the tool of the service. DocWeb reads that folder and writes copies beside the documents only if `beside` is on. Switch it **off** here, or the copies are uploaded to the cloud |
| Mailboxes | Save messages as `.eml` into a folder. `.msg` from Outlook is not read |
| Document management systems | Only if they can export ordinary files |
| Databases | Not possible |

## 13. Backup, restore and updates

**Back up** the originals as always, and the DocWeb folder every day, at least `config` and `control`. Back up the Text Library, and other places of second copies, if you care about `_Retired`.

A snapshot of the file system is a safe copy of the databases. If you copy files one by one, stop both containers first.

For normal setup also preserve the live `setup` volume. Restoring the saved user database requires a fresh volume and **Use these settings**. Keep the original volume backup until verified.

**Restore** only after confirming both services have stopped. For an update backup use the named recovery procedure in [INSTALL A4](INSTALL.md). Keep the current set separately. Clear all sessions and pending commands after any control database restore, including a snapshot recovery. Review user rights before reopening access. Then run `python3 -m ftc check-db` and **Check all copies**.

**Start with an empty register:** possible at any time. Existing DocWeb copies are written again, copies made by people are recognised and kept. The time for all OCR is needed again.

**YAML updates** keep the existing YAML. Before going back, check image support for `FTC_SETUP` and database compatibility. For recovery follow [INSTALL A4](INSTALL.md). The web service waits for the worker version. The worker records pending, complete and healthy steps in `config/updates.jsonl` and resumes an interrupted attempt using `config/upgrade.json`. Both installation methods write `inventory.json` last with the previous version, file names, sizes, SHA256 hashes and completion flag. The host updater stops and checks both containers before backup and again before automatic recovery.

**The certificate** that DocWeb or step 3 made is valid for 825 days. To get a new one, remove both files in `certs/` and restart the app (via YAML), or run the command of step 3 again.

**Update and undo, built yourself:** one command each, see [INSTALL.md](INSTALL.md), "Updates and the way back". How it works:

| Part | Detail |
|---|---|
| `deploy/send.cmd` | On the PC. Packs the folder and sends it over SSH, then starts `update.py` on the NAS. Nothing listens for updates, and DocWeb never looks for them itself |
| `deploy/update.py` | On the NAS, as root. Python standard library, `docker`, and `midclt` on TrueNAS. A copy stays in `updates/update.py` for undo |
| Check of the package | Every file against `MANIFEST.sha256`. This finds damage, not forgery. Use only packages from a source you trust, because an update runs as root |
| Image | One per version, `docweb:<version>`, built new each time so that it has the latest security fixes of Debian 12. The old ones stay. `docweb:stable` points to the newest version. The build moves it last, after all tests, and never to an older version, so TrueNAS can offer the update |
| Change | Only the version in the two `image:` lines of `compose.yaml`. If a release needs more, its changelog says so |
| Stops before any change | Package damaged or older, build failed, settings not readable, too little space, or the app has a folder that `compose.yaml` does not have |
| Counts as working | Both containers run the new version, the worker has reported since the change, the web page answers |
| Databases when going back | Kept, as long as their format is the same. Otherwise the copy from `updates/` is used, after a question. The present state is copied first |
| Record | `config/updates.jsonl`, shown on the **System** page |

**If going back failed too** (for example because Docker itself has a problem):

1. Stop both containers: `docker stop docweb-worker docweb-web`.
2. Put the old version into both `image:` lines of `config/compose.yaml`.
3. Confirm both containers are stopped. For a format change use the named backup from the failure message and the offline recovery command in INSTALL A4. Stop if verification fails.
4. Update the app ([INSTALL.md](INSTALL.md), "Later changes").

**Limits:** `updates/` is on the same disk as DocWeb, so it is no backup. The search index is copied too, which takes space and time in a large library. The containers must be called `docweb-worker` and `docweb-web`, and the images `docweb`. Updates were tested with a simulated NAS, not on a real TrueNAS.

**Uninstall:** Stop and Delete on the Apps page of TrueNAS, see [INSTALL.md](INSTALL.md), "Uninstall". TrueNAS runs `docker compose down --remove-orphans -v`, with `--rmi all` for Remove Images. This removes containers, networks, volumes of Docker and images. `compose.yaml` has no volumes of Docker, only folders of the NAS, and a test keeps it that way. An interruption can leave hidden files beginning with `.ftc-tmp-`. At worker startup DocWeb lists files older than one day in library and collection folders on **Problems**. An administrator can move them to `_Retired` with the prefix `(unfinished) `. Uninstall leaves those files in place.

**Never run two copies** of DocWeb on the same folders.

## 14. Monitoring

`https://<address>:8095/healthz` gives JSON without a sign in:

```json
{"status": "ok", "heartbeat_age_s": 12, "last_cycle_age_s": 340, "paused": false, "version": "1.17.1"}
```

| `status` | HTTP | Meaning |
|---|---|---|
| `ok` | 200 | All is well |
| `paused` | 200 | Someone pressed Pause |
| `attention` | 503 | A held retirement, a refused collection, a collection that needs migration or a folder overdue by more than three scan intervals |
| `stale` | 503 | No sign of life from the worker for 15 minutes |
| `no_register`, `register_error` | 503 | Not started yet, or the database cannot be read |

Each source folder has a last complete scan time and an error field in register state. The worker refreshes its heartbeat during walks and hashing. A recent heartbeat alone cannot clear an overdue scan warning. A reading that gets on can, unless the folder itself has an error. The state `progress` holds the step, the documents being converted and the time of the last real progress. The worker writes it at most every 3 seconds, the Home and Live pages read it.

DocWeb sends no e-mail. Let your monitoring read this address. It does not report single documents that failed. Look at the Problems page or the daily report for those.

## 15. All limitations in one place

| Area | Limitation |
|---|---|
| OCR | Blur, speckles, stamps over text and strong perspective read poorly. Confidence does not show missing text. No handwriting. Arabic about one word in ten wrong on good scans (4.4) |
| OCR | Scanned pages with more than 600 characters of digital text are not read by OCR, without a warning (4.4) |
| Formats | No msg, xlsb, csv, txt. No pictures on digital PDF pages. No attachments of e-mails (5) |
| Tables | Scanned tables become aligned text. Spreadsheet copies stop at 100,000 rows including the header and 100 columns per sheet, with 20 MiB of UTF-8 text per workbook including picture notes. A warning indicates truncation |
| Languages | English and Arabic out of the box. Others with a new image (4.6). Poor search in languages without spaces |
| Search | No word forms, synonyms, typing mistakes, date filters or alerts (6.7) |
| Scale | One machine, one worker process, one office |
| Speed of change | Scans every 15 minutes, no instant updates |
| Users | Own user list, two roles, managed on the command line, can be disabled but not removed, no LDAP or single sign on, no two-factor sign in |
| Rights | File share rights are not used (8.2) |
| Interface | English only. No API, no plug-ins, no e-mail messages |
| Security | Containers run as root, not for the internet, no outside audit (9.2) |
| Erasure | No function to erase all traces of a document (9.3) |
| Platforms | Confirmed only where 12.2 says so |
| Warranty | None. See [LICENSE](../LICENSE) |

## 16. Using the text with AI tools and scripts

Give the tool **read-only access to the Text Library**, not to the shares. `README-for-AI.md` explains the layout, and each `_CATALOG.md` lists the documents of a collection with state and path of the original.

- Ask the tool to name file and page for each statement. Every page has a heading `### Page N of M`.
- Let it leave out documents whose `status` is `success_with_warnings`, or mark them.
- Remember the limits in 4.4. A tool cannot know that a page was read incompletely.
- **If the AI tool runs in the cloud, the text leaves your network.** DocWeb cannot prevent that. Decide per collection.
- A document can hold text that tries to give orders to an AI tool. Do not give a tool that reads documents the right to send messages or change files.

For scripts, the header of each copy is YAML. For example, all copies with warnings:

```sh
grep -rl --include='* - Full Text.md' '^status: "success_with_warnings"' /mnt/tank/TextLibrary
```

Search from the command line:

```sh
docker exec docweb-worker python3 -m ftc search "lease deposit" --collection "Contracts"
```

## 17. Troubleshooting

| What you see | Reason | What to do |
|---|---|---|
| "The text copies were not moved" | Another file has the name of a copy in the new place | Move that file away, or choose another folder |
| "DocWeb may only read the folder for the text copies" | The worker line in `compose.yaml` ends in `:ro` | Remove `:ro` from the worker line, update the app |
| "Not reachable" or "folder is not on a mounted share" | The folder is not in `compose.yaml`, or the disk is offline | Check both volume lines and the path on the machine |
| "folder is empty but the register lists documents" | The disk or share is not mounted | Mount it. Nothing was changed |
| Documents wait all day | More than 5 scanned pages, or an Office file with more than 5 pictures | They run at night. Or raise `ocr_daytime_max_pages` |
| "sources disappeared at once" | Many documents were moved away or deleted | Check the folder. If it is right, allow the retirement once |
| "register entries do not match" | Folders of a collection were changed | 6.4 |
| A word you can see is not found | Word form, OCR mistake, or a skipped scan | Try `word*`. Open the text. See 4.4, points 1 and 2 |
| A new file does not appear | Type not supported, still changing, hidden or excluded | 5, then **Scan now** |
| "Name is not valid text" | A file name with broken characters | Rename the file |
| Permission denied in the log | Rights, NFS `root_squash`, SELinux, Podman without root | 12.4, 12.11 |
| The web page does not open | Wrong address in `compose.yaml`, port in use, container stopped | `docker ps`, `docker logs docweb-web` |
| Certificate warning | Self-signed certificate | Add `docweb.crt` to the trusted certificates |
| "Too many attempts" | Wrong passwords | Wait 5 minutes |
| `database is locked` | DocWeb folder on a network share, or two copies running | 12.1, 13 |

The log is `<DocWeb folder>/logs/ftc-YYYY-MM.log`. `docker logs docweb-worker` shows the same. For somebody who helps, download the **Error log** under **System** instead: it has both logs, every error and the settings, on request with codes instead of names.

**Test report** under **System** is the first thing to look at when something seems stuck. The web page writes the request `self_test`, the worker answers it from a thread of its own beside the running work, and the web page then reads the register, the logs and the space. A trial that ends the worker is marked and never started again by itself. The result is kept in the memory of the web page only.

## 18. Developing DocWeb

```sh
python3 -m unittest -v tests/test_regression.py
```

229 tests, including two comparisons skipped unless the earlier package is supplied. `tests/test_setup_page.py` checks the setup page over HTTPS with a real worker and web page, a lost Docker volume and a locked pool. The automatic test run also installs the unedited `install.yaml` with Docker. `tests/test_progress.py` checks the progress, taking turns, conversion during a long reading and readings that are cut off. `tests/test_live_page.py` checks the Live page and the counts on Home. All test documents are generated. The tests cover scanning, moving, retirement, all protections, extraction, OCR with turned, crooked and shaded pages, pictures in Office files, search, web access rights, damaged input, time and space limits and the setup script. `tests/test_settings_ci.py` checks the settings rules, the Compose limits, the automatic test runs, the tag `stable` and the release of the install form. `tests/test_whole_pool.py` checks access to a whole folder of shares and datasets that disappear. `tests/test_install_form.py` checks the text the install form writes, with Node if it is there. `tests/test_office_reading.py` and `tests/test_old_office.py` check Office files of today, old Word and PowerPoint files and the second reading after the update, `tests/test_file_types.py` the search by type, `tests/test_error_log.py` the error log and that no name slips into the one without names, `tests/test_test_report.py` and `tests/test_trial.py` the test report and its live trial, `tests/test_whats_new.py` the page What's new and `tests/test_truenas_page.py` the page in TrueNAS.

Rules for changes: every fix comes with a test that fails without it. The tables, the copy mark, the short names of collections and the meaning of stored paths change only with a migration. No new dependencies from outside Debian. No inline scripts or styles, because the page policy blocks them.

Why the program is called `ftc` inside: that was its first name, "full text converter". The name stays, so that older copies are still recognised.
