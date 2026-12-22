# DocWeb

Turns the documents on your NAS into plain text you can search, offline, without changing a single original.

DocWeb watches the folders you choose on a TrueNAS (or any Docker) machine. For every PDF, scan, Word, Excel, PowerPoint, e-mail or image it writes a Markdown text copy, and it gives you a web page to search and read them. The text copies are also cheap, clean input for AI tools. DocWeb itself uses no AI and sends nothing anywhere.

- **Scans included.** Text recognition in English and Arabic, also for pages scanned sideways or upside down.
- **Full-text search** with phrases, AND, OR, NOT, brackets and word beginnings. Opens the text at the right place, for PDFs with the same page of the original beside it.
- **Connections.** Shows documents that mention each other, identical files and other editions.
- **Careful with your files.** Originals are never changed, text that a person wrote is never overwritten, and nothing is deleted. Old copies move to a `_Retired` folder.
- **Private by design.** The container that reads documents has no network at all.
- **Updates with a way back.** See [update and recovery instructions](docs/INSTALL.md) before changing versions.
- **Leaves cleanly.** Delete it on the TrueNAS Apps page like any other app. Documents, text copies and settings stay.
- **Your name on it.** Setup asks for your company name and shows it on the sign in page and in the menu.

![Search in DocWeb](docs/images/06-search.png)

## Offline, always

DocWeb runs entirely on your own machine. It sends no documents, no text and no statistics anywhere, uses no cloud and no AI service, and does not look for updates. The part that reads your documents has no network at all. Only TrueNAS or Docker goes online, to download the version you install and to see whether there is a newer one. Your browser goes online when you open this page or the online install form.

**Before you install**

DocWeb gets access to `/mnt`, so technically to every pool and folder on this NAS, whatever the share permissions say. It needs this so that you can choose folders by clicking and never edit this file. It reads documents only in folders you choose, and writes only text copies and its own files. The part that writes has no network. The data of other apps under `/mnt/.ix-apps` is hidden from it, but app data in ordinary folders is not. If that is too much, use `install-limited.yaml`.

## Install

**New to this? [docs/INSTALL.md](docs/INSTALL.md), part A, explains every click and every word,** and what to do when something does not work. You need no commands and no experience with YAML. This is the short form, for TrueNAS 24.10 or newer:

1. Open [install.yaml](https://github.com/kingofpathan/docweb/releases/latest/download/install.yaml). If it downloads, open it in a text editor. Copy everything with **Ctrl+A**, then **Ctrl+C**. Leave it unchanged.
2. In TrueNAS open **Apps**, **Discover Apps**, the three dots, then **Install via YAML**. Name it `docweb`, paste with **Ctrl+V** and press **Save**.
3. When it says **Running**, press **Open DocWeb**. Check that the address is your NAS before accepting the browser warning. DocWeb made its own certificate.
4. In TrueNAS open **Apps**, **docweb**, **Workloads**, **docweb-web**, **View Logs**. Type the latest setup code into DocWeb.
5. On one page choose the folder holding your shares, the settings folder and the Text Library. Check the NAS address and time zone, enter an optional company name and create an administrator with a password of at least 10 characters. Submit and sign in.

Start with copies of a few contracts under **Folders**, **Add a folder**. This installation without edits has not yet been tried on a real TrueNAS. The limited one below runs on TrueNAS 25.10.

### Limited access

Only if you want to restrict access, open the [limited install form](https://kingofpathan.github.io/docweb/) or open `install-form.html` from the release offline. It fills in `install-limited.yaml` in your browser. Choose one folder of shares or **Only the folders I list here**. DocWeb can also reach its settings and Text Library. Press **Make the text**, then **Copy the text**. Paste that into TrueNAS and use the log code to create the administrator.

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
python3 -m unittest discover tests
```

Needs Python 3.11 or newer with PyYAML, openpyxl and xlrd, and poppler-utils, tesseract-ocr (eng, ara) and pandoc. The image has all of them. All test documents are generated. Two tests are skipped: they compare with a release that was never published.

## Licence

MIT, see [LICENSE](LICENSE). It comes without any warranty: keep backups, and treat the original document as the only authority. The font and the programs in the container image have their own licences, see [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

DocWeb is an independent project. It is not connected with or approved by TrueNAS, GitHub, Docker or Debian. These names belong to their owners.
