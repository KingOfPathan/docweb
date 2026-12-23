# Research notes

What was learned from other projects and measurements, for whoever works on DocWeb next. Started with version 1.7.0 on 17 December 2026. Add new entries at the top of the list in section 6. Nothing here is part of the program or of the image.

## 1. Projects that were studied

The descriptions and pull requests were read. No code was copied.

| Project | What it does | What DocWeb took from it |
|---|---|---|
| [microsoft/markitdown](https://github.com/microsoft/markitdown) | Turns many file types into Markdown for AI tools | Text inside pictures of Office files, speaker notes, limits for pictures |
| [docling-project/docling](https://github.com/docling-project/docling) | Document conversion with layout models | Finding text layers with wrong letters |
| [ocrmypdf/OCRmyPDF](https://github.com/ocrmypdf/OCRmyPDF) | Adds a text layer to scanned PDF files with Tesseract | Straightening crooked pages before reading |
| [paperless-ngx/paperless-ngx](https://github.com/paperless-ngx/paperless-ngx) | Document archive with a web page | Nothing new yet. Its history shows how much users are confused by OCR options, so DocWeb decides by itself |
| [datalab-to/marker](https://github.com/datalab-to/marker) | PDF to Markdown with neural models | Nothing. It needs large models |
| [misraj-ai/qalam](https://github.com/misraj-ai/qalam) | Arabic text from digital PDF files without OCR, with a verdict per page | Put the letters in order first and split ligatures afterwards, otherwise lam-alef comes out swapped. Measured in the research of 20 December 2026 |
| [bio-colab/arafix](https://github.com/bio-colab/arafix) | Repairs broken Arabic text from PDF files (order, presentation forms, wrong encodings) | Nothing yet. Its repair of wrong letters by glyph is switched off for lack of test data, which is the case DocWeb has |
| [copissblog-alt/arabic-ocr-tesseract](https://github.com/copissblog-alt/arabic-ocr-tesseract) | Measured Tesseract settings for Arabic pictures | Enlarge only small text (lines lower than about 22 pixels), do not make the picture black and white first, remove direction marks. DocWeb already removes the marks |

## 2. Pull requests worth reading

| Pull request | Lesson | In DocWeb |
|---|---|---|
| [markitdown 1541](https://github.com/microsoft/markitdown/pull/1541), OCR for embedded pictures and scans | The text of a picture belongs where the picture stands | 1.7.0, as `[image: ...]` |
| [markitdown 2948](https://github.com/microsoft/markitdown/pull/2948), limits for pictures | Limit size and number before reading | 1.7.0, 20 MB for a picture, 50 pictures in a file |
| [markitdown 2951](https://github.com/microsoft/markitdown/pull/2951), limits for PDF | Dense PDF files can use up the memory | Not needed, the tools are separate programs with time limits in a container with a memory limit |
| [markitdown 1499](https://github.com/microsoft/markitdown/pull/1499), aligned tables from PDF | Word positions are enough to rebuild rows | 1.7.0, for scanned tables |
| [docling 4654](https://github.com/docling-project/docling/pull/4654), broken text layers | Too few vowels show that letters are mapped wrongly, in any Latin language | 1.7.0, a simpler test with the same idea |
| [docling 4209](https://github.com/docling-project/docling/pull/4209), too much OCR | Do not replace exact digital text because a drawing crosses it | 1.7.0, OCR must find clearly more words before it replaces digital text |
| [docling 1167](https://github.com/docling-project/docling/pull/1167), turned pages | Turn the page, then read | Since 1.4.2, another way |
| [paperless-ngx 12448](https://github.com/paperless-ngx/paperless-ngx/pull/12448), OCR settings | Few and clear settings | No new setting was added in 1.7.0 |
| [pdf.js 22695](https://github.com/mozilla/pdf.js/issues/22695), `/ActualText` ignored | Some PDF files carry the right Arabic text beside broken glyph text | Checked on the real files of 1.10.5: none had `/ActualText` |
| [pdfminer.six 850](https://github.com/pdfminer/pdfminer.six/issues/850), Arabic ligature order | Splitting a ligature before reordering swaps its letters | Same lesson as qalam |
| [tesseract 2263](https://github.com/tesseract-ocr/tesseract/issues/2263) and [4544](https://github.com/tesseract-ocr/tesseract/issues/4544), reversed Arabic numbers and words | Tesseract itself sometimes returns reversed runs | Cases for the tests of digit order |
| [PyMuPDF 4716](https://github.com/pymupdf/PyMuPDF/issues/4716), unreadable characters | A trace of the drawing shows font and glyph of every character | Not needed, the font tables can be read with the standard library |

## 3. Why MarkItDown itself is not inside DocWeb

- Its OCR plugin does no OCR of its own. It sends every picture to a language model that the user supplies, usually a cloud service. The worker of DocWeb has no network, and confidential pages must stay in the building.
- Such a model can also invent text that looks right. Tesseract makes mistakes, but it does not write sentences that are not there.
- The main package comes from pip with many dependencies. DocWeb uses only Debian packages.
- It converts one file on request. Watching folders, moves, hand-made copies, search and rights are what DocWeb is about.

Its MCP server (`markitdown-mcp`) gives an AI assistant a tool to convert a file. It has no sign in, so it is meant for one computer only.

## 4. Measurements

Pages with known text are made by `bench/make.py` (Windows with Edge, Pillow and numpy) and read by `bench/run.py <package folder>` (Linux). `bench/thresholds.py <package folder>` compares the three ways of Tesseract to separate ink from paper. All results of 1.7.0 are in `bench/results-1.7.0.txt`.

Share of words that are right. Tesseract 5.5.0, made-up pages, so real documents can differ:

| Page | English 1.6.1 | English 1.7.0 | Arabic 1.6.1 | Arabic 1.7.0 |
|---|---|---|---|---|
| Phone photo with shadow and angle | 39% | 100% | 43% | 99% |
| Crooked by 7 degrees | 54% | 100% | 22% | 90% |
| Crooked by 3 degrees | 99% | 100% | 84% | 88% |
| Speckled bad copy | 9% | 80% | 0% | 35% |
| Stamp and lines over the text | 47% | 84% | 64% | 64% |
| Fax | 100% | 100% | 71% | 89% |
| Out of focus | 31% | 30% | 29% | 29% |
| Clean scans, 100 to 300 dpi | 100% | 100% | 89 to 92% | 89 to 92% |

What was found out on the way:

- `thresholding_method=2` (Sauvola) is far better with shadows, photos and stamps, and worse on faint print (53% instead of 100%). Reading both ways and keeping the better one is right in almost all cases.
- `thresholding_method=1` is the only one that reads speckled pages. It is slow on noise (up to 13 seconds), so it is used only when the confidence is below 80.
- The confidence of Tesseract says nothing about missing text. The photo had 94 with 61% of the words missing. The sum of confidence times letters is a good way to compare two readings.
- Counting words instead of letters fails, because broken words count double.
- The skew finder of Tesseract (`--psm 2`) reports 0 for 7 degrees. The slope between the first and last word of each line works for all tested angles.
- Poppler can turn a page by any angle, if the picture is wrapped in a small PDF. No image library is needed.
- The order `eng+ara` or `ara+eng` makes no difference for a whole page. The limit for Arabic is the language model.
- For single lines it does make a difference (1.10.5, raw line mode on real Arabic lines): `eng+ara` found clearly more known facts than `ara+eng` or `ara` alone. Measure again before changing it.

English text recognition with exact answers (December 2026, 1.10.6). Office documents printed to PDF from Word were turned into image-only scans at three qualities and read by DocWeb. The answer is the text of the Word file. Share of its words that DocWeb found, and share of its numbers:

| Scan | Words found | Numbers found | Worst single document |
|---|---|---|---|
| No scan, the digital text of the same PDFs | 98.3% | 99.0% | |
| Clean, 300 dpi | 98.7% | 96.9% | 97.9% |
| Office, 200 dpi, tilted 1 degree, specks | 98.2% | 99.2% | 97.0% |
| Poor, 150 dpi, black and white, tilted 2 degrees | 95.8% | 95.3% | 93.0% |

- On clean and office scans recognition finds as many words as the digital text. The missing 1.5% are mostly Word fields and list numbers that the answer counts differently, not lost words.
- `eng` alone found the same words as `eng+ara` and 0.5 to 2 points more wrong ones. Keep `eng+ara`.
- Scoring note: a pattern that removes headings must not use a dot that matches line ends, or everything after the first heading is thrown away. Report every document, not only the total, because the total hides a bad one.
- What these pages cannot show: photographs on a page give junk text, and table rows on real scans can break apart. Those are the weak points for English.

## 5. Ideas that are still open

| Idea | Why not yet |
|---|---|
| Larger Arabic model (`tessdata_best`) | Must be downloaded and put into the image. Tesseract calls it the most accurate and slowest. Measure on the same line pictures against the current model, Arabic only first |
| Voting between readings word by word | Today the whole line with the higher confidence wins. First measure the ceiling: how many words are right in at least one reading. Only if that is clearly higher than today is voting worth building |
| Plain pdftotext and word boxes side by side | One word that the boxes split was right in plain pdftotext. Match the two between numbers that both have, never replace a whole stretch only because the numbers agree |
| Text height instead of fixed resolution | Render each line so that its letters reach a measured height, instead of 300 and 400 dpi for all. Measure the curve of errors against height first |
| A short list of office words (`--user-words`) | Not measured. Small list first, never a large one |
| Attachments of e-mails, zip files, csv and txt | Not asked for yet |
| Pictures on PDF pages that are mostly digital text | Every page with a photo would need OCR, which takes long in large libraries |
| A connection for AI assistants (MCP) to search the library | Useful, but it needs its own sign in and rights |
| Old text layers from scanners with many small mistakes | No sure way to notice them without reading every page again |
| Out of focus pages and handwriting | Beyond Tesseract. Needs a neural model with a graphics card |
| Barcodes | Debian has `zbar-tools`. Small, if somebody needs it |
| Small Arabic header, footer and signature blocks on two-language letterheads | Read badly beside a logo or stamp, and this is where notice numbers and dates sit. Try reading those regions alone with the Arabic model at a higher resolution. Measure first |
| Scanned tables | Tried in 1.10.5: find the ruled lines in the picture and read each cell alone. Digital tables with lines came out right, scans did not reach the mark (19 of 30 known cells, the mark was 27). Crooked scans, broken borders, shaded header rows and a frame around the page all move the lines. Try straightening the page first and finding lines with a tolerance for gaps |
| Header blocks on scanned two-language letters (number, date, addressee) | Tried in 1.10.5 with bands of ink and raw line mode: one more field found, four lost on bold headers with wide gaps between label and value. Left out |

## 6. Log

- **23 December 2026, 1.15.0: old Word and PowerPoint files.** Three ways were compared: LibreOffice, the small readers in Debian (catdoc, antiword) and an own reader with the standard library.
  - 59 real Word files (kept private), saved as `.doc` by LibreOffice, and what LibreOffice reads from them as the yardstick. Own reader 99.6% of the words with 97 extra words, catdoc 99.6% with 354 extra, antiword 97.5% with 102 extra. The own reader took about 0.01 seconds per file. The yardstick comes from the same program that wrote the files, so files written by Word itself are tested less. Public samples were the check for those.
  - The packages of LibreOffice took 317 MB unpacked. catdoc, antiword and wv have open memory faults in the Debian 12 security tracker. So the own reader was taken.
  - xlrd's reader for the container of these files never ends on a chain of small sectors that leads back to itself. `ftc/oldoffice.py` has its own, with a guard on every chain, and a test with hundreds of damaged files.
  - Not tested on real `.ppt` files, only on public samples and on one made for the tests.
- **23 December 2026, 1.15.0: a second look at MarkItDown.** Its source and test files were read and DocWeb was run on them. Taken as ideas, written new: slides in the order of the show, tables on slides, numbers of charts. Found on the way: pandoc never reads the words at the top and bottom of Word pages. 19 of 57 real Word files have words there that stand nowhere else. Still open: comments in Office files, some kinds of text boxes, Excel files with a misspelt setting (`showZeroes`) that openpyxl refuses, and `.msg`.
- **23 December 2026, 1.15.0: names in the error log.** Replacing 32,000 file names in a text by trying each one took minutes when many names begin with the same word. Now each run of words is looked up in a table, which takes about 2 seconds for the whole file.

- **21 December 2026, 1.10.8: light text on colour and sideways cell labels.** A first look by two models at 60 English pages of a real library (graded against the picture of each page, 49 of 60 usable, all 20 random pages usable) showed two fixable patterns on pages that were otherwise read well. (1) Light letters on a coloured band were dropped. Inverting the page changes nothing, Tesseract handles that itself. The local threshold readings that every page already gets (Sauvola, tiles) had the words, but only one reading was kept. Their certain words (confidence 80 or more, two letters or more) now fill places where the kept reading has no word it is sure of. (2) Labels printed bottom to top in narrow table cells were lost. Turning the whole page does not help, Tesseract turns it back. A second model wrote a detector that looks for ruled cells. It passed its own made-up test and found nothing on the real page. What worked: white out the certain words, find narrow tall strips that still hold ink, read each strip turned a quarter with `--psm 6`, and keep each line as one box so the words of a label stay in order. Measured on the 60 pages against 1.10.7: no words lost on any page, titles, table headers, banner titles and both labels and codes of the sideways table came back, OCR time rose from 244 to 320 seconds (31 percent, mostly the tiles reading that now runs on every page). Known limits: a word read slightly differently by two readings can appear twice, labels printed top to bottom are not tried, and a crooked page that gets straightened is not filled.
- **21 December 2026, 1.10.8: unsure words read again.** After the change above, 53 of the 60 pages were usable. One page lost the reference number in a letter header: the page reading gave one wrong letter in a box as wide as the whole number, with confidence 77. The same box cut out and read as a single line (`--psm 7`) gave the number with confidence 93, and the date beside it read the same. Now words under confidence 70 with two letters or more, and words whose box is wider than their height times their length plus one, are read again alone, up to 10 per page. The new reading replaces the old one only when every word is at confidence 85 or more, it keeps about as many letters, and a number does not lose more than one digit. Without the letter rule, junk tokens on photos became single digits. Without the digit rule, a number became letters. Words another reading already has with certainty are skipped, because gap filling adds them, and re-reading them cut words short. On the 60 pages: the header number came back, about a dozen broken words were mended, one word got a stray letter, OCR time 320 to 345 seconds (244 for 1.10.7). A second model reviewed the code without running it and found 8 points: 4 were fixed (the wrong one of two equal words replaced, boxes of the crooked page used on the straightened one, a number losing digits, Arabic word order in the table fallback), the others are known limits listed above or measured cost.
- **21 December 2026, 1.11.1: PID limit in two places.** The first real install on TrueNAS 25.10.9 stopped: newer Docker Compose treats `pids_limit` and `deploy.resources.limits.pids` as one setting and refuses the file when they differ, and a missing `pids` under deploy limits counts as different. The Compose spec says the two must be consistent when both are set. Both are now written with the same value, so older and newer Compose both accept it. The test workflow runs `docker compose config -q` on both files. Lesson: Python YAML parsing in the tests did not catch it, only Docker Compose itself does.
- **21 December 2026, update notice through the tag `stable`.** TrueNAS 25.10 checks the images of a custom app by tag: it asks the registry for the digest behind the tag and compares it with the image it runs. It does not look for higher version numbers. So a fixed number never shows an update, and a tag that moves does. The build now moves `stable` as its last step, only to the highest plain version tag. A private image needs a valid sign in on the NAS for the check, a public one does not. Rejected: a watcher inside DocWeb (needs the Docker socket or middleware rights, and the worker has no network) and `latest` (moved by habit in many tools).
- **21 December 2026, Sauvola settings on very faded scans: no change.** Tesseract 5.5 exposes `thresholding_kfactor` (default 0.34, normal range 0.2 to 0.5) and `thresholding_window_size` (default 0.33 times the DPI) for the Sauvola reading. A grid of kfactor 0.1, 0.2, 0.34, 0.5 and window 0.15, 0.33, 0.6 on the three most faded pages of the 60-page check: one page gave more certain letters at kfactor 0.1 to 0.2, but the text was junk and the current output already holds its main facts. The other two pages gave nothing readable at any setting. Defaults kept. Very faded scans need a better engine or a better scan, not another threshold.
- **21 December 2026, 1.10.7: failure modes from an outside review.** An outside code review listed fourteen points. Each was checked against the code by two models: twelve held, two held in part, none was wrong. This release fixes the safety and stability points: encryption that fails closed, a time limit for a whole document that keeps a partial copy, a bounded tool output, temporary space shared out between files, settings checks, excluded documents out of search, the document being converted shown on the home page, process limits and log rotation, tests on every change. Measured with made-up scans in a 1 GB temporary space like the NAS: two 236 MB scans fitted side by side (peak 489 MB) and both stopped at a 5 minute limit with every page of digital text kept and the warning in the copy. Two 270 MB scans did not fit together: the second waited and started when the first was done (peak 278 MB). A second model reviewed the changes in four rounds and found 19 real problems, all fixed with tests. Left for later, each needs a decision or a measurement first: how long audit records, events and retired copies are kept, a version number for the database layout, partial downloads of large originals, and a test library of 10,000 to 50,000 documents before the relation and browse pages are changed.
- **20 December 2026, 1.10.6: the font repair inside DocWeb.** `ftc/pdffonts.py` with tests that use a made-up font (class `T37FontMaps`). Reviewed four times by a second model, which found real problems each round. Every finding was fixed or decided by the owner. What the review and the measurements changed compared with the trial:
  - **Repair only with proof.** The trial rebuilt every Arabic font. Now a map is replaced only when the font contradicts at least two of its Arabic letters, or when it names a kashida stroke as a letter. Measured on the real fonts: correct maps had no contradiction at all, broken ones had 2 to 116. A share rule (10% of the letters) was tried and dropped: a broken bold heading font had only 3 of 71 wrong and four facts were lost.
  - **Kashida from the outline.** A glyph that no table explains becomes tatweel only when its outline (tables `head`, `loca`, `glyf`) is a low flat stroke on the baseline: at most 0.2 em high, at least as wide as high. The real kashida glyphs were 0.085 to 0.13 em high and 0.14 em above the baseline. Other unexplained glyphs keep their old entry.
  - **Lam-alef in correct maps.** Some correct maps write the lam-alef glyph as two letters, and Poppler then swaps them. For these the old map stays byte for byte, and only the lam-alef entries are added at its end as the single lam-alef character (U+FEF5 to U+FEFC). Poppler takes the later entry.
  - **Untrusted input.** One work budget per PDF for all font tables, a 16 MB limit per decompressed stream and 64 MB for all object streams, at most 200,000 objects, scanners that only move forward (long digit runs and unclosed blocks once took quadratic time). A font is skipped when its letter table is shared, when one of its objects exists twice (the file was saved again) or sits in a compressed object stream, and when the file is encrypted. If the copy cannot be written or read, the original is read.
  - **Word joining from measurement.** On 40 unseen pages, the gaps between neighbouring Arabic boxes on one line were 0 to 0.11 of the line height inside a word and 0.17 or more between words, with only 4 cases between. At a tatweel the pieces were at most 0.11 apart, with one real space at 0.23. Rule: join below 0.12, or below 0.15 at a tatweel, never with digits.
  - **Column finder.** The allowance for words crossing the gap is 2.5% of the words instead of 2%. A floor of 4 words was tried first and dropped, because it split small two-language forms. Larger forms with label and value side by side can still be split. The owner reports such forms are rare.
  - **Results against 1.10.5:** known facts 68 of 70 instead of 65 (the only miss is a reference written down in page order in our list, the text keeps the logical order), scans and columns unchanged, 40 unseen pages all scored with the same numbers and 99 more known Arabic words (94.7% of 4712). The memory peak of the trial (7.7 GB on two files, caused by expanding a huge range in an old letter table) is gone: the whole check stayed under 1.4 GB. The trial reached 94.9%, the difference is one copy that was saved twice and is now skipped on purpose.
  - **Open:** text copies that people typed or checked by hand are an answer key too. They measure real accuracy per language at scale, see section 5.

- **20 December 2026, research after 1.10.5.** A second look at the whole subject, by two models working apart: papers (searched through OpenAlex), Tesseract documentation, issues and pull requests of Tesseract, pdf.js, pdfminer.six and PyMuPDF, Arabic PDF projects on GitHub. The full report of the second model is kept with the private test material.
  - The garbled two-language letters were made by an older commercial PDF library. Their Arabic uses common Windows fonts embedded as subsets with Identity encoding. The `ToUnicode` maps of those fonts list only about 60 to 80 glyphs, while Arabic needs well over 100 letter shapes, and many entries point to wrong letters.
  - The embedded font files kept their `cmap` and `GSUB` tables. `cmap` names the basic glyph of every letter, `GSUB` leads from it to the initial, middle, final and joined shapes. Read backwards, they give the true letter of every glyph. This needs only `struct` and `zlib` of the standard library. The glyphs that no table explains are the stretching pieces (kashida) of justified words, which is exactly the word that was lost.
  - Trial: a private copy of each PDF got rebuilt maps as an incremental update (new objects at the end, the original bytes untouched), then plain pdftotext read it. Known facts found: 37 of 70 with the old maps, 46 of 70 with the rebuilt ones, without any OCR. Points that mattered: give a ligature glyph its single presentation character so that pdftotext reorders before it is split (31 of 70 when split in the map), turn the Persian forms of yeh and kaf into the Arabic ones, map the stretching pieces to a zero width joiner (mapped to tatweel they look like the repeated letters that mark a garbled page).
  - Through the whole DocWeb path the rebuilt copies reached 64 of 70 (the build has 65). Two letters lost three facts each, because some of their lines use a second font whose subset kept only 6 `cmap` entries. With the rebuilt fonts the page no longer counts as garbled, so those lines were not read by OCR. A real version has to decide font by font.
  - None of the real files had `/ActualText`, which pdf.js and PDFium use in such cases.
  - Not done yet, see section 5: `tessdata_best`, voting, plain text beside word boxes, height-based rendering.
  - Second trial the same day (bench variant `v14`, not in the program): rebuilt maps, kashida pieces as tatweel, tatweel removed from all pdftotext output, the normal path after that. Results against the 1.10.5 build: known facts 68 of 70 instead of 65 (the word lost since 1.10.3 is back), numbers on 40 unseen pages unchanged at 151 of 161, known Arabic words 4473 of 4713 (94.9%) instead of 4364 of 4609 (94.7%), scans and columns unchanged. Most garbled letters no longer need OCR at all.
  - The one fact counted as lost is a reference of two numbers with a slash between them. The text now stores the order that the Unicode bidi rules display the way it is printed, the list of facts had written down the order as seen on the page. Check such keys before trusting them.
  - What the trial needed, each found by measuring: (1) pdftotext cuts Arabic words into boxes even without kashida, 0.06 to 1.2 points apart or even overlapping, while real spaces on the same lines were 0.22 of the line height or more. Two Arabic boxes on one line closer than 0.12 of the line height, or touching at a tatweel, are one word. (2) The glyphs no table explains were always the same four thin strokes on the baseline (height 0.08 to 0.13 of the em), so kashida. The old map named one of them as a letter, wrongly. (3) The column finder allowed crossing words up to 2% of all word boxes. A repaired layer has fewer fragments, so a centered signature and a page footer (4 words) were suddenly too many. A floor of 4 fixed it.
  - Still open before this can go into the program: a few words split before their last letters remain, one run used much more memory than the others (WSL stopped once, later runs with a memory limit of 4 GB passed with a peak of 3.4 GB, the cause is not found), the trial writes a temporary copy of every PDF with such fonts, and it needs regression tests with made-up fonts.

- **19 December 2026, 1.10.5.** Measured on real two-language PDFs and reports (kept private, not in this repository). Every change was scored against a list of known facts and against 40 pages that were not used while building.
  - Tesseract's layout step (`--psm 3` and `6`) leaves out whole Arabic lines, and single line mode (`--psm 7`) returns nothing for lines stretched to justify them. Raw line mode (`--psm 13`) on one picture per line, at the place the text layer gives, keeps every line and the order. One Tesseract call with a list file reads all lines of a page.
  - Numbers and references from the text layer are exact, OCR guesses them. Keep them and paint them white in the OCR picture. Less than about 9 pixels of white margin at 300 dpi leaves bits of the letters that come out as quote marks or a copyright sign.
  - Reading each line again at 400 dpi and keeping the reading with the higher mean word confidence (from the `tsv` output) found more facts than a second reading with local thresholds. It costs about 1.4 times the time of 1.10.3 on those pages.
  - The share of Arabic words found in the vocabulary went down a little while the facts went up. Most of the new unknown words were real words that are not in the vocabulary, because more lines are read. The share alone is not a good measure.
  - pdftotext without `-layout` does not separate columns of running text either. Splitting at vertical gaps that no word crosses works, if pages with lines between rows are left out (tables with long cells look like columns).
  - Second round after the first build. Keeping the text layer for Arabic lines that look clean on a garbled page lost many facts (60 and 53 of 70 instead of 65), because the garbled layer also swaps letters without repeating them. Only OCR on every line of such a page holds.
  - A white margin that grows with the resolution (12 pixels at 400 dpi) ate month names next to dates. Keeping the text layer when the surer reading has a confidence below 50 or 65 changed one fact and lowered the word share. Both left out.
  - One known fact is still lost against 1.10.3: a single short word stretched between two numbers, read in its own small picture. pdftotext without word positions reads the stretched letters right, the word positions split it into fragments. Open.
  - `bbox_words` reversed digit runs together with visual-order Arabic words, also standalone Arabic-Indic numbers. Digit runs now keep their order. Centered lines that stay unreadable after OCR give the warning too. A dense borderless table (three or more columns, eight or more rows, short cells on the same baselines) is not split into columns. These three came from an independent review and were built by a second model, then checked here.
  - Open: scanned tables and header blocks of scanned letters, see section 5.

- **19 December 2026, 1.10.4.** A confidence test on a large set of real office documents (kept private, not in this repository). Every copy was compared with its original by a script and 45 were read by hand. Strong: spreadsheets, Word text and single-language text PDFs. Weak: small Arabic blocks on two-language letterheads, scanned tables, screenshots. Fixed: pandoc `gfm` writes any table it cannot express as a pipe table as raw HTML (merged cells, several paragraphs in a cell). `gfm-raw_html` would print only `[TABLE]` and `plain` makes grid tables that split a phrase over lines, so the HTML is turned into a pipe table with the standard `html.parser`. Also raised the sheet limit to 100,000 rows, because one real list had about 30,000. The 20 MB text budget per workbook still bounds memory and size.
- **18 December 2026, 1.10.3.** Making a PDF with the recognition engine already reads the picture. Count image pages before that step. Share the allowance with late PDF repairs and embedded pictures. Added regression cases for zero allowance, mixed text, unknown counts and five or six TIFF pages. Linux run pending.

- **18 December 2026, 1.10.3.** Applied the review to copy retention, safe reads, scan checks, spreadsheet limits, search warnings and update permissions. Linux regression run pending.
- **17 December 2026, 1.10.2.** Two reviews. What was learned:
  - The marker in the header says who made a file, not who changed it last. Only the recorded hash shows an edit. Every write and move now compares it.
  - `os.replace` replaces silently. A guard in the one shared function is better than a check at each caller.
  - `wrap_socket` on the listening socket does the TLS handshake in the accepting thread. With `do_handshake_on_connect=False` it happens in the thread of the connection.
  - pandoc 2.15 and later know `--sandbox`. Debian 12 has 2.17. An `iframe` in HTML was read from disk by older versions.
  - Considered and not done: running as another user than root (it could not read files of other owners on a NAS), an internal Docker network for the web page (it would also close the published port), fixed versions of the Debian packages (a rebuild would then miss security fixes. A published image never changes, and `packages.txt` lists what is in it), collection identities that do not depend on the name (needs a change of the register. The identity guard stops a wrong match, and `migrate-register` repairs it).
- **17 December 2026, 1.10.1.** Guides for beginners. Learned from the TrueNAS documentation: before the first app TrueNAS asks for a pool, and the same choice is later under Apps, Configuration, Choose Pool. The list of SMB shares shows the path of each share. Logs and shell are symbols in the Workloads box and are missing while an app is stopped ([Apps screens 25.10](https://www.truenas.com/docs/scale/25.10/scaleuireference/apps/), [initial setup](https://apps.truenas.com/getting-started/initial-setup/), [SMB shares](https://www.truenas.com/docs/scale/25.10/scaleuireference/shares/smbsharesscreens/)). "Report a vulnerability" exists only in public repositories. Not tried: the steps on a real TrueNAS. Ask the first person who installs it which step was unclear.
- **17 December 2026, 1.10.0.** A place of its own for the second copy of a collection. Learned: the wish and the fact must be stored apart. The settings say where copies should be, the register state says where they are, and only a finished move changes it. So a full disk, a missing mount or a restart in the middle loses nothing. On ZFS two datasets are two file systems, so a move is a copy, a comparison and then the removal. Not built: one place for all collections at once, because the Text Library line in `compose.yaml` already is that.
- **17 December 2026, 1.9.1.** Private image first. Learned: switching a private repository to public shows its code, activity and build logs ([GitHub](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility)), so the public one is a new repository. ghcr.io takes only a classic token, `read:packages` is enough to download ([GitHub](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)). TrueNAS has a sign in for registries under Apps, Configuration ([Apps screens 25.10](https://www.truenas.com/docs/scale/25.10/scaleuireference/apps/)). Not tried yet on a real NAS.
- **17 December 2026, 1.9.0.** Install via YAML. Learned: `x-portals` works only when it is there at the moment the app is created ([forum](https://forums.truenas.com/t/ability-to-configure-portal-links-when-adding-docker-yaml/22372)). A new package on ghcr.io is private, and once public it stays public ([GitHub](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)).
- **17 December 2026, 1.8.1.** How TrueNAS installs and removes apps, see section 8. Built: check of the machine, clean stop, uninstall guide.
- **17 December 2026, 1.7.0.** Studied the projects above. Built: second reading, straightening, scans with a digital stamp, wrong text layers, tables without lines, pictures in Office files, speaker notes, four more picture types.

## 7. Web tools for public repositories

Other sites show a public GitHub repository in another form, for example as one text (gitingest, uithub), as a generated guide (deepwiki), as a diagram (gitdiagram) or with statistics (star-history, ossinsight). They were suggested and not tested. They work only after a repository is public, and they read all of it. Never give them access to a private repository.

## 8. How apps are installed and removed on TrueNAS

Read on 17 December 2026. The program code was read in its master branch, so an older TrueNAS can differ.

| Fact | Source | In DocWeb |
|---|---|---|
| Delete runs `docker compose down --remove-orphans -v`, with `--rmi all` if Remove Images is on, and then removes the folder that TrueNAS keeps for the app. No code there removes folders that the user mounted | [resources.py](https://github.com/truenas/middleware/blob/master/src/middlewared/middlewared/plugins/apps/resources.py), [compose_utils.py](https://github.com/truenas/middleware/blob/master/src/middlewared/middlewared/plugins/apps/compose_utils.py) | Only NAS folders are mounted. A test forbids Docker volumes |
| `-v` removes named volumes of the Compose file and anonymous volumes. Folders of the host are not named in this page | [docker compose down](https://docs.docker.com/reference/cli/docker/compose/down/) | The same |
| Defaults of the interface for programs: `remove_images` on, `remove_ix_volumes` off. The defaults of the boxes on the page are not documented | [app.py](https://github.com/truenas/middleware/blob/master/src/middlewared/middlewared/api/v25_10_0/app.py) | Uninstall guide names every box |
| The window has Remove iXVolumes, Force-Remove iXVolumes, Remove Images and Confirm | [Apps screens 25.10](https://www.truenas.com/docs/scale/25.10/scaleuireference/apps/) | Uninstall guide |
| `apt` is switched off on the NAS. Switching it on means developer mode, without support | [Developer mode](https://www.truenas.com/docs/scale/25.10/scaletutorials/systemsettings/advanced/developermode/) | Nothing is installed on the host |
| Own app catalogs cannot be added since 24.10, says the forum | [Forum](https://forums.truenas.com/t/cant-add-new-app-catalogs-on-24-10/30544) | Custom app |

Rules for an app in the official catalog ([CONTRIBUTIONS.md](https://github.com/truenas/apps/blob/master/CONTRIBUTIONS.md)), if DocWeb is offered there one day:

| Rule | DocWeb today |
|---|---|
| Health checks for every container | Yes |
| Only the capabilities that are needed | Yes, each one is explained in `compose.yaml` |
| README, explained storage, images rather from ghcr | Prepared in 1.9.0, see `docs/PUBLISH.md` |
| Declare a user other than root | **No.** The worker writes into folders with any permissions. This needs an answer first |
| App must not talk to the management of TrueNAS | Yes. Only `deploy/update.py` does, and it is not part of the app |
| Installation through a form, no commands | No commands since 1.9.0. Since 1.12.0 `deploy/install-form.html` writes the text. The form for the catalog is still missing |

### Access to the whole pool (1.12.0, 22 Dec 2026)

Asked for by a user during a first installation: give the app one big folder and choose inside it, as sync programs do.

| Question | Decision |
|---|---|
| A dataset made while the app runs is not seen, because Docker mounts are private by default | A restart, and a note in the folder list. `propagation: rslave` would avoid it, but Docker refuses it when the host mount is not shared. **Not tried on TrueNAS** |
| A wrong path makes an empty folder on the NAS, because the short form of `volumes:` creates it | Kept, because people copy such lines by hand. The long form with `create_host_path: false` would stop the start instead. Try it on TrueNAS first |
| A locked dataset looks like an empty folder | The mounts seen at the last complete scan are kept in the register. Files that vanish together with one are held |
| How DocWeb knows its own folders under another path | Device and inode, compared inside one container. The web container has no `/state` itself, so `config` in it is compared |

### Progress and big collections (1.14.0, 22 Dec 2026)

Two made-up collections of 10,000 small files each, on a PC, worker killed halfway.

| Question | Found and decided |
|---|---|
| Convert between two portions of the reading, or beside it | First between. In a demo with long scans the reading then stood still for as long as one batch took. Now beside it: the threads convert, the main thread reads and only looks whether one is done |
| What must be safe before a new document is registered early | How many documents the last finished scan knew, and the datasets seen. Otherwise an interrupted reading weakens the guards. Found by Codex, proved with tests that fail without it |
| Speed against 1.13.0 | About 5% fewer documents in 48 seconds with tiny files, one run, other work on the same PC. With real documents the conversion itself takes nearly all the time |
| Slower with every finished document | The check for a used output name reads the whole register: about 6 ms with 2,500 documents. An index would fix it, but needs a new register format. Open |

### Paste the YAML untouched (1.13.0, 22 Dec 2026)

Wish of the owner after a first installation: no edits and no separate page. Read in the source of TrueNAS, branch stable/goldeye, on 22 Dec 2026.

| Question | Found and decided |
|---|---|
| Can an app write into its own YAML | No. Only TrueNAS or Docker can, and DocWeb gets access to neither. So the answers go into the settings of DocWeb |
| What does TrueNAS check in a pasted YAML | Only `docker compose config` (`apps/custom_app_utils.py`). A mount of `/mnt` passes that check. **Not tried on a NAS** |
| The address in the button | `0.0.0.0` in `x-portals` is replaced in the browser by the address TrueNAS was opened with (`app-info-card.component.ts`) |
| What does Delete remove | Always `docker compose down -v`, so every Docker volume. That is why the volume holds only the place and the live users |
| Does TrueNAS stop the app before a pool is exported | It looks for apps whose mounted folder lies inside the pool (`apps/fs_attachments.py`). `/mnt` does not, so probably not. The guide says to press Stop first |
| `rslave` | Pools that appear later are seen, and an export on the NAS is not blocked by a copy of the mount. Docker refuses it if `/mnt` is not on a shared mount, which systemd makes it. **Not tried on a NAS** |
| Read only and `rslave` | Found by the first run with real Docker: a mount that arrives after the start is writable, although the line says `read_only`. Docker applies read only to mounts that exist at the start. The web part now watches `/proc/self/mountinfo` and starts again (`setup.stay_read_only`) |
| Other apps | A small empty file system covers `/mnt/.ix-apps`. App data in ordinary folders stays reachable |
| Second opinion | Codex advised against `/mnt` as the default because of what a taken over process could reach. The owner chose it, with the warning everywhere and a limited file beside it |
| Next step | Landlock could lock the programs to the chosen folders after setup, if the kernel of the NAS offers it |
