# DocWeb

Turns the documents on your NAS into plain text you can search, offline, without changing a single original.

DocWeb watches the folders you choose on a TrueNAS (or any Docker) machine. For every PDF, scan, Word, Excel, PowerPoint, e-mail or image it writes a Markdown text copy, and it gives you a web page to search and read them. The text copies are also cheap, clean input for AI tools. DocWeb itself uses no AI and sends nothing anywhere.

- **Scans included.** Text recognition in English and Arabic, also for pages scanned sideways or upside down.
- **Full-text search** with phrases, AND, OR, NOT, brackets and word beginnings. Opens the right page beside the original.
- **Connections.** Shows documents that mention each other, identical files and other editions.
- **Careful with your files.** Originals are never changed, text that a person wrote is never overwritten, and nothing is deleted. Old copies move to a `_Retired` folder.
- **Private by design.** The container that reads documents has no network at all.
- **Updates with a way back.** One command from your PC installs a new version, one takes it back. A version that does not start is taken back by itself.
- **Leaves cleanly.** Delete it on the TrueNAS Apps page like any other app. Documents, text copies and settings stay.
- **Your name on it.** Setup asks for your company name and shows it on the sign in page and in the menu.

![Search in DocWeb](docs/images/06-search.png)

## Offline, always

DocWeb runs entirely on your own machine. It sends no documents, no text and no statistics anywhere, uses no cloud and no AI service, and does not look for updates. The part that reads your documents has no network at all. Only TrueNAS goes online, to download the version that you install.

## Install

**New to this? [docs/INSTALL.md](docs/INSTALL.md), part A, explains every click and every word,** and what to do when something does not work. You need no commands and no experience with YAML. This is the short form, for TrueNAS 24.10 or newer:

1. **Look up** the IP address of your NAS and the path of a shared folder. TrueNAS shows the path under **Shares**, for example `/mnt/tank/Documents`.
2. **Make a test folder** in it and put about 20 copies of documents there. Do not start with your real folder.
3. Open the [install form](https://kingofpathan.github.io/docweb/) or double-click `install-form.html` from the newest release to work offline. Your answers stay in the browser.
4. Fill in the form. **Everything in that folder** lets DocWeb open everything there whatever the share permissions say. Never give it all of `/mnt`. If your apps have a pool of their own, leave that pool out. To limit access choose **Only the folders I list here**.
5. Press **Make the text**, then **Copy the text**. In TrueNAS open **Apps**, **Discover Apps**, then the three dots and **Install via YAML**. Name it `docweb`, paste the text and save.
6. Press **Open DocWeb**. Use the code in the log of `docweb-web` to make the first administrator. Under **Folders**, press **Add a folder** and choose the test folder. Only folders chosen by administrators are converted.

You can still [edit `install.yaml` by hand](docs/INSTALL.md#edit-installyaml-by-hand).

By default a text copy is written **beside each document**, and a second one into the Text Library. You can switch each of them off for every collection.

It is made for TrueNAS. For Synology, QNAP, Unraid, plain Linux, Windows and macOS see [docs/TECHNICAL.md](docs/TECHNICAL.md), section 12.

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
python3 -m unittest tests/test_regression.py
```

Needs Python 3.11 or newer with PyYAML, openpyxl and xlrd, and poppler-utils, tesseract-ocr (eng, ara) and pandoc. The image has all of them. All test documents are generated. Two tests are skipped: they compare with a release that was never published.

## Licence

MIT, see [LICENSE](LICENSE). It comes without any warranty: keep backups, and treat the original document as the only authority. The font Atkinson Hyperlegible has its own licence, `ftc/static/atkinson-OFL.txt`.
