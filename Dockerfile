FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

RUN groupadd --gid 10001 pdm \
    && useradd --uid 10001 --gid pdm --no-create-home pdm \
    && install -d -o pdm -g pdm /data /data/vault

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY add_user.py alembic.ini auth.py db.py main.py models.py naming.py organization.py provision_org.py storage.py ./
COPY migrations/ ./migrations/

USER pdm
EXPOSE 8000
CMD ["sh", "-c", "python -m alembic upgrade head && exec python -m uvicorn main:app --host 0.0.0.0 --port 8000"]
