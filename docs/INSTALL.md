# Install DocWeb

For TrueNAS 24.10 or newer with Apps set up. For other systems read [TECHNICAL.md](TECHNICAL.md), section 12, first.

| Way | For whom |
|---|---|
| **A. Install via YAML** | Almost everybody, also without any experience. In the TrueNAS web page, without commands. Needs a published image |
| **B. Build it yourself** | If no image is published, or you want to build it from the source. Over SSH, as root |

DocWeb needs a machine with a normal Intel or AMD processor (amd64, arm64 is not tested), about 3 GB of free memory while it reads scans, and the folders you want to read on the same machine.

**What it needs, and who installs it:** everything that reads documents (Tesseract with English and Arabic, Poppler, pandoc, Python and its packages) is inside the image. Its build stops if one is missing. Docker is part of TrueNAS. The NAS needs the internet only to download or build the image. DocWeb never installs anything on the NAS itself. TrueNAS switches `apt` off on purpose, and gives no support for a system where it was switched on.

# A. Install via YAML

Written for people who have never installed an app this way. You copy a prepared text, put your own four values in it, and paste it into TrueNAS. You type no commands. Nothing here changes your documents.

**Words you will meet**

| Word | Meaning |
|---|---|
| NAS | The machine with your shared folders. TrueNAS is the system that runs on it |
| IP address | The number of the NAS in your network, for example `192.168.1.50` |
| Share | A folder of the NAS that you open from your PC, for example `\\192.168.1.50\Documents` |
| Pool | The disks of the NAS, put together under one name, for example `tank` |
| Path | The way to a folder as the NAS writes it, for example `/mnt/tank/Documents`. It starts with `/mnt/` and has `/`, not `\` |
| YAML | A plain text with settings. The spaces at the start of each line are part of it |
| Image | The finished program, which TrueNAS downloads |
| Container | The running program, kept apart from the rest of the NAS. DocWeb has two: `docweb-worker` reads the documents, `docweb-web` shows the web page |
| Log | The messages of a running program |

## A1. Prepare the text

### 1. Look at your NAS

1. Open the web page of TrueNAS in your browser and sign in as an administrator. The number in the address bar is the **IP address** of your NAS.
2. The **Dashboard** shows the version. It must be 24.10 or newer.
3. Open **Apps** on the left. If TrueNAS asks for a pool for apps, choose one and save. An SSD is best. If you closed that question, find **Choose Pool** under **Configuration**.
4. Open **Shares** on the left. The list of Windows (SMB) shares shows a **path** for each share, for example `/mnt/tank/Documents`.

Write down these four values. The examples on this page use the middle column:

| What | Example | Yours |
|---|---|---|
| IP address of the NAS | `192.168.1.50` | |
| Path of the share, without its last part | `/mnt/tank` | |
| Last part of the path, the folder with documents | `Documents` | |
| Time zone, the name from [this list](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones), column "TZ identifier" | `Europe/London` | |

### 2. Make a folder to try it

Begin with **copies** of about 20 documents, not with your real folder.

1. On your PC open the share in Windows Explorer, for example `\\192.168.1.50\Documents`.
2. Make a new folder `DocWeb-Test` in it.
3. Copy some typical documents into it: a PDF, a scan, a Word file, an Excel file.

Your folder for the next step is then `Documents/DocWeb-Test`, with `/` between the two.

### 3. Fill in the text

1. On the page of DocWeb on GitHub press **Releases**, open the newest one and download `install.yaml` under **Assets**.
2. Open the file with Notepad: right click, **Open with**, **Notepad**. Do not use Word, because it changes quotation marks.
3. Press **Ctrl+H** (Replace). Replace these three, each with **Replace all**. Write them exactly, with the same capital letters:

| Find | Replace with | Example |
|---|---|---|
| `NAS-ADDRESS` | the IP address of your NAS | `192.168.1.50` |
| `/mnt/POOL` | the path without its last part, with no `/` at the end | `/mnt/tank` |
| `MY-FOLDER` | the folder that DocWeb should read | `Documents/DocWeb-Test` |

4. Near the top, change `Your Company` and `Europe/London`. Keep the quotation marks. For no company name leave only `""`.
5. Save the file. It now holds details of your NAS, so do not upload or send it to anybody.

The lines near the top now look like this:

```yaml
x-settings: &settings
  FTC_ADDRESS: "192.168.1.50"
  FTC_COMPANY: "Example Office"
  FTC_SHARES: "/mnt/tank"
  TZ: "Europe/London"
```

and the line for your folder is there twice, once under `worker:` and once under `web:` with `:ro` (read only) at the end:

```yaml
      - "/mnt/tank/Documents/DocWeb-Test:/shares/Documents/DocWeb-Test"
      - "/mnt/tank/Documents/DocWeb-Test:/shares/Documents/DocWeb-Test:ro"
```

**Check before you go on:**

- Search (Ctrl+F) for `NAS-ADDRESS`, `POOL` and `MY-FOLDER`. Nothing may be found.
- The folder is written exactly as on the NAS, also capital letters and spaces. With a wrong name Docker makes a new empty folder.
- You did not add or remove spaces at the start of a line, and used no Tab key.
- The line `x-image` does not say `OWNER`. If it does, the file comes from the source and not from a release. Put the name of the publisher there, in small letters. For a private image also change `docweb:` to the name of the repository, for example `docweb-test:`.

## A2. Paste it into TrueNAS

**Only for a private image,** sign in first. Public images do not need this.

1. **Apps**, **Configuration**, **Sign-in to a Docker registry**, **Add Registry**.
2. URI: **Other Registry**, `https://ghcr.io`. Name: `GitHub`. Username: the GitHub user name. Password: the token with `read:packages`, see [PUBLISH.md](PUBLISH.md), section 3. **Save**.

When the token ends, the running app goes on. Only downloading a new version needs a new token here.

Then for every image:

1. Open **Apps** on the left, then **Discover Apps** at the top right.
2. Press the **three dots** at the top right, next to **Custom App**, and choose **Install via YAML**.
3. **Name:** `docweb`, in small letters.
4. Go back to Notepad, press **Ctrl+A** and **Ctrl+C**. Click into the large text field in TrueNAS. If there is something in it, press **Ctrl+A**. Then press **Ctrl+V**.
5. Press **Save**.

TrueNAS downloads the image, which takes some minutes. Then **docweb** is in the list of apps and says **Running**.

DocWeb makes its settings, a certificate and the database by itself, in `/mnt/tank/apps/docweb`, and puts text copies into `/mnt/tank/TextLibrary`. If you want snapshots of these two, make them as datasets before. A new `TextLibrary` is not a share, so nobody sees it in Windows until you share it.

## A3. The first administrator

### 1. Find the code

1. **Apps**, click **docweb** in the list.
2. Find **Workloads** on the right. At **docweb-web** press the symbol for the log (**View Logs**).
3. Look for the line that ends with **this code:** and twelve letters and numbers, for example `1a2b-3c4d-5e6f`. If there are several, use the last one.

Only somebody who can read the log can do this, and only while there is no user.

### 2. Open the page

1. Go back to the app and press **Open DocWeb**. Or type the address with **https** at the start, for example `https://192.168.1.50:8095/`.
2. The browser warns that the connection is not private. This is expected, because DocWeb made its certificate itself. In Chrome and Edge press **Advanced**, **Continue**. In Firefox press **Advanced**, **Accept the Risk and Continue**. Do this only for the address of your own NAS.
3. Type the code, a user name and a password with at least 10 characters. Keep the password in a safe place. DocWeb cannot send you a new one.

### 3. The first folder

1. Press **Folders**, **Add a folder** and open your test folder.
2. Look at the number of documents on the right. It must fit what you copied.
3. Give the collection a name, for example `Test`, and press **Add this folder**.

Conversion starts within a minute or two. Scans with more than five pages wait for the night.

**It works when** you find a word from one of your documents with **Search**, and when there is a file ending with ` - Full Text.md` beside each document in `DocWeb-Test`.

Before you add real folders, read section 6 of [GUIDE.md](GUIDE.md). [WALKTHROUGH.md](WALKTHROUGH.md) shows every page with pictures.

### More folders

Each folder needs one line in both lists. In TrueNAS: **Apps**, **docweb**, **Edit**. Copy the line of your test folder, paste it directly below, and change the name on **both sides** of the colon. Do the same in the second list, with `:ro` at the end:

```yaml
      - "/mnt/tank/Contracts:/shares/Contracts"
```

```yaml
      - "/mnt/tank/Contracts:/shares/Contracts:ro"
```

**Save**, then add the folder on the **Folders** page of DocWeb. The page also writes the two lines for you.

### More users

Under **Workloads** press the symbol for the **Shell** of **docweb-web** and type, for a reader who may see only some collections:

```sh
python3 -m ftc adduser NAME --role viewer --collections "Contracts,Building Notices"
```

**Never forward port 8095 on your router.**

## A4. Update and go back with install.yaml

Use this procedure only for the YAML installation. The host tool in B has a separate history and recovery procedure.

The line `x-image` ends with `:stable`. That name always points to the newest version. TrueNAS compares it now and then with the image the app runs, and when they differ, **Apps** shows **Update available** next to **docweb**.

1. Take a snapshot of the DocWeb folder. A periodic snapshot task in **Data Protection** does this for you every night.
2. In **Apps**, select **docweb** and press **Update**. TrueNAS downloads the new image and starts both services again.
3. The worker saves settings, register, search and control data before the web service opens. **System** shows the backup name and progress. **Pending** means copying, **Complete** means the inventory is ready and **Healthy** means the worker has reported. A restart resumes the same attempt. Check the version and try a search.

**To stay on one version**, write its number instead of `stable`, for example `docweb:1.11.0`, with **Edit**. Then no update is offered. Write `stable` again to follow new versions.

Going back is manual. Stop and confirm both services and take a fresh snapshot. For the same database format, set the previous version in `x-image`, for example `docweb:1.10.8`, and restart. The versions are listed under **Releases** on GitHub. Going back from `stable` keeps the app on that number until you write `stable` again. For a format change, first recover the complete backup listed for that version as below.

### Recover a named backup while stopped

Keep both services stopped. Use the exact folder name from **System** or `config/updates.jsonl` and its **from** version. Use an image with the recovery helper and replace the four placeholders below. Mount only the DocWeb state folder.

```sh
docker run --rm --network none -v STATE-FOLDER:/state IMAGE python3 -c 'from ftc.first_start import restore_offline
restore_offline("BACKUP-NAME", "FROM-VERSION")'
```

The command prints the selected folder, verifies the complete inventory, sizes and SHA256 checksums and keeps the present databases in a separate recovery folder. If it fails, leave the app stopped. A restore clears sessions and pending actions. Earlier users and passwords return. Restrict access until you have reviewed accounts and permissions.

### Renew the YAML certificate

If **System** or the worker log warns about the address or expiry, confirm the NAS address in the YAML and `smb_host` in `config/ftc.yaml`. Stop the app. Move both `certs/docweb.crt` and `certs/docweb.key` into a new private dated folder. Keep the pair together. Start the app to generate a new pair. Check the address, expiry and fingerprint before trusting the new certificate. To reverse this, stop again, save the new pair separately and put the original pair back.

**Other changes:** more folders with **Edit**, in both lists of `volumes:`. The **Folders** page writes the two lines for you. Company name, times and OCR in `config/ftc.yaml` in the DocWeb folder, then restart the app.

**To uninstall,** see "Uninstall" below. To install it again, paste the same text again.

## A5. If something does not work

| What you see | What to do |
|---|---|
| An error about YAML, or Save does nothing | A space or quotation mark was lost. Download `install.yaml` again and repeat A1, step 3 |
| `denied` or `unauthorized` while downloading | The image is private, and the sign in is missing, has ended or is wrong. See the start of A2 |
| `not found` or `manifest unknown` | The name or number in the line `x-image` is wrong. `stable` exists from version 1.11.0 on |
| No **Update available** for a new version | TrueNAS checks only now and then. For a private image the sign in of A2 must still be valid |
| `port is already allocated` or `address already in use` | Another program uses port 8095. Often an older DocWeb that still runs. Stop it first |
| `cannot assign requested address` | The IP address in the text is not that of this NAS |
| The app stops again, and the log of **docweb-worker** says `FTC_ADDRESS must be the address of the NAS` | Write only the number there, without `https://` and without `/` |
| The page does not open | Type `https://` and not `http://`. Wait two minutes after the first start. Your PC must be in the same network as the NAS |
| The code is not accepted | After a restart there is a new code. Use the last one in the log |
| The folder is not in the list, or is empty | Its name in the text differs from the one on the NAS. Correct both lines with **Edit** |
| Documents stay at "Waiting for night OCR" | Expected for scans with more than five pages |

You can always start again: **Stop** and **Delete** the app (see "Uninstall") and paste the corrected text. Your documents stay. If the address, company name or time zone was wrong at the first start, also correct it in `config/ftc.yaml` in the DocWeb folder, because the text is read for these only once.

If you ask somebody for help, hide the code, the token, names and addresses in your pictures.

---

# B. Build it yourself

Over SSH as root. Setup checks Docker, `openssl`, processor and memory, and tells you what is missing.

## Step 1. Get the package

Put the folder of this release on the NAS, for example in `/mnt/tank/apps-source/docweb`, and go into it:

```sh
cd /mnt/tank/apps-source/docweb
```

## Step 2. Answer the questions

```sh
python3 deploy/setup.py
```

It first looks whether this machine has what DocWeb needs. To do only that, add `--check`.

| Question | Example |
|---|---|
| Company or office name, shown on the sign in page and in the menu. Enter for none | `Your Company` |
| IP address of the NAS | `192.168.1.50` |
| Time zone | `Europe/London` |
| Folder that holds your shares | `/mnt/tank` |
| Folder for settings and database | `/mnt/tank/apps/docweb` |
| Folder for the text copies | `/mnt/tank/TextLibrary` |
| Folders with documents, one at a time | `/mnt/tank/Documents` |

It writes `config/compose.yaml` and `config/ftc.yaml` into the DocWeb folder and changes nothing else. On TrueNAS, create the DocWeb folder and the Text Library as datasets first if you want snapshots of them.

## Step 3. Folders, certificate and image

Set the first two lines to your own answers:

```sh
DATA=/mnt/tank/apps/docweb
LIBRARY=/mnt/tank/TextLibrary
ADDRESS=192.168.1.50
mkdir -p "$LIBRARY" "$DATA"/register "$DATA"/logs "$DATA"/control "$DATA"/certs
chmod 0700 "$DATA"/control "$DATA"/certs && chmod 0750 "$DATA"/config "$DATA"/register "$DATA"/logs
openssl req -x509 -newkey rsa:3072 -sha256 -days 825 -nodes -keyout "$DATA/certs/docweb.key" -out "$DATA/certs/docweb.crt" \
  -subj "/CN=docweb.local" -addext "subjectAltName=IP:$ADDRESS"
chmod 0600 "$DATA/certs/docweb.key"
docker build -t docweb:1.11.1 .
```

The browser warns about this certificate until you add `docweb.crt` to the trusted certificates of your computers.

## Step 4. Create the app

```sh
midclt call -j app.create "$(python3 -c 'import json,sys;print(json.dumps({"app_name":"docweb","custom_app":True,"custom_compose_config_string":open(sys.argv[1]).read()}))' "$DATA/config/compose.yaml")"
docker ps --filter name=docweb-
```

The app page in TrueNAS now has a button **Open DocWeb**, and the logo in its notes. The small icon beside the name cannot be set for a custom app.

Without TrueNAS use `docker compose -f "$DATA/config/compose.yaml" up -d`.

## Step 5. First user and first folder

```sh
docker logs docweb-web
```

shows a code. Open `https://<NAS address>:8095/`, type the code and choose a name and a password with at least 10 characters. Then press **Folders**, **Add a folder**, choose a folder and give it a collection name. Conversion starts within a minute or two. Large scans wait for the night (`ocr_window` in `ftc.yaml`).

An administrator can also be made with `docker exec -it docweb-web python3 -m ftc adduser NAME --role admin`.

Readers who may see only some collections:

```sh
docker exec -it docweb-web python3 -m ftc adduser NAME --role viewer --collections "Contracts,Building Notices"
```

**Never forward port 8095 on your router.**

## Later changes

| Change | How |
|---|---|
| Company name, times, OCR | Edit `config/ftc.yaml`, then restart the app. The name in the notes on the TrueNAS page stays as it was when the app was created. |
| Another folder | Add its two lines to `config/compose.yaml` (the Folders page writes them for you), then update the app. |
| New version | One command, see below. |

Update the app:

```sh
midclt call -j app.update docweb "$(python3 -c 'import json,sys;print(json.dumps({"custom_compose_config_string":open(sys.argv[1]).read()}))' "$DATA/config/compose.yaml")"
```

## Updates and the way back with deploy/update.py

For installations built using B only. Use A4 for an app installed from install.yaml.

For DocWeb 1.5.0 or later, built as in way B. For way A see A4. Unpack the new version on your PC and open a command window (`cmd`) in its folder.

**Update:**

```bat
deploy\send.cmd root@192.168.1.50 /mnt/tank/apps/docweb
```

**Back to the version before:**

```bat
deploy\send.cmd root@192.168.1.50 /mnt/tank/apps/docweb undo
```

| Also possible | Add at the end |
|---|---|
| Back to a certain version | `undo --to 1.8.0` |
| What was done so far | `history` |

It needs Windows 10 or 11, SSH switched on at the NAS, and the user root. The NAS needs the internet while it builds an update. Going back needs no internet.

The update tool uses `docker compose config` to check the worker and web folders separately. If the folders or read-only settings differ from `compose.yaml`, it stops. Check the intended access for each service before correcting the difference and trying again.

What happens in an update

1. The package arrives on the NAS and every file in it is checked.
2. The new version is built, while the old one keeps running.
3. The new version tries to read your settings.
4. The tool stops both containers and checks each one. It copies settings and databases to a named folder in `updates/` and verifies its inventory. If a stop fails, leave the app stopped and check both containers before retrying.
5. DocWeb changes to the new version and is away for a moment. A document that is just being read is started again.
6. The worker has to report and the web page has to answer within five minutes. If not, the old version comes back by itself and you see the reason.
Undo names and verifies the complete backup even when it can keep the current databases. If the format changed, undo asks before restoring earlier users and passwords. Automatic recovery can also restore databases after a failed update. A restore signs everyone out and clears pending actions. Review accounts before allowing access. Originals and text copies stay in place.

**Without Windows**, or when you do not sign in as root, copy the folder of the new version to the NAS and run the same steps there:

```sh
sudo python3 deploy/update.py --data /mnt/tank/apps/docweb
sudo python3 /mnt/tank/apps/docweb/updates/update.py undo
```

Old versions and copies are never removed. When you are sure that you do not need version 1.8.0 any more, `docker rmi docweb:1.8.0` frees its space. After that you cannot go back to it without building it again.

## If an earlier version runs under another app name

Stop it before step 4 and never run both, because they would write to the same folders and use the same port. Choose a new folder for settings and database in step 2. With a fresh register, DocWeb saves marked copies in `_Retired` before replacing them. Plan for space for both sets. Hand-made copies beside originals stay in place. Delete the old app only when the new one works. Its folder stays until you remove it.

## Uninstall

In the TrueNAS web page:

1. Open **Apps** and click **docweb** in the list.
2. Press **Stop** and wait until it is stopped.
3. Press **Delete** under Application Info.
4. Leave both iXVolumes boxes empty. DocWeb has none.
5. **Remove Images:** on, if you are done with DocWeb. Off, if you may install it again soon.
6. Tick **Confirm** and press **Continue**.

| Stays, always | Goes |
|---|---|
| Your documents and folders, with their permissions | The two containers and their network |
| The text copies beside the documents and in the Text Library | The entry on the Apps page |
| Settings, users, search index, certificate and the copies made at updates, in the DocWeb folder | The image of the present version, if you chose Remove Images |

TrueNAS removes only what belongs to Docker. The folders of DocWeb are ordinary folders of your NAS, so none of the boxes can reach them.

**Install it again:** way A: paste the same text. Way B: build the image if it was removed (last line of step 3), then step 4. Settings and users are still there.

**Clean up completely,** only if you want to and after a snapshot: delete the DocWeb folder and the Text Library yourself. Images of older versions: `docker images docweb` lists them, `docker rmi docweb:1.8.0` removes one. Text copies beside the documents end with ` - Full Text.md`. Some of them may have been written by people, so look before you delete any.

Over SSH, the same without removing the image: `midclt call -j app.delete docweb '{"remove_images": false, "remove_ix_volumes": false}'`

**Without TrueNAS:** `docker compose -f "$DATA/config/compose.yaml" down`. The same things stay.
