# Stage 1: Frontend bauen
FROM node:22-slim AS frontend-builder

WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npx quasar build --mode pwa

# Stage 2: Python Backend
FROM python:3.12-slim

WORKDIR /app

# System-Dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Python-Dependencies – aus dem Lock (feste Versionen + Hashes), nicht aus den
# requirements.txt: Die haben nur Untergrenzen, und ein Bau ohne Cache zöge sonst
# ungetestet die neuesten Stände. Neu sperren: tools/abhaengigkeiten_sperren.sh
COPY requirements.lock requirements.lock
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

# Anwendungscode
COPY vtb_verein/ ./vtb_verein/
COPY backend/ ./backend/

# Nur die Sidecar-Tools ins Image (Zutritts-Sync, Teamtresor-Beitragslauf und -Meldung,
# Ticket- und Termin-Erinnerungen). Bewusst NICHT das ganze tools/-Verzeichnis: es enthält u. a.
# tickets.local.env (lokale Secrets).
# Jeder neue Sidecar-Dienst in docker-compose.yml braucht hier seine Zeile – sonst
# startet der Container und findet sein Skript nicht.
COPY tools/zutritt_sync.py ./tools/zutritt_sync.py
COPY tools/clubdeckel_beitrag_lauf.py ./tools/clubdeckel_beitrag_lauf.py
COPY tools/clubdeckel_meldung_lauf.py ./tools/clubdeckel_meldung_lauf.py
COPY tools/ticket_erinnerung_lauf.py ./tools/ticket_erinnerung_lauf.py
COPY tools/termin_erinnerung_lauf.py ./tools/termin_erinnerung_lauf.py

# Versions-Datei – Quelle für get_app_version() bzw. /api/app-info.
# Muss in /app liegen (= Path(app_info.py).parents[3]), sonst Fallback auf 0.0.1.
COPY VERSION ./VERSION

# Branding-Sätze mit ins Image: Ein Image für alle Instanzen, die Auswahl trifft
# VTB_BRANDING_PATH. Der VTB zeigt auf /app/branding/vtb (Wappen), eine fremde
# Instanz mountet ihr eigenes Verzeichnis oder lässt es weg — dann greift der
# ausgelieferte neutrale Satz. Kostet ~1,3 MB und spart einen zweiten Build.
COPY branding/ ./branding/

# Frontend-Build aus Stage 1 kopieren
COPY --from=frontend-builder /frontend/dist/pwa/ ./frontend_dist/

# Non-root User
RUN groupadd -r appuser && useradd -r -g appuser -d /app appuser
RUN mkdir -p /data /app/uploads && chown -R appuser:appuser /data /app
USER appuser

ENV PYTHONPATH=/app/vtb_verein \
    VTB_HOST=0.0.0.0 \
    VTB_PORT=8000 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health').read()" || exit 1

CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
