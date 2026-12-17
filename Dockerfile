FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ARG VERSION=dev
ENV TECHO5CTL_VERSION=$VERSION \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/app/data

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin techo5
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY LICENSE NOTICE ./
COPY techo5ctl ./techo5ctl
RUN mkdir -p /app/data && chown -R techo5:techo5 /app/data

USER techo5
VOLUME /app/data

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('WEB_PORT','8790'), timeout=3)"

CMD ["python", "-m", "techo5ctl"]
