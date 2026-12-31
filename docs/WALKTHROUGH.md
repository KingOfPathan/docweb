# DocWeb walkthrough

A guided tour with pictures, from the first sign in to daily use. The company, the people and the documents in the pictures are made up.

![How DocWeb works in four steps](images/20-how-it-works.png)

| Part | For | Time |
|---|---|---|
| A. Before you start | the person who installs | 10 minutes |
| B. The first folder | administrators | 15 minutes |
| C. Finding and reading | everyone | 15 minutes |
| D. Keeping it healthy | administrators | 5 minutes a week |
| E. What happens if ... | everyone | to look up |
| F. Using the text with an AI tool | anyone who does | 5 minutes |
| G. Check yourself | everyone | 10 minutes |

---

## Part A. Before you start

### A1. Install

**Before you install**

DocWeb gets access to `/mnt`, so technically to every pool and folder on this NAS, whatever the share permissions say. It needs this so that you can choose folders by clicking and never edit this file. It reads documents only in folders you choose, and writes only text copies and its own files. The part that writes has no network. The data of other apps under `/mnt/.ix-apps` is hidden from it, but app data in ordinary folders is not. If that is too much, use `install-limited.yaml`.

1. Open [install.yaml](https://github.com/kingofpathan/docweb/releases/latest/download/install.yaml). If it downloads, open it in a text editor. Copy everything with **Ctrl+A**, then **Ctrl+C**. Leave it unchanged.
2. In TrueNAS open **Apps**, **Discover Apps**, the three dots, then **Install via YAML**. Name it `docweb`, paste with **Ctrl+V** and press **Save**.
3. When it says **Running**, press **Open DocWeb**. Check that the address is your NAS before accepting the browser warning. DocWeb made its own certificate.
4. In TrueNAS open **Apps**, **docweb**, **Workloads**, **docweb-web**, **View Logs**. Type the latest setup code into DocWeb.
5. On one page choose the folder holding your shares, the settings folder and the Text Library. Check the NAS address and time zone, enter an optional company name and create an administrator with a password of at least 10 characters. Submit and sign in.

### Limited access

Only if you want to restrict access, open the [limited install form](https://kingofpathan.github.io/docweb/) or open `install-form.html` from the release offline. It fills in `install-limited.yaml` in your browser. Choose one folder of shares or **Only the folders I list here**. DocWeb can also reach its settings and Text Library. See [INSTALL.md](INSTALL.md). For a Synology, QNAP, Unraid, Linux, Windows or Mac machine, read section 12 of [TECHNICAL.md](TECHNICAL.md) first. At the end you have an address such as `https://192.168.1.50:8095/` and one administrator.

### A2. Plan your collections

A **collection** is a group of folders that the same people may read. Think about this before you click, because the name of a collection cannot be changed later.

![Folders form collections, and collections decide who can read what](images/21-collections.png)

| Question | Good answer |
|---|---|
| Who may read it? | One collection for each group of readers. HR documents never share a collection with general letters |
| One folder or several? | If you expect several, add two at the start, or make one collection for each folder |
| Copies beside the originals? | Yes, if people work in the folders and want the text there. No, for folders you do not want to touch or that are synchronised to a cloud |
| Copies in the Text Library? | Yes, if you want to use the text with other tools |

### A3. Try it with copies

Make a folder with about 20 **copies** of typical documents: a digital PDF, a scan, a Word file, an Excel file, a page in each of your languages. Use it for Part B. You will see how well your own scans are read before real folders are involved.

---

## Part B. The first folder

### B1. Sign in

![The sign in page](images/01-sign-in.png)

Your company name stands under DocWeb. The browser may warn about the certificate the first time. DocWeb made it itself, so the browser does not know it yet.

After setup use your administrator name and password.

### B2. The first start

![The start page before the first folder](images/02-first-start.png)

Press **Add the first folder**.

### B3. Choose a folder

![Adding a folder](images/03-add-folder.png)

1. **Left:** open the folder. Or paste its path from Windows Explorer and press **Open**.
2. **Right:** look at the number under the path. "6 to convert" tells you if this is the folder you meant.
3. Fill in **Name of the new collection**.
4. Choose where the copies go. The second copy goes to the Text Library, or to a folder whose path you paste.
5. Press **Add this folder**.

Only administrators choose folders under **Folders**, **Add a folder**. Only those folders are converted. With normal setup or **Everything in that folder**, DocWeb can reach more than the selected collections. A new folder needs no change in TrueNAS. Restart the app once for a new dataset.

With **Only the folders I list here**, paste the path of a folder outside the list. DocWeb shows two lines. In TrueNAS open **Apps**, **docweb**, **Edit**. Add one line for each container. See A3 in [INSTALL.md](INSTALL.md). Save and come back.

Stop DocWeb before locking or exporting any pool it uses. TrueNAS may leave it running. If you see **Waiting for the settings folder**, unlock or import the pool and check the path. DocWeb waits without creating replacement settings. If the Text Library or its hidden `.docweb-library` marker is missing, writes wait. Bring back the original library with its marker before restarting.

Look at the start page if a folder disappears. If a dataset is locked or not mounted, DocWeb holds the missing files and retires nothing from it. For that it must have read the folder completely once before, with the dataset there. Unlock or mount it and restart the app. If the dataset is gone for good, see D3.

### B4. Watch it work

![The list of collections](images/04-folders.png)

![From a new file to a search result](images/22-from-file-to-search.png)

After you add a collection, the first documents appear within a minute or two. A file that you save later is found at the next look into the folder, usually after 2 to 17 minutes. The bar shows green for finished, red for problems.

**Scans with more than five pages wait for the night.** That is intended, so the machine stays fast by day. Such documents show "Waiting for night OCR".

Under **Settings** you can switch the two kinds of copies on or off and leave out files, for example `*.tmp, Drafts/*`. **Remove** only stops watching. It deletes nothing.

**The second copy can have its own place.** It normally goes to the Text Library. To keep it somewhere else, for example in a folder that a team already uses:

![Choosing the place of the second copy](images/15-place.png)

1. Press **Change the place** at the collection.
2. Open the folder, or paste its path.
3. Read who can open it. Everyone who can open this folder can read the text of every document in the collection.
4. Press **Keep the copies here**. DocWeb moves the copies it made. Nothing is converted again.

**Back to the Text Library** brings them back.

### B5. Give people access

On the machine, for a reader who may see only Contracts:

```sh
docker exec -it docweb-web python3 -m ftc adduser ben --role viewer --collections "Contracts"
```

This is what Ben sees. Letters and Finance do not exist for him, not in search, not in connections, not by guessing an address.

![The same start page for a reader](images/16-reader.png)

**Be careful:** DocWeb does not look at the rights of your file shares. Ben can read everything in Contracts, even if he cannot open that folder in Windows.

---

## Part C. Finding and reading

### C1. The start page

![The start page in use](images/05-home.png)

Search in the middle, your collections below, then the documents you opened and the new ones. Press the key `/` on any page to jump into the search box.

### C2. Search

![Search results](images/06-search.png)

Every result shows the page and the sentence. Click the sentence to open the document on that page.

| To find | Type |
|---|---|
| pages with both words | `lease deposit` |
| exact words in this order | `"notice of 90 days"` |
| one or the other | `lease OR rent` |
| all forms of a word | `repair*` finds repair, repairs, repaired |
| without a word | `lease NOT car` |
| an amount | `3500` also finds 3,500 |
| a file by name | Type a part of the name and choose from the list |
| only in PDFs, or only in Word files | `pdf` or `word` under **File type**. Several: `pdf, excel` |

**Search index unavailable** means DocWeb could not search the named collection. Try again later. Tell the administrator if the warning remains.

**Nothing found?**

1. Try the beginning of the word with a star.
2. Use fewer words. All words must be on the **same page**.
3. Search for the file name and look at the text. A poor scan can hide words.

### C3. Read

![A document](images/07-document.png)

- **Previous page** and **Next page** above the text turn the pages. Long documents open one page at a time.
- **Copy file path** gives the path for Windows Explorer.
- **File details** at the bottom tells you how the text was made.

### C4. Compare with the original

![Text and original side by side](images/08-side-by-side.png)

**Side by side** shows both. Do this every time an amount, a date, a name or a quote matters. The text is for finding and reading. **The original is what counts.**

### C5. Arabic

![An Arabic document](images/09-arabic.png)

Arabic is shown from right to left. You can search with or without vowel marks, and with any form of alef. On this scan most words are right, but not all: two Arabic words became the Latin letters "JP" and "GUY!". That is typical for Arabic scans, so check them with more care.

### C6. Connections

![The map of connected documents](images/10-connections.png)

The amendment names Contract No. 12/2026 in its text, so it is listed under **Mentioned by**, with the sentence. **Similar content** shows the words that two documents share, so you can judge if it means anything.

To make this work well, put numbers in file names, with "No." before small ones: `Contract No. 12-2026 Office cleaning.pdf`.

### C7. Browse

![Browsing a collection](images/11-browse.png)

The same folders as on the share. Filter by name, file type, state, scans or Arabic.

### C8. On a phone

<img src="images/14-phone.png" alt="Search on a phone" width="300">

The same page in your office network. Use **Open** to see a PDF.

### C9. The guides

**Guides** in the menu holds this walkthrough, the technical document and all diagrams, for everyone who can sign in. Press **Open** or click a diagram to look at it, **Download** to keep it. No internet is needed.

---

## Part D. Keeping it healthy

### D1. Once a week: Problems

![The Problems page](images/12-problems.png)

| Group | What to do |
|---|---|
| Unsupported type | Save the file as PDF or in a current Office format, in the same folder |
| Password protected | Save a copy without the password |
| Corrupt | Replace the file with a good one |
| Too large | Split it or ask the administrator to check the limit. DocWeb checks again at the next scan |
| Failed | Open it. If it looks fine, press **Retry failed documents** on the System page |
| Done with warnings | Open side by side and check the pages named. Scan them again if they are poor |

If a spreadsheet was truncated, open the original. The copy includes up to 100,000 rows and 100 columns per sheet, with 20 MB of text for the whole workbook.

In the picture, "low ocr confidence 53" is a letter that was out of focus. The right answer is a new scan.

**This page does not show everything.** A page with stamps, folds or a poor copy can lose words without a warning. Open a few random scans every month and compare them with the originals.

### D2. The System page

![The System page](images/13-system.png)

| Button | Use it |
|---|---|
| **Pause**, **Resume** | Before work on the disks or a large clean-up of folders |
| **Scan now** | When you do not want to wait up to 15 minutes |
| **Retry failed documents** | After the reason is fixed |
| **Check all copies** | Every few months. Compares all copies with the register |

Below are the latest activity, requests, users, and who opened or searched what. **Daily reports** has one page for every day. The version number at the top opens **What's new**.

**Test report** checks DocWeb and says where it is stuck. Press **Run the test**, wait, then **Download the report** when somebody helps you. It has codes instead of the names of your files.

![The test report](images/17-test-report.png)

**Error log** makes one file with everything about errors. Use **Download without names** when somebody outside the office helps you. Never post the one with names publicly.

### D3. The message that needs a decision

If more than 25 documents vanish at once, or more than 10 that are also more than a fifth of the collection, DocWeb stops and asks. It also asks when files vanish together with a dataset. Nothing was moved yet.

- Was a disk offline, or was a folder moved by mistake? Put it right. The message goes away by itself.
- Was it really meant? Press **They were deleted on purpose**. The text copies move to `_Retired`.

### D4. Once a month

- Is there a fresh backup or snapshot of the DocWeb folder?
- Has anybody left? Give that user a new random password.
- Is there a new version with security fixes?

### D5. Install a new version, and go back

**Installed via YAML?** Back up settings and the setup volume if present. Use **Apps**, **docweb**, **Update**. Follow [INSTALL A4](INSTALL.md) for rollback. Older images may need the previous YAML and a matching backup.

**Built by yourself?** On a Windows PC, open the folder of the new version, type `cmd` in the address bar and press Enter. Then, with your own address and folder:

```bat
deploy\send.cmd root@192.168.1.50 /mnt/tank/apps/docweb
```

It asks for the password of the NAS, works for some minutes and ends with **DocWeb ... is running**. If the new version does not start, the old one comes back by itself.

Something is worse than before? Type the same with `undo` at the end. Users, folders and documents stay. The page **System** lists every update under **Updates**. Details are in INSTALL.md, "Updates and the way back".

### D6. Uninstall

Back up the settings and check the saved user database first. Delete removes the normal installation’s `setup` volume. On reinstall enter the new log code and choose **Use these settings**. In TrueNAS open **Apps**, click **docweb**, press **Stop**, then **Delete**. Your documents, all text copies and the settings stay where they are. INSTALL.md, "Uninstall", explains every box in the window.

---

## Part E. What happens if ...

| Somebody ... | DocWeb ... |
|---|---|
| adds a document | finds it at the next scan, after it was unchanged for 2 minutes |
| changes a document | converts it again and replaces the text copy |
| renames or moves it in the same collection | moves the text copy with it |
| moves it to another collection | moves the old copy to `_Retired` and makes a new one |
| deletes it | moves the text copies to `_Retired/<date>` |
| puts it back | converts it again |
| deletes only the text copy beside it | does not replace it by itself. Press **Convert again** on the document |
| edits a text copy | reports it at the next check. When the original changes, the edited copy moves to `_Retired` and a new one is made. To keep yours in place for good, remove the header between the two `---` lines |
| wrote a text copy by hand before | keeps it, searches in it, and never overwrites it. If an administrator replaces it, it moves to `_Retired` |
| has the document open in Word | waits until it is saved and at rest |
| copies 10,000 files at once | shares each batch between the oldest and newest waiting documents and checks for due scans between batches |
| disconnects the disk | changes nothing and shows an alert |
| removes the folder you chose for the second copies | waits with that collection and shows an alert. It writes nothing elsewhere |
| switches the machine off | continues at the next start |

---

## Part F. Using the text with an AI tool

1. Give the tool the **Text Library** folder, read only. Not the shares.
2. Let it read `README-for-AI.md` first, then the `_CATALOG.md` of the collection.
3. Ask like this:

> Read README-for-AI.md. Then find every contract in the folder Contracts that can be ended with less than 90 days of notice. Give me the file, the page and the exact sentence for each. List separately every document with the status success_with_warnings.

4. Open each answer in DocWeb side by side before you rely on it.

**A cloud service sees everything you give it.** Ask who is responsible for this in your company before you use confidential collections.

---

## Part G. Check yourself

Do this with your test folder. If all answers are yes, you are ready for real folders.

1. Find a document by a word in its text. Find another by its file name.
2. Open a scan side by side. Are all paragraphs there? Are the amounts right?
3. Rename a document in Windows, press **Scan now**, wait a minute. Did its text copy get the new name?
4. Delete a document. Is its copy in `_Retired`?
5. Sign in as a reader. Are only the right collections there?
6. Open the rights of the Text Library share. Can only the right people open it?
7. Restore the DocWeb folder from a backup into another place. Are all files there?

Then add the first real folder, the smallest one, and wait a day before the next.
