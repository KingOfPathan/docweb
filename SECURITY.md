# Security

DocWeb is made for a trusted office network. Do not put it on the internet, and do not forward its port. For access from outside, use a VPN.

## What DocWeb does to protect your documents

- **It sends nothing outside.** No cloud, no AI service, no tracking, no check for updates. The part that reads documents has no network at all. The web page only answers browsers that open it. Only TrueNAS or Docker goes online, to download a version that you install.
- **It never changes or deletes originals,** and never loses a text copy that a person made or edited. If one must give way, it moves to `_Retired`.
- **Sign in is required.** Passwords are stored only as hashes, and wrong passwords are limited. A reader sees only the collections an administrator allowed.
- **Documents are treated as untrusted.** They are opened with time and size limits, in a container with a read-only system and almost all rights removed.

## What it does not protect

Read this before you give it confidential folders.

- **The text copies are plain files.** They hold the full text of your documents. Whoever can open the Text Library, a folder you chose for second copies, or the folder of an original can read the copies in it without signing in to DocWeb. Set the rights of these folders first.
- **DocWeb does not know the rights of your shares.** A user of the web page can read everything in the collections you give them, also documents they cannot open in Windows.
- **Both containers run as root,** with most rights removed. The reading part can write in every folder you mount for it. Mount only what it needs, and mount confidential folders read-only (`:ro`) without copies beside the originals. Then the system itself stops any writing.
- **The web page part is on the network,** because browsers must reach it. DocWeb opens no connections to outside, but nothing in Docker stops a program in it from doing so. Block outgoing traffic of the NAS on your router if you need that.
- **Nothing is encrypted on the disk** by DocWeb. Use an encrypted dataset if you need that.
- **No two-factor sign in and no single sign on.**
- **The audit trail holds personal data:** who signed in, searched and opened what. Decide how long you keep it.
- **The error log holds names.** **Download everything** under **System** has the names of files and folders in it. **Download without names** replaces the ones DocWeb knows with codes, so look through it before you pass it on. Both leave out passwords, document text, searched words and network addresses. A program's message can quote a few letters of a document.
- **Erasing a document is your task.** DocWeb deletes nothing. Remove the copies, the entry in `_Retired` and old snapshots yourself. See section 9.3 of [docs/TECHNICAL.md](docs/TECHNICAL.md).
- **No outside security firm has examined DocWeb.** It comes without warranty, see [LICENSE](LICENSE).

More in section 6 of [docs/GUIDE.md](docs/GUIDE.md) and section 9 of [docs/TECHNICAL.md](docs/TECHNICAL.md).

## Reporting a problem

Please report security problems privately: open the **Security** tab of this repository and press **Report a vulnerability**. If there is no such button, open an issue that says only that you found a security problem, without any details, and wait for an answer.

Never attach real documents, text copies, `register.db`, `control.db`, logs with names, `ftc.yaml`, your filled-in `install.yaml` or screenshots with names. Describe the problem with a made-up document.

This is a spare-time project. Only the latest version gets fixes, and there is no promised response time.
