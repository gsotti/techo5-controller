FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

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
