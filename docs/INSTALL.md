# Install DocWeb

For TrueNAS 24.10 or newer with Apps set up. For other systems read [TECHNICAL.md](TECHNICAL.md), section 12, first.

| Way | For whom |
|---|---|
| **A. Install via YAML** | Almost everybody, also without any experience. In the TrueNAS web page, without commands. Needs a published image |
| **B. Build it yourself** | If no image is published, or you want to build it from the source. Over SSH, as root |

DocWeb needs a machine with a normal Intel or AMD processor (amd64, arm64 is not tested), about 3 GB of free memory while it reads scans, and the folders you want to read on the same machine.

**What it needs, and who installs it:** everything that reads documents (Tesseract with English and Arabic, Poppler, pandoc, Python and its packages) is inside the image. Its build stops if one is missing. Docker is part of TrueNAS. The NAS needs the internet only to download or build the image. DocWeb never installs anything on the NAS itself. TrueNAS switches `apt` off on purpose, and gives no support for a system where it was switched on.

# A. Install via YAML

**Before you install**

DocWeb gets access to `/mnt`, so technically to every pool and folder on this NAS, whatever the share permissions say. It needs this so that you can choose folders by clicking and never edit this file. It reads documents only in folders you choose, and writes only text copies and its own files. The part that writes has no network. The data of other apps under `/mnt/.ix-apps` is hidden from it, but app data in ordinary folders is not. If that is too much, use `install-limited.yaml`.

The normal installation listens on port 8095 on every NAS address. Keep it on a trusted network. This route has not yet been tried on a real TrueNAS. The limited way below and the update by button run on TrueNAS 25.10. You type no commands. Nothing here changes your documents.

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

## A1. Get ready

### 1. Look at your NAS

1. Open the web page of TrueNAS in your browser and sign in as an administrator. The number in the address bar is the **IP address** of your NAS.
2. The **Dashboard** shows the version. It must be 24.10 or newer.
3. Open **Apps** on the left. If TrueNAS asks for a pool for apps, choose one and save. An SSD is best. If you closed that question, find **Choose Pool** under **Configuration**.
4. Open **Shares** on the left. The list of Windows (SMB) shares shows a **path** for each share, for example `/mnt/tank/Documents`.

Write down the IP address and the full path. For `/mnt/tank/Documents`, the folder that holds the shares is `/mnt/tank`. Check your time zone too. You can look up its name in the [TZ identifier column](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones).

### 2. Make a folder to try it

Begin with **copies** of about 20 documents, not with your real folder.

1. On your PC open the share in Windows Explorer, for example `\\192.168.1.50\Documents`.
2. Make a new folder `DocWeb-Test` in it.
3. Copy some typical documents into it: a PDF, a scan, a Word file, an Excel file.

The full test path is now `/mnt/tank/Documents/DocWeb-Test`.

### 3. Copy the file

Open [install.yaml](https://github.com/kingofpathan/docweb/releases/latest/download/install.yaml) from the latest release. If it downloads, open it with Notepad. Press **Ctrl+A**, then **Ctrl+C**. Paste it unchanged. If another app uses port 8095, change only the first `8095` on the `ports` line and the port under `x-portals` to the same free number. Leave the container port alone.

## A2. Paste it into TrueNAS

**Only for a private image,** sign in first. Public images do not need this.

1. **Apps**, **Configuration**, **Sign-in to a Docker registry**, **Add Registry**.
2. URI: **Other Registry**, `https://ghcr.io`. Name: `GitHub`. Username: the GitHub user name. Password: the token with `read:packages`, see [PUBLISH.md](PUBLISH.md), section 3. **Save**.

When the token ends, the running app goes on. Only downloading a new version needs a new token here.

Then for every image:

1. Open **Apps** on the left, then **Discover Apps** at the top right.
2. Press the **three dots** at the top right, next to **Custom App**, and choose **Install via YAML**.
3. **Name:** `docweb`, in small letters.
4. Click in the large text field. Press **Ctrl+A** and then **Ctrl+V** to paste the full text from the file.
5. Press **Save**.

TrueNAS downloads the image, which takes some minutes. Then **docweb** is in the list of apps and says **Running**.

## A3. Set up DocWeb

1. Press **Open DocWeb** or open `https://192.168.1.50:8095/` using your own NAS address and port. DocWeb made its own certificate. Check the NAS address before accepting the browser warning under **Advanced**.
2. In another tab open TrueNAS, **Apps**, **docweb**, **Workloads**. At **docweb-web** press **View Logs**. Find the last line like `DocWeb is not set up yet. Open the web page and type this code: xxxx-xxxx-xxxx`. Enter that code in DocWeb. Restarting changes it. Ten wrong attempts block entry for five minutes.
3. If you see **DocWeb was here before**, see **Reinstall** below before continuing. For a new installation fill in one page. Click to choose the folder holding your shares, for example `/mnt/tank`. Check **Settings and database** (`/mnt/tank/apps/docweb`) and **Text Library** (`/mnt/tank/TextLibrary`). Keep these separate and outside the folders you convert. DocWeb creates missing folders. If you want separate datasets for snapshots, make them first.
4. Check the NAS address filled in from your browser. Choose your time zone. Company name is optional. Enter an administrator name and type a password of at least 10 characters twice. Save and sign in. Keep your password safe.

### The first folder

1. As a DocWeb administrator, press **Folders**, then **Add a folder**. Open **Documents**, then **DocWeb-Test**.
2. Look at the number of documents on the right. It must fit what you copied.
3. Enter `Test` in **Name of the new collection**. Press **Add this folder**.

Conversion starts within a minute or two. Scans with more than five pages wait for the night.

**It works when** you find a word from one of your documents with **Search**, and when there is a file ending with ` - Full Text.md` beside each document in `DocWeb-Test`.

Before you add real folders, read section 6 of [GUIDE.md](GUIDE.md). [WALKTHROUGH.md](WALKTHROUGH.md) shows every page with pictures.

### Limited access

Only if you want to restrict access, open the [limited install form](https://kingofpathan.github.io/docweb/) or open `install-form.html` from the release offline. It fills in `install-limited.yaml` in your browser. Choose one folder of shares or **Only the folders I list here**. DocWeb can also reach its settings and Text Library. Enter your NAS address, paths, company if wanted, time zone and port. Check the paths carefully. Press **Make the text**, then **Copy the text**. Keep it private. Follow A2 and open DocWeb as in A3. Use the log code to create the first administrator and sign in. Existing installations with the previous YAML or `compose.yaml` can stay as they are.

### More folders

Normally use **Folders**, **Add a folder** for collections. The following mount instructions apply only to limited installations.

With **Everything in that folder**, open **Folders**, then **Add a folder**. A new folder needs no change in TrueNAS. For a new dataset, restart the app once first.

With **Only the folders I list here**, check whether a listed folder already contains the new one. If it does, choose it in DocWeb. Otherwise paste its path on the **Folders** page to get both lines. In TrueNAS open **Apps**, **docweb**, **Edit**. Add one line under each `volumes:` list. Keep the same folder name on both sides of the colon.

For example, add this under `worker:`

```yaml
      - "/mnt/tank/Contracts:/shares/Contracts"
```

Add this under `web:` for read access only.

```yaml
      - "/mnt/tank/Contracts:/shares/Contracts:ro"
```

Press **Save**. In DocWeb open **Folders**, then **Add a folder**.

### More users

Under **Workloads** press the symbol for the **Shell** of **docweb-web** and type, for a reader who may see only some collections:

```sh
python3 -m ftc adduser NAME --role viewer --collections "Contracts,Building Notices"
```

**Never forward port 8095 on your router.**

### Edit install-limited.yaml by hand

Download `install-limited.yaml` from the newest release. Open it in Notepad. Replace every `NAS-ADDRESS` and `/mnt/POOL` with your NAS IP number and the folder that holds your shares. Change `Your Company` and `Europe/London`. Keep the quotes and spaces. Use `""` for no company name. Check spelling and capitals. Docker can create an empty folder for a wrong path.

This gives access to the whole folder. For limited access replace both share lines with lines like those in **More folders**. Check that no placeholders remain. If `x-image` still says `OWNER`, use the release file or enter the publisher in small letters and check the private image name. Save the file privately. Press **Ctrl+A**, then **Ctrl+C**. Follow A2.

### Reinstall or move settings

Stop DocWeb before locking or exporting any pool it uses. TrueNAS may leave it running. If you see **Waiting for the settings folder**, unlock or import the pool and check the path. DocWeb waits without creating replacement settings. If the Text Library or its hidden `.docweb-library` marker is missing, writes wait. Bring back the original library with its marker before restarting.

The settings folder holds everything, also a copy of the users that the worker renews within a minute after a change. So wait one minute after the last change of a user, take a snapshot, then press Stop. Delete the app as below. To move settings, move the entire folder now. To change the folder holding shares, keep the paths of collections relative to it the same.

Repeat A1 to A3 through the code. Under **DocWeb was here before**, select **Use these settings** for the correct folder. Confirm the shares folder and original Text Library. Users, collections and certificate return. Everyone signs in again. This also works with the settings folder of an older installation from 1.12.0 or before. The list shows settings up to three folders below a pool. For a place further inside, choose it under **Settings and database**. DocWeb then offers the same short page. Before you choose anything, the setup page reads only folder names and looks for earlier settings of DocWeb.

## A4. Update and go back with either YAML

Use this procedure only for the YAML installation. The host tool in B has a separate history and recovery procedure.

The line `x-image` ends with `:stable`. TrueNAS checks for updates about once a day. Look for **Update available** beside **docweb** in **Apps**. Update only to a version listed on the project's [Releases page](https://github.com/KingOfPathan/docweb/releases).

TrueNAS always shows 1.0.0 for apps installed from YAML. Open **System** inside DocWeb to see the real version.

1. Keep the installed YAML and record the running version. Take a snapshot of the DocWeb folder and back up the live `setup` volume if present. Keep the existing mounts and volume during updates. Check separately that your backups include the Docker volume.
2. In TrueNAS 25.10 open **Apps** and click the name **docweb**. Do not tick its box. In **Application Info** open the three dots and choose **Update**. Check that the window says "Only image(s) will be updated". Confirm to download the new image and restart both services.
3. The worker saves settings, register, search and control data before the web service opens. **System** shows the backup name and progress. **Pending** means copying, **Complete** means the inventory is ready and **Healthy** means the worker has reported. A restart resumes the same attempt. Check the version and try a search.

**To stay on one version**, write its number instead of `stable`, using a compatible image, with **Edit**. Then no update is offered. Write `stable` again to follow new versions.

Going back is manual. Stop and confirm both services and take a fresh snapshot. The normal YAML needs an image that understands `FTC_SETUP`. For an older installation returning to a version without setup support, restore its previous YAML and matching pre-upgrade settings and databases. A fresh normal installation has no such earlier configuration. For compatible YAML and the same database format, set the previous version in `x-image`, using a compatible image, and restart. The versions are listed under **Releases** on GitHub. Going back from `stable` keeps the app on that number until you write `stable` again. For a format change, first recover the complete backup listed for that version as below.

### Recover a named backup while stopped

Keep both services stopped. Use the exact folder name from **System** or `config/updates.jsonl` and its **from** version. Use an image with the recovery helper and replace the four placeholders below. Mount only the DocWeb state folder.

```sh
docker run --rm --network none -v STATE-FOLDER:/state IMAGE python3 -c 'from ftc.first_start import restore_offline
restore_offline("BACKUP-NAME", "FROM-VERSION")'
```

The command prints the selected folder, verifies the complete inventory, sizes and SHA256 checksums and keeps the present databases in a separate recovery folder. If it fails, leave the app stopped. A restore clears sessions and pending actions. Earlier users and passwords return. Restrict access until you have reviewed accounts and permissions.

For a normal installation the live user database is in the Docker volume `setup`. The command leaves a mark in the settings folder, and the worker puts the restored users into the volume at the next start.

### Renew the limited YAML certificate

If **System** or the worker log warns about the address or expiry, confirm the NAS address in the YAML and `smb_host` in `config/ftc.yaml`. Stop the app. Move both `certs/docweb.crt` and `certs/docweb.key` into a new private dated folder. Keep the pair together. Start the app to generate a new pair. Check the address, expiry and fingerprint before trusting the new certificate. To reverse this, stop again, save the new pair separately and put the original pair back.

For the normal installation there is no address in the YAML. The certificate stays with your settings. Keep the certificate and key together when restoring them.

## A5. If something does not work

| What you see | What to do |
|---|---|
| `String should match pattern '^[a-z]([-a-z0-9]*[a-z0-9])?$'` | The **Application Name** may hold only small letters, numbers and hyphens, without spaces. Type `docweb` |
| An error about YAML, or Save does nothing | A space or quotation mark may be missing. Repeat A1, step 3. Paste the full text again |
| `denied` or `unauthorized` while downloading | The image is private, and the sign in is missing, has ended or is wrong. See the start of A2 |
| `not found` or `manifest unknown` | The name or number in the line `x-image` is wrong. `stable` exists from version 1.11.0 on |
| **No options** | Ticking the box opens the update window for several apps. Cancel, untick the box and click the name **docweb**. In **Application Info** open the three dots and choose **Update**. |
| No **Update available** for a new version | Wait a day. Make sure **Check for Docker image updates** is on in the Apps settings. For a private image check that the sign in from A2 is still valid. To check sooner, you can run `sudo midclt -t 600 call app.image.op.check_update` in the TrueNAS shell, then reload **Apps**. This only checks and installs nothing. This internal TrueNAS command worked on 25.10.9. Other versions may lack it. |
| `port is already allocated` or `address already in use` | See A1 step 3 or choose a free **Port** in the limited form. Use that port in the browser |
| `cannot assign requested address` | For limited access check **Address of the NAS** against the TrueNAS address bar. Make and paste the text again |
| The app stops again, and the log of **docweb-worker** says `FTC_ADDRESS must be the address of the NAS` | Write only the number there, without `https://` and without `/` |
| The page does not open | Check the address and port. Use `https://` on the same network as the NAS. Wait two minutes after the first start |
| The code is not accepted | After a restart there is a new code. Use the last one in the log |
| The folder is not in the list, or is empty | Check the path and capitals. For the whole folder, restart after adding a dataset. For listed folders, check both lines as in A3 |
| The start page reports missing originals, and a dataset may be locked or not mounted | DocWeb holds the missing files. It retires nothing from that dataset, if it read the folder completely once before. Unlock or mount it and restart the app |
| Documents stay at "Waiting for night OCR" | Expected for scans with more than five pages |

See **Reinstall or move settings** in A3. Reinstalling keeps existing settings. To change the company name or OCR settings, edit `config/ftc.yaml` while stopped and restart.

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
docker build -t docweb:1.16.0 .
```

The browser warns about this certificate until you add `docweb.crt` to the trusted certificates of your computers.

## Step 4. Create the app

```sh
midclt call -j app.create "$(python3 -c 'import json,sys
print(json.dumps({"app_name":"docweb","custom_app":True,"custom_compose_config_string":open(sys.argv[1]).read()}))' "$DATA/config/compose.yaml")"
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
midclt call -j app.update docweb "$(python3 -c 'import json,sys
print(json.dumps({"custom_compose_config_string":open(sys.argv[1]).read()}))' "$DATA/config/compose.yaml")"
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

Delete removes the Docker volume `setup` including `place.json` and the live user database. The worker’s copy in the settings folder remains. It is renewed within a minute, so wait one minute after the last change of a user before you stop the app.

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
| Settings, the saved copy of the users, search index, certificate and the copies made at updates, in the DocWeb folder | The image of the present version, if you chose Remove Images |

TrueNAS removes only what belongs to Docker. The folders of DocWeb are ordinary folders of your NAS, so none of the boxes can reach them.

**Install it again:** For normal setup follow A3 including **Use these settings**. For limited access paste your saved text again. Way B: build the image if it was removed (last line of step 3), then step 4. Settings and users are still there.

**Clean up completely,** only if you want to and after a snapshot: delete the DocWeb folder and the Text Library yourself. Images of older versions: `docker images docweb` lists them, `docker rmi docweb:1.8.0` removes one. Text copies beside the documents end with ` - Full Text.md`. Some of them may have been written by people, so look before you delete any.

Over SSH, the same without removing the image: `midclt call -j app.delete docweb '{"remove_images": false, "remove_ix_volumes": false}'`

**Without TrueNAS:** `docker compose -f "$DATA/config/compose.yaml" down`. The same things stay.
