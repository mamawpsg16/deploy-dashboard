FROM python:3.12-slim

WORKDIR /app

# install deps first for better layer caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8501

# basic container healthcheck against the Flask index
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/')" || exit 1

# Serve the redesigned UI with gunicorn (Flask app `app` in app_web.py).
CMD ["gunicorn", "-b", "0.0.0.0:8501", "-w", "2", "--timeout", "120", "app_web:app"]
