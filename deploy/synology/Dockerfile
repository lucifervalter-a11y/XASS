FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATABASE_URL=sqlite+aiosqlite:///:memory: HOME=/tmp
WORKDIR /opt/xass
COPY deploy/synology/requirements.txt ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY app ./app
COPY deploy/migrate.py ./deploy/migrate.py
COPY deploy/synology/intake.py ./deploy/synology/intake.py
USER 65532:65532
ENTRYPOINT ["python", "-I", "-B", "deploy/synology/intake.py"]
CMD ["verify"]
