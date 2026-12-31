# Changelog

## 1.17.1 (31 Dec 2026)

**New examples and pictures.**

- The examples in the guides, in the settings template and in the tests are about an office building throughout.
- The screenshots and the two documents under **Guides** were made again.
- The search field on **Home** says "document number".

Nothing to set and nothing to do after the update. No document is read again because of it. Existing installations need no change in the settings or the Compose file. The register format is unchanged. Versions before this one are listed for their history only. Their images are no longer offered.

## 1.17.0 (27 Dec 2026)

**DocWeb tests itself and says where it is stuck.**

- **Test report** under **System**, for administrators. Press **Run the test** and wait, usually less than a minute. Every part gets a verdict: OK, Needs attention, or Stuck or broken, with the reason and what to do.
- It looks at the reading service, the conversion, every collection and folder, failures, the speed of the pages and of search, the space and the last 14 days. It also reads five small made-up documents, one of them as a scan.
- **Download the report** makes one file for somebody who helps you. Files, folders and collections have codes instead of names in it. DocWeb sends it nowhere.
- The test changes none of your documents, copies or settings.

Nothing to set and nothing to do after the update. No document is read again because of it. Existing installations need no change in the settings or the Compose file. The register format is unchanged. You can go back to 1.16.0 by its version number.

## 1.16.0 (26 Dec 2026)

**The guides are inside DocWeb.**

- **Guides** in the menu, for everyone who can sign in: the walkthrough, the technical document and six diagrams. Open them in the browser or download them. They need no internet and always fit the installed version.
- **New diagrams** show how DocWeb works, how folders and collections belong together, what happens to a new file, the parts of the app, the checks in a scan and how a page of a PDF is read.
- The screenshots in the walkthrough are new and show the present pages.
- The walkthrough says more exactly when a new file can be found: usually 2 to 17 minutes after you save it, plus the time to read it.
- Corrected in the guides: when DocWeb holds missing files and asks, where the message stands (on the start page) and the name of its button.

Nothing to set and nothing to do after the update. No document is read again because of it. Existing installations need no change in the settings or the Compose file. The register format is unchanged. You can go back to 1.15.0 by its version number.

## 1.15.0 (23 Dec 2026)

**Finds more, and helps when something goes wrong.**

- **Search by file type.** Type `pdf` or `word` under **File type**, or pick from the list. Several work too, such as `pdf, docx`. Empty means all documents. **Browse** has the same field.
- **Old Word and PowerPoint files,** `.doc` and `.ppt`, are read now, also in Arabic. DocWeb takes up the ones it listed as unsupported by itself. Files from before Office 97 stay unsupported. A `.doc` that is really another format is noticed and read.
- **PowerPoint:** slides come in the order of the show, tables stay tables.
- **Charts** in Word, Excel and PowerPoint: title, names and numbers are in the text now.
- **Word:** the words at the top and bottom of the pages can be found, for example a contract number that stands nowhere else.
- **Old Excel files,** `.xls`: dates are dates and no longer numbers.
- **Error log** under **System**: one file with everything about errors, to keep or to give to someone who helps. Choose with or without the names of your files. DocWeb sends it nowhere. A page that fails shows a number that is also in this file.
- **What's new:** the version number under **System** opens this list, without internet.
- The page in TrueNAS has more notes and a second button for the project. Only new installations show them, because TrueNAS reads them from the YAML.
- The guides show the right way to update in TrueNAS: click the name of the app, do not tick its box. The first page of the project is written for beginners.
- A version is published only after the owner pressed Approve on GitHub.

**After this update DocWeb reads some documents once more:** Word, Excel and PowerPoint files whose copies it made itself. Search keeps the old text until the new one is there. Copies made by hand or edited by a person stay as they are, also when they are edited while the document waits. The originals are not touched. In a large library this can take some hours.

If the new reading of a document fails, the old text stays too. Existing installations need no change in the settings or the Compose file. The register format is unchanged. You can go back to 1.14.0 by its version number. It lists `.doc` and `.ppt` as unsupported again when they change, and copies made meanwhile stay.

## 1.14.0 (22 Dec 2026)

**You can see what DocWeb is doing.** Asked for after the first big installations, where a second collection seemed to do nothing.

- **Live page,** for administrators, view only: **System**, **Live activity**, or **Watch it live** on Home. It shows the documents being converted, each with its running time and for PDFs "page 4 of 12", the collections being read, the last real progress, and a running log. It has no input and no commands.
- **Home shows progress per collection,** for everybody who may open it: "3,120 of 10,000 ready", "about 5 h left", "reading files, 4,300 so far", and how many long scans wait for the night. Time left appears after the reading and at least 20 converted documents over 10 minutes.
- **A new collection no longer stops the work.** Before, all its files were read first, nothing was converted meanwhile, and a restart began that reading again. Now documents join the queue while the rest is being read, conversion goes on beside it, and a restart goes on where it was.
- **Collections take turns,** so two big ones both get on.
- **Requests and changed settings** wait only for the documents being converted at that moment, not for up to 40 of them or a whole reading.
- A notice such as "No progress for 12 minutes" appears when nothing gets on for more than 10 minutes, apart from "Not responding". A long first reading is no longer reported as overdue, and checking all copies no longer looks like a stop.
- The log of **docweb-worker** has one line per collection every 10 minutes of work, with counts only.
- The empty box for the second copy now says that empty means the Text Library.
- The protections against mass deletion and locked datasets also hold when a reading was interrupted.
- `update.py` reads test version numbers and a list of files that was made on Windows. With the list of 1.12.0 it stopped with an error.
- **Easier to see and to hear:** the frame around the chosen button or field and the borders of fields have enough contrast now, and screen readers are told which text is Arabic. On very narrow screens and at 400% zoom the words of the menu are whole.
- The image takes the newest Debian security fixes also for the programs of its base system.
- [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) names the software in the image, its licences and where its source code is.
- Includes 1.13.0, which was published only as a test version. Existing installations need no change. The register format is unchanged. An installation that was updated from 1.12.0 can go back to it by its version number. One that was made new with this `install.yaml` cannot, because 1.12.0 has no setup page. See part A4 of [docs/INSTALL.md](docs/INSTALL.md).

## 1.13.0 (22 Dec 2026)

**Installing needs no editing any more.** Paste `install.yaml` into TrueNAS as it is, press **Open DocWeb**, type the code from the log and fill in one page: folders by clicking, company, time zone, administrator. DocWeb saves the answers itself and the sign in page opens.

- **Know what this allows:** the new `install.yaml` gives DocWeb access to `/mnt`, so technically to every pool and folder on the NAS, whatever the share permissions say. It reads documents only in folders you choose, and writes only text copies and its own files. The part that writes has no network. The data TrueNAS keeps for other apps in `/mnt/.ix-apps` is hidden from it, app data in ordinary folders is not. This replaces the advice in 1.12.0.
- **To limit access,** use `install-limited.yaml`, the `install.yaml` of before. The [install form](https://kingofpathan.github.io/docweb/) now fills in that file.
- **Reinstalling brings everything back.** The setup page finds the settings folder of an earlier installation, also of 1.12.0 and before, and offers its users and collections.
- A new dataset or an unlocked pool appears by itself. The web page is away for a few seconds then, because it starts again to open the pool read only.
- When the pool with the settings is locked, DocWeb says so and waits. When the Text Library is away, nothing is written until it is back.
- `install.yaml` has one small Docker volume. It holds only the place of the settings folder and the live user list, and the settings folder has a copy.
- Installations made with an earlier YAML or with `compose.yaml` go on unchanged. Nothing has to be edited for this update. The register format is unchanged.

## 1.12.0 (22 Dec 2026)

- The [install form](https://kingofpathan.github.io/docweb/) makes the text to paste into TrueNAS. The same page works offline as `install-form.html`. Answers stay in the browser. You can still edit `install.yaml` by hand.
- Give DocWeb the folder that holds the shares once, or list individual folders to limit access. The worker can read and write the whole folder. The web page can read it. Share permissions do not limit this access. Never give DocWeb all of `/mnt`. If your apps have a pool of their own, leave that pool out.
- Only administrators choose folders under **Folders**, **Add a folder**. Only chosen folders are converted. With the whole folder, new folders need no change in TrueNAS. New datasets need one app restart.
- **Admin** shows locked or unmounted datasets. DocWeb holds missing files and retires nothing from those datasets. Unlock or mount them and restart the app.
- This protection also works with single folders. Before, up to 10 text copies of a locked dataset inside a chosen folder could be moved to `_Retired`. The documents themselves were never touched. DocWeb learns the datasets at its first complete scan, so update while all of them are unlocked.
- The settings folder, the Text Library, `_Retired`, snapshots and hidden folders cannot be chosen, also not by pasting their path.
- Existing installations need no change to the Compose file. The register format is unchanged.

## 1.11.1 (21 Dec 2026)

Installing 1.11.0 stopped on newer Docker Compose, as in TrueNAS 25.10.9, with `can't set distinct values on 'pids_limit' and 'deploy.resources.limits.pids'`. The limit on the number of processes is now also written under `deploy`, with the same value: 1024 for the worker, 256 for the web page. All other limits and protections stay as they were. The automatic tests now check both Compose files with Docker Compose itself.

The program does not change. For an app installed with an earlier `install.yaml`: open **docweb**, **Edit**, add the line `pids: 1024` below `memory: 3G` and `pids: 256` below `memory: 512M`, at the same indent, and save. If you changed `pids_limit`, use your own value in both places. With way B, add the same two lines to `config/compose.yaml` before running `update.py`, because it changes only the image lines and checks the file first, then apply it as in INSTALL.md, "Later changes". Settings and register format do not change.

## 1.11.0 (21 Dec 2026)

TrueNAS can now tell you when a new version is out. The program itself and its output do not change.

- `install.yaml` now uses the image `docweb:stable`, a name that always points to the newest version. TrueNAS compares it now and then with the image it runs and shows **Update available** in **Apps**. The **Update** button there loads the new version. Take a snapshot of the DocWeb folder before you press it. See INSTALL.md, A4.
- The build moves `stable` only after all its tests passed, and never back to an older version or to a test version such as `v1.12.0-rc1`.
- To stay on one version, write its number instead of `stable` in the line `x-image`.

An app installed with an earlier `install.yaml` keeps its fixed number. To get the update notice, open **docweb**, **Edit**, and change the number at the end of the line `x-image` to `stable`. The settings, the register format and the build-it-yourself way B do not change.

## 1.10.8 (21 Dec 2026)

Text recognition keeps more of a scanned page. Every fix has a test that fails on 1.10.7.

- Light text on a coloured band, such as slide titles, white table headers and banner titles on screenshots, was often missing. Each page is already read in three ways, and only one of them was kept. Certain words that another reading found in a place where the kept reading has nothing are now added, in their place on the page.
- Labels printed bottom to top in narrow table cells, such as a product name and its code, were lost. Narrow strips that still hold ink after the upright text is read are now read turned a quarter, and their labels are added as one line each.
- A reference number in a letter header could come out as a single wrong letter. Words that the page reading is unsure of, or whose box is far wider than the letters read, are now read again on their own, at most ten per page. The new reading is kept only when it is certain, keeps about as many letters, and keeps a number a number.
- Text recognition takes about 40 percent longer per scanned page.

To bring the new text into copies made earlier, convert the scanned documents again. The settings, the Compose file and the register format do not change.

## 1.10.7 (21 Dec 2026)

Safer behaviour when something goes wrong, found by an outside code review. Every fix has a test that fails on 1.10.6.

- The web page no longer starts without encryption when its certificate or key is missing. It stops with a message that names the missing file. Before, it fell back to plain HTTP. The Secure mark on the sign-in and sign-out cookies and the HSTS header now follow whether encryption is really on.
- Opening the text copy of a document is now written to the audit log, like opening the original. The memory that counts failed sign-ins stays bounded.
- One document now gets two hours in total for all its tools (`per_document_timeout`), not only ten minutes for each tool call. A PDF that runs out of time keeps the pages read so far. Its later pages get their digital text only, and the copy warns where text recognition stopped. A tool that prints more than 256 MB is stopped.
- A large file starts only when it fits in the worker's temporary space beside the files already being converted. Otherwise it waits for them, without counting as a failed try. A file that cannot fit even alone is retried and then marked failed as before. A tool that runs too long is stopped together with anything it started.
- The home page now shows the document being converted while text recognition runs. Before, it showed the previous document or nothing.
- A document that is excluded after it was read is now taken out of search, also while its folder cannot be reached. Convert again, the `reprocess` and `rebuild` commands and register repair leave it alone. Its text copies stay where they are. Removing the exclusion brings it back.
- Settings are checked when DocWeb starts. A wrong value, for example `workers: 0` or a timezone that does not exist, stops the worker with a message that names the setting. A wrong value saved while the web page runs is ignored by the page, which keeps its last good settings.
- Every change is now tested automatically, not only a published version. A publish that stopped halfway can be run again safely.

**Compose file:** this release adds a small init process (`init: true`) that cleans up after stopped tools, a process limit (`pids_limit`) and log rotation (10 MB, 3 files) to both containers. An app installed from `install.yaml` gets them with the new YAML. With `compose.yaml`, use the new file or add the same lines. The settings file gets one optional new setting, `per_document_timeout`. The register format does not change. Copies made by earlier versions stay as they are.

## 1.10.6 (20 Dec 2026)

Arabic text from PDF programs that store wrong letters. Every fix has a test that fails on 1.10.5.

- Some PDF programs embed Arabic fonts with a letter table that names only part of the letter shapes, many of them wrongly. Until now such pages came out garbled and were read by text recognition, which loses words. DocWeb now compares the table with the font itself. When the font proves at least two letters wrong, or finds a stretching stroke named as a letter, DocWeb reads a temporary copy with the corrected table. Tables that the font confirms are left alone, except that a lam-alef written as two letters becomes the one lam-alef character, so its letters no longer come out swapped. The original file is never changed. If the corrected copy cannot be made or read, the original is read as before. In our measurement on real office letters, 68 of 70 known facts were found instead of 65, and most of these pages no longer need recognition at all, so they convert faster.
- Arabic words that the text layer cuts into pieces, for example at a stretching stroke (kashida), are joined again, also in pages with an English and an Arabic column.
- A page with an English and an Arabic column whose signature block and page footer run across both columns is split into its columns again. Before, a page with few words could fall back to the page layout because of those four centered words.

Copies made by earlier versions keep their old form until the document changes. To refresh them now, use `python3 -m ftc reprocess "Collection/path/file.pdf"` with the documents you name, or `python3 -m ftc rebuild --confirm` for all. No change to your settings, Compose file or register format is required.

## 1.10.5 (19 Dec 2026)

Better reading of PDF pages in two languages and of pages set in columns, measured with test documents. Every fix has a test that fails on 1.10.4.

- Pages with an English and an Arabic column whose Arabic text layer is garbled are now read line by line at the place the text layer gives for each line. Lines that text recognition used to skip are kept and the order of the lines stays the same. Centered lines over both columns, such as an email address or a signature, stay whole in their own part.
- Numbers, dates and references on those lines always come from the text layer and are never replaced by a recognition guess. A reference such as 2026/4471 keeps its page order.
- Each recognised line is read twice, at the page resolution and at 400 dpi, and the more certain reading is kept. Pages that need this take longer to convert, in our measurement about 1.4 times as long as with 1.10.3.
- A page where only a centered line was read by recognition is now listed as a recognised page too. The copy says how many parts of lines were read this way, and warns when the Arabic is still unreadable afterwards.
- English pages set in two or more columns of running text, such as annual reports, are now copied column after column instead of as a wide block where the columns run side by side. Tables stay as before: pages with lines between their rows or with rows that start at the same height in every column are not split.
- Numbers in Arabic-Indic digits in an Arabic text layer keep their order. A centered line that recognition could not read also gives the warning now. A dense table without lines, with short cells side by side in three or more columns, is not split into columns.

Two more improvements were tried and left out because they did not pass their measurement: reading the header block of scanned letters line by line (it lost fields on bold headers) and reading scanned tables cell by cell (crooked scans and broken borders moved the cells). Both are open ideas in `research/README.md`.

Copies made by earlier versions keep their old form until the document changes. To refresh them now, use `python3 -m ftc reprocess "Collection/path/file.pdf"` with the documents you name, or `python3 -m ftc rebuild --confirm` for all. No change to your settings, Compose file or register format is required.

## 1.10.4 (19 Dec 2026)

Fixes found by testing. Both fixes have a test that fails on 1.10.3. 1.10.3 was never published, so its changes below are part of this release too.

- Word, OpenDocument and HTML tables with merged cells or several paragraphs in one cell were copied as raw HTML code. They are now plain text tables, one line per row, so search finds the words and the copy is easy to read. Emails written in HTML get the same treatment.
- Spreadsheet copies now keep up to 100,000 rows per sheet instead of 5,000. The limit of 20 MB of text per workbook stays and still gives a warning.

Copies made by earlier versions keep their old form until the document changes. To refresh them now, use `python3 -m ftc reprocess "Collection/path/file.docx"` with the documents you name, or `python3 -m ftc rebuild --confirm` for all. No change to your settings, Compose file or register format is required.

## 1.10.3 (18 Dec 2026)

The rest of the findings of the independent review. Every fix has a test that fails on 1.10.2.

**Text that a person wrote stays safe**

- If someone saves a text copy during an update or move, DocWeb keeps the edit or stops the move. Copy folders need hard link support.
- When you rebuild the register, DocWeb saves earlier text copies in `_Retired` before making new ones. Allow extra space for them. A note that quotes the DocWeb label stays a hand-made note.
- DocWeb checks the size again before conversion. A document that becomes small enough can be processed again.
- After a restart, administrators can move unfinished files older than one day from Problems to `_Retired`.

**Updates and going back**

- Updates keep a checked list of backup files. Undo identifies the backup. Restoring users signs everyone out and clears waiting actions. See INSTALL A4 for YAML updates and B for the host tool.
- The worker log and System page warn if the certificate has the wrong address or expires within 30 days.
- The update tool stops if either service uses different folders or different read-only settings. No change to your settings or register format is required.

**Scans, queue and OCR**

- Daytime text recognition counts pages in pictures and extra attempts to recover damaged text. Unknown page counts wait until night. Set the limit to zero to keep all recognition for the night.
- During a large import, each batch makes room for new arrivals and older documents. Pause lets running documents finish. Home shows administrators the next scan and the oldest wait.
- Home and the health check warn when a folder has gone longer than three scan intervals without a complete scan.
- If a folder check fails, DocWeb records the problem and leaves its missing documents alone until a later scan. It skips links and special files.
- Spreadsheet copies stop at 5,000 rows and 100 columns per sheet, with 20 MB of text per workbook. Look for a warning if part was left out.
- If another file uses the name of a catalog, library guide or daily report, DocWeb checks the first line and saves an unrecognised file in `_Retired`.

**Search and the web page**

- Search warns when a match comes from an earlier version. After a restart the worker restores interrupted search updates from text copies. Validation checks the page count in search.
- Read text copies one page at a time or download the whole text. If all 16 connections are busy, try again shortly.
- Search shows when it limits results. Open all matches for one document to see more pages. Suggestions follow the selected collection and your access rights.
- Search tells you when it could not check a collection.

**Before you install:** folders for text copies need a file system with hard links. ZFS on TrueNAS has them. On a disk without them, DocWeb reports an error and writes nothing, instead of risking an overwrite.

The register and the Compose files did not change. Going back to 1.10.2 needs nothing special. The files in `_Retired` stay.

## 1.10.2 (17 Dec 2026)

Two reviews of 1.10.1, one by its author and one independent, found mistakes. All that could be fixed are fixed, each with a test that fails on 1.10.1.

**Text that a person wrote is never lost**

- Before DocWeb writes or moves a text copy, it looks at the file that is there. If a person edited it or put it there, it moves to `_Retired/<date>/` as `(edited copy) <name>`, and the event list says so. This covers a changed original, a moved original, files in the Text Library and the command `migrate-register`.
- **Replace the hand-made copy** and `--include-manual` keep the hand-made copy in `_Retired` too.
- No move can replace another file any more. If no name is free for a text copy, the document is reported and nothing is written.
- `migrate-register` works when two folders swap their labels.
- The catalogs and the daily report are checked against the library folder like every other file.
- More than 25 missing documents are always held for an administrator, also in a large collection (`retire_guard_max`).

**Web page and users**

- A connection that sends nothing no longer stops the page for everybody.
- Originals are sent in pieces, so a very large file no longer fills the memory.
- A new password ends the open sessions of that user.
- New commands `disable-user` and `enable-user`.
- `adduser` asks for the collections of a reader. Before, a reader without `--collections` saw everything. Check your readers on the **System** page. To give all collections, type `--collections "*"`.

**Other**

- Night OCR starts no new large scan after the end of `ocr_window`. A scan that is being read is finished.
- pandoc runs with `--sandbox`, so a prepared HTML file or e-mail cannot make it read other files.
- If the first start was cut off between certificate and key, both are made again.
- `install.yaml` shows how to mount a folder read-only.
- The workflow uses a fixed version of its GitHub action, and `packages.txt` lists every package in the image.

The register and the Compose files did not change. Going back to 1.10.1 needs nothing special. The files in `_Retired` stay.

## 1.10.1 (17 Dec 2026)

Better guides. The program itself did not change.

- **docs/INSTALL.md, part A,** explains the installation for people who have never installed an app with YAML: the words, where to find your values, every click, how to check the text, and a table for when something does not work.
- The README has the short form in six steps, and says plainly that DocWeb sends nothing outside.
- **SECURITY.md** now lists what DocWeb protects and what it does not.
- `docs/PUBLISH.md` says how to switch on private reporting of security problems.

The register did not change. Going back to 1.10.0 needs nothing special.

## 1.10.0 (17 Dec 2026)

Each collection can keep its second text copy in a place you choose.

- **Folders, Change the place:** open a folder or paste its path. A collection without a place of its own keeps using the Text Library.
- DocWeb moves the copies it listed to the new place, with their subfolders, and converts nothing again. If a different file is already there under the same name, nothing is moved and the page says so. Other files in the old place stay.
- A move that is interrupted goes on at the next scan. While the place cannot be reached or written, that collection waits and an alert is shown.
- A place among watched documents is refused.
- The new setting in `ftc.yaml` is `library_at`. The folder must be in `compose.yaml` for both containers, without `:ro` for the worker.

**Going back to an older version:** first press **Back to the Text Library** for each collection with its own place and wait until the copies have moved. Older versions do not know the setting and look for every copy in the Text Library.

The register format did not change.

## 1.9.1 (17 Dec 2026)

- Examples in the settings, guides and tests are neutral now.
- A test looks for e-mail addresses, office network addresses, folders of persons, keys and hidden data in pictures before anything is published.
- The list of common Arabic words, which tells good text from broken text, holds only general words.
- `docs/PUBLISH.md` starts with a private repository for tests and says what GitHub shows about you. `docs/INSTALL.md` says how TrueNAS signs in for a private image.
- The image is named after the repository, so a private one for tests and a public one never mix.

The register did not change. Documents that are already converted stay as they are.

## 1.9.0 (17 Dec 2026)

Install by pasting YAML into TrueNAS.

- `deploy/install.yaml` for **Apps, Install via YAML**. DocWeb makes its folders, settings and certificate at the first start.
- The first administrator is made in the browser, with a one time code from the log. This also works when you build it yourself.
- A GitHub workflow builds the image, runs all tests inside it and publishes it when a version is released. See `docs/PUBLISH.md`.
- Installed this way, an update is one changed number, and so is the way back. Settings and databases are copied first.
- The image now contains `openssl`.

The register did not change.

## 1.8.1 (17 Dec 2026)

- Setup checks whether the machine has what DocWeb needs, and says what is missing. `deploy/setup.py --check` does only that. Nothing is installed on the NAS itself.
- The build of the image stops if a program or a language is missing.
- Uninstalling on the TrueNAS Apps page is described step by step, and on the app page itself for new installations. Documents, text copies and settings stay.
- Fixed: when the app was stopped while it wrote a text copy, a hidden temporary file could stay in the folder. Stopping is also faster now.

The register did not change.

## 1.8.0 (17 Dec 2026)

Updates from your PC, with a way back.

- `deploy\send.cmd` sends a new version to the NAS over SSH and installs it. With `undo` the version before comes back, with `undo --to` an earlier one.
- A new version that does not start properly is taken back by itself.
- Settings and databases are copied before every change. Old versions and copies are never removed.
- The System page lists the updates.

To come from 1.5.0 or later, use the new command already for this update. The register did not change.

## 1.7.0 (17 Dec 2026)

Better reading of scans. The numbers are in `research/README.md`.

- Every scanned page is read in two ways and the fuller result is kept. Phone photos, shadows, stamps and speckled copies gain most.
- Crooked pages are straightened.
- Fixed: a scan with a short digital line on it, such as a "received" stamp, was taken for a digital page and not read.
- PDF text layers with wrong letters are noticed, and the page is read by OCR instead.
- Scanned tables without lines keep their rows.
- Pictures in docx, odt, pptx and xlsx files are read. Speaker notes of pptx files are included.
- New image types: webp, gif, jfif, jp2. Every page of a tif file is now a page of the text copy.
- New folder `research` with the studied projects, the measurements and the open ideas.

A scanned page takes up to twice as long as before. An Office file with more than `ocr_daytime_max_pages` pictures waits for the night.
The register did not change. Documents that are already converted stay as they are. Use **Convert again** on the ones that read poorly. Images in the new types appear at the first scan.

## 1.6.1 (17 Dec 2026)

- New: technical document and walkthrough with pictures, including measured OCR results and other platforms.
- The setup script also accepts 127.0.0.1 (one computer) and addresses of private networks such as Tailscale.
- Messages about changed folders point to the technical document.
- Corrected in the guide: a failed document is tried again after 10 and 20 minutes.

The register did not change. To update, build the new image and change both `image:` lines.

## 1.6.0 (17 Dec 2026)

First public release.

- Setup script `deploy/setup.py` asks for the company name, the NAS address and the folders.
- The company name appears on the sign in page, in the menu and in the guide for AI tools. Setting `company` in `ftc.yaml`.

Numbers such as FTC-F32 in comments and tests are findings from the time before the first public release.
