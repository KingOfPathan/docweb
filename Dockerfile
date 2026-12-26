# DocWeb image. Debian 12 packages only: no pip, no network at runtime.
# Base pinned by digest so a rebuild produces the same system. Change the digest only as a recorded upgrade.
FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e

# upgrade: the pinned base is older than some security fixes
RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends \
      poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-ara pandoc \
      python3 python3-yaml python3-openpyxl python3-xlrd openssl tzdata \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OMP_THREAD_LIMIT=1 \
    TZ=UTC \
    FTC_CONFIG=/state/config/ftc.yaml \
    HOME=/tmp \
    TMPDIR=/tmp

COPY ftc /opt/ftc/ftc
COPY CHANGELOG.md /opt/ftc/CHANGELOG.md
COPY docs /opt/ftc/docs
WORKDIR /opt/ftc
RUN python3 -m compileall -q ftc && dpkg-query -W -f '${Package} ${Version} source: ${source:Package} ${source:Version}\n' > /opt/ftc/PACKAGES.txt

# The build fails here if anything DocWeb needs is missing, so an incomplete image is never installed
RUN python3 -c "import yaml, openpyxl, xlrd, sqlite3; from ftc.extract import check_tools; from shutil import which; m = check_tools() + [x for x in ['openssl'] if not which(x)]; assert not m, m; sqlite3.connect(':memory:').execute('CREATE VIRTUAL TABLE t USING fts5(x)')" \
 && python3 -c "from ftc.web import DOCS, GUIDES; m = [f for f, *_ in GUIDES.values() if not (DOCS / f).is_file()]; assert not m, m" \
 && tesseract --list-langs | grep -qx eng && tesseract --list-langs | grep -qx ara

LABEL org.opencontainers.image.title="DocWeb" org.opencontainers.image.version="1.16.0" \
      org.opencontainers.image.description="Offline text copies and search for documents on a NAS"

CMD ["python3", "-m", "ftc", "worker"]
