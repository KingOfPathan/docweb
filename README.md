# DocWeb

DocWeb lets you search inside documents and scans offline on your NAS, the machine that holds your shared folders.

![Search in DocWeb](docs/images/06-search.png)

## What you need

- TrueNAS 24.10 or newer with Apps set up, administrator access and documents on the same machine.
- An Intel or AMD processor and about 3 GB of free memory for scans.
- A browser on a trusted network and internet access for the download.

## Install in three steps

**The install without edits has been tested with Docker but not yet on a real TrueNAS.** The limited way and the update by button run on TrueNAS 25.10.

**Check access first.** The standard install gives DocWeb access to `/mnt` so you can pick folders by clicking. This covers **every pool and folder on this NAS**, whatever the share permissions say. TrueNAS app data in `/mnt/.ix-apps` is hidden. Other app data in ordinary folders is visible. The part that reads documents can write across those folders. It has no network.

To limit access, use the [limited install form](https://kingofpathan.github.io/docweb/) for `install-limited.yaml`. Choose **Only the folders I list here**. Press **Make the text**, then **Copy the text** and start at step 2. See [the illustrated tour](docs/WALKTHROUGH.md) and [step-by-step instructions](docs/INSTALL.md) for help.

1. **Copy the instructions.** Download [install.yaml](https://github.com/kingofpathan/docweb/releases/latest/download/install.yaml). Open it in Notepad. Press **Ctrl+A**, then **Ctrl+C**.
2. **Add the app.** In TrueNAS open **Apps**, then **Discover Apps**. Open the three dots and choose **Install via YAML**. Name it `docweb`. Click in the large box, press **Ctrl+V** and save.
3. **Open DocWeb.** When the app says **Running**, press **Open DocWeb**. Check the NAS address before accepting the warning about the certificate DocWeb made. In TrueNAS find **Workloads**, **docweb-web**, **View Logs**. Enter the latest setup code in DocWeb. Follow the prompts to choose folders if asked and create an administrator account.

## What happens next

Sign in and open **Folders**, then **Add a folder**. Start with copies of a few office building documents. DocWeb watches the folders you choose. By default it saves a text copy beside each document and another in the Text Library. You can turn either copy off for each collection.

Try typing a phrase from a document into **Search**. Under **File type** you can look only in PDFs or only in Word files, for example. Open a result to see the matching words. For a PDF you can see the original page alongside them.

## Common questions

**Is it free?** Yes. DocWeb uses the MIT licence.

**Does it send anything out?** DocWeb sends no documents, text or statistics to outside services. TrueNAS goes online to download the app and check for updates. Opening the project page or online form also uses the internet.

**Can it damage my files?** DocWeb is designed to leave originals alone. It reads documents only in folders you choose and writes only text copies and its own files. Its access would allow a bug to change files. Keep backups.

**How long does the first reading take?** It depends on how many documents you have and how many pages need OCR, which reads words from pictures. By default scans needing more than five pages of OCR wait until night.

**Which files can I search?** PDFs, scans, pictures, saved emails and many documents, spreadsheets and presentations. DocWeb reads scans in English and Arabic. Check important details against the original.

**How do I update?** Back up first and check [Releases](https://github.com/KingOfPathan/docweb/releases). In TrueNAS 25.10 click the app name in **Apps**. Leave its box unticked. In **Application Info** open the three dots and choose **Update**. Check the real version on **System** in DocWeb. Read [update and recovery instructions](docs/INSTALL.md) before changing versions.

**How do I remove it?** Wait a minute after changing a user. In **Apps** click **docweb**, press **Stop**, wait for it to stop and press **Delete**. Your documents, text copies and settings folder stay. The standard install keeps a copy of users there when the live user database is removed.

## Technical details

DocWeb writes Markdown copies. Full-text search supports phrases, AND, OR, NOT, brackets and word beginnings. **Connections** shows references, duplicates and other editions.

| File type | Extensions |
|---|---|
| PDF | `.pdf` |
| Documents | `.docx`, `.doc`, `.odt`, `.rtf`, `.html`, `.htm` |
| Spreadsheets | `.xlsx`, `.xlsm`, `.xls` |
| Presentations | `.pptx`, `.ppt` |
| Email | `.eml` |
| Pictures | `.png`, `.jpg`, `.jpeg`, `.jfif`, `.tif`, `.tiff`, `.bmp`, `.gif`, `.webp`, `.jp2` |

For other platforms see [docs/TECHNICAL.md](docs/TECHNICAL.md), section 12.

## Read more

| File | About |
|---|---|
| [docs/INSTALL.md](docs/INSTALL.md) | Installation step by step for beginners, help when something fails, updates, removal |
| [docs/PUBLISH.md](docs/PUBLISH.md) | Publishing a version on GitHub |
| [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md) | Guided tour with pictures, for administrators and readers |
| [docs/TECHNICAL.md](docs/TECHNICAL.md) | Architecture, OCR engine with measured results, security, sizing, other platforms, all limitations |
| [research/README.md](research/README.md) | What was learned from similar projects, OCR measurements, open ideas |
| [docs/GUIDE.md](docs/GUIDE.md) | How it works, choosing folders, commands, security, limitations |
| [SECURITY.md](SECURITY.md) | What DocWeb protects, what it does not, and how to report a problem |
| [CHANGELOG.md](CHANGELOG.md) | Changes |

Inside the package the program is called `ftc` (full text converter), its first name. Commands are `python3 -m ftc ...` and the settings file is `ftc.yaml`.

## Tests

```sh
python3 -m unittest discover tests
```

Needs Python 3.11 or newer with PyYAML, openpyxl and xlrd, and poppler-utils, tesseract-ocr (eng, ara) and pandoc. The image has all of them. All test documents are generated. Two tests are skipped: they compare with a release that was never published.

## Licence

MIT, see [LICENSE](LICENSE). It comes without any warranty: keep backups, and treat the original document as the only authority. The font and the programs in the container image have their own licences, see [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

DocWeb is an independent project. It is not connected with or approved by TrueNAS, GitHub, Docker or Debian. These names belong to their owners.
