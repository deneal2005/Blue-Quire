# Multi-platform official image manifest, pinned for reproducible Python/base OS.
# https://github.com/docker-library/repo-info/blob/master/repos/python/remote/3.13.18-slim-bookworm.md
FROM python:3.13.18-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    TMPDIR=/tmp \
    SMX_HOST=0.0.0.0 \
    SMX_PORT=8080 \
    SMX_DATABASE=/data/xerox.sqlite3 \
    SMX_STORAGE=/data/private-documents

# Poppler's pdfinfo verifies PDF page counts. Keep security updates current by
# installing the signed package from Debian's configured repositories.
RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils ghostscript \
    && rm -rf /var/lib/apt/lists/* \
    && pdfinfo -v \
    && groupadd --system --gid 10001 copera \
    && useradd --system --uid 10001 --gid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin copera \
    && install -d -m 0700 -o 10001 -g 10001 /data /data/private-documents

WORKDIR /app
COPY --chown=0:0 requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
# Intentionally copy only application assets, not the build context or secrets.
COPY --chown=0:0 app.py manage.py /app/
COPY --chown=0:0 smarth_xerox /app/smarth_xerox
COPY --chown=0:0 migrations /app/migrations
COPY --chown=0:0 static /app/static
COPY --chown=0:0 print_agent /app/print_agent
RUN chmod -R a-w /app

USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["sh", "-c", "umask 077; exec \"$@\"", "--"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; import json; r=urlopen('http://127.0.0.1:8080/api/health/ready', timeout=3); assert r.status==200 and json.load(r).get('ready') is True"]
CMD ["python", "app.py"]

FROM base AS test
USER 0
COPY --chown=0:0 tests /app/tests
RUN chmod -R a-w /app/tests
USER 10001:10001
CMD ["python", "-m", "unittest", "discover", "-s", "tests", "-v"]

FROM base AS runtime
