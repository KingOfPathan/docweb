# Publish DocWeb on GitHub

For the person who publishes a version. Users of DocWeb do not need this page. The build runs on GitHub, so nothing has to be installed on your PC.

Start with a private repository for tests. Make a second, public one later. **Never switch the private one to public.** Its old files, its activity and the logs of its builds would [become visible to everyone](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility).

| | Tests | Public |
|---|---|---|
| Repository | `docweb-test`, private | `docweb`, public, new and empty |
| Image | `ghcr.io/NAME/docweb-test`, private | `ghcr.io/NAME/docweb`, public |
| TrueNAS | signs in with a token | needs no sign in |

The image is named after the repository, so the two never mix.

## 1. What GitHub shows about you

Do this before the first upload. Private or public, write as if everyone will read it one day.

1. **Are you allowed to publish it?** If it was made at work, ask for a written yes first, also for a private repository.
2. **User name.** It is part of the address of the repository and of the image, and cannot be hidden. Take one that does not name you or your employer. Use a separate account if your present one does.
3. **Profile.** Leave name, company, location, picture and links empty, or write only what everyone may know. The name on the profile can appear next to every upload.
4. **E-mail.** **Settings**, **Emails**, switch on **Keep my email addresses private**. Uploads in the browser then carry [an address of GitHub](https://docs.github.com/en/account-and-profile/how-tos/email-preferences/setting-your-commit-email-address) instead of yours. Uploads made before that keep the old address.
5. **What you type.** Titles, descriptions, release notes and issues are stored too. Do not name people, companies, addresses or documents.

## 2. What you upload

- Only what is **inside** the folder of one release, for example `docweb-1.13.0`. Never older versions, PDF files, settings, logs, screenshots or documents.
- Upload the files exactly as they are in the release. Never upload the `install-limited.yaml` you filled in or the text the install form made. It holds the address and the folders of your NAS.
- A test looks in every file for e-mail addresses, office network addresses, folders of persons, keys and hidden data in pictures. It cannot know names. Search the folder for your own name, your company and its short form before every upload.

Something wrong was uploaded? Deleting the file is not enough, because the history keeps it. Delete the whole repository and the package, and start again. Change every password or key that was in it. What was public may have been copied already.

## 3. Private, for tests

1. Press **+**, **New repository**. Name `docweb-test`, **Private**, without README and licence, because the folder has both. **Create repository**.
2. **uploading an existing file**. Drag everything **inside** the release folder into the page, also the folder `.github`. **Commit changes**.
3. Check that `.github/workflows/release.yml` and `MANIFEST.sha256` are in the list of files. Without them nothing is built.
4. **Releases**, **Create a new release**. Under **Choose a tag** type `v1.13.0` and press **Create new tag**. Title `DocWeb 1.13.0`. **Publish release**. In a private repository only you see it.
5. **Actions** shows the build. It takes some minutes: building the image, all tests inside it, publishing. If a step fails, nothing is published and the step says why.
6. On your profile open **Packages**, **docweb-test**. It must say **Private**. Leave it so.
7. The release now has the files `install.yaml`, `install-limited.yaml` and `install-form.html` with the published image address. Check that the normal file can be pasted unchanged and warns about access to all pools. Only the limited template belongs in the form.

Builds of a private repository use the free allowance of your account. Storing images is free [at present](https://docs.github.com/en/billing/concepts/product-billing/github-packages).

**A token for the NAS.** TrueNAS needs it to download a private image.

1. On GitHub: **Settings**, **Developer settings**, **Personal access tokens**, **Tokens (classic)**, **Generate new token (classic)**. GitHub Packages [takes only this kind](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).
2. Note `TrueNAS`, an end date, and **only** the box `read:packages`. GitHub shows the token once. Treat it like a password and never put it into `install.yaml`.
3. Go on with [INSTALL.md](INSTALL.md), part A. It says where TrueNAS wants the token.

## 4. Public, after the tests

1. Go through sections 1 and 2 again.
2. Make a **new** repository `docweb`, **Public**, and do steps 2 to 5 of section 3 there with the release that passed your tests.
3. On your profile open **Packages**, **docweb**, **Package settings**, **Change visibility**, **Public**. A public image [cannot be made private again](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility).
4. In the repository open **Settings**, **Advanced Security** (**Code security** in some accounts) and switch on **Private vulnerability reporting**. Only public repositories have it. Without it the button named in `SECURITY.md` is missing.
5. On your NAS change `docweb-test` to `docweb` in the line `x-image`, so it reads `ghcr.io/NAME/docweb:stable`. Settings and users stay. A public image needs no sign in, and TrueNAS finds new versions by itself.
6. For the install form as a web page open **Settings**, **Pages** and choose **GitHub Actions** under **Source**. The page hosts both YAML files and shows the limited form of the newest release and is renewed after every complete build. A private repository has no page. Change the address of the page in `README.md`, `docs/INSTALL.md`, `docs/GUIDE.md` and `docs/WALKTHROUGH.md`, including the release links to your own.
7. Delete the token on GitHub and the sign in on TrueNAS. Delete the repository `docweb-test` and its package when you no longer need them.

## Every later version

Every version needs its own number. A version that was published is never replaced, the build refuses it. Test it in the private repository first.

1. Upload the files of the new release folder over the old ones, and delete files that are no longer in it.
2. Make a release with the new tag.
3. When the build has passed, it moves the tag `stable` to the new version. NAS that use `stable` then show **Update available**. A version with a letter part, such as `v1.13.0-rc1`, never moves `stable`, so you can try it first by its number.

## What the build checks

| Check | Why |
|---|---|
| The tag matches `ftc/common.py` and both installation templates use `stable` | Nobody installs something else than the name says |
| Every file against `MANIFEST.sha256` | A forgotten or broken upload |
| All programs and both languages are in the image | No half working image |
| All tests, inside the finished image, without network | The same Debian and Python as on the NAS |

The release also gets `packages.txt`, the versions of the Debian programs in the image. They have their own licences, which are in the image under `/usr/share/doc`. Their source code is at [debian.org](https://www.debian.org/distrib/packages).
