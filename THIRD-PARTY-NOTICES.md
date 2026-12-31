# Third-party software

DocWeb itself is under the [MIT licence](LICENSE). That licence covers only DocWeb's own files, not the software below.

## In this repository

| Part | Origin | Licence |
|---|---|---|
| Atkinson Hyperlegible (`ftc/static/*.woff2`) | Braille Institute of America, Inc. | SIL Open Font License 1.1, [full text](ftc/static/atkinson-OFL.txt) |

The icons, the background and the logo were made for DocWeb.

## In the container image

The image is Debian 12 with unchanged Debian packages. DocWeb starts these programs as separate processes or uses them as Python modules:

| Program | Used for | Licence, main part |
|---|---|---|
| Poppler (`poppler-utils`) | Reading PDF files | GPL 2 or 3 |
| Pandoc | Word, HTML and similar files | GPL 2 or later |
| Tesseract with English and Arabic data | Text recognition | Apache 2.0 |
| Python 3.11 | Running DocWeb | Python Software Foundation License |
| PyYAML, openpyxl | Settings, Excel files | MIT |
| xlrd | Old Excel files | BSD, 3 clauses |
| OpenSSL | Encrypted connection to the browser | Apache 2.0 |

These programs bring more Debian packages, each with its own licence. In the image, the licence and copyright notice of a package is in `/usr/share/doc/<package>/copyright`, and the full texts of the GPL and other common licences are in `/usr/share/common-licenses`.

## Source code

`packages.txt` of each release, also `/opt/ftc/PACKAGES.txt` in the image, lists every package with the name and version of its Debian source. Debian keeps the exact source of every version, free of charge:

`https://snapshot.debian.org/package/<source name>/<source version>/`

If you cannot get the source of a package there, open an issue and name the DocWeb version and the package.
