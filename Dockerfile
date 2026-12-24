FROM denoland/deno:bin AS deno

FROM python:3.13-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*
# yt-dlp needs a JavaScript runtime for YouTube.
COPY --from=deno /deno /usr/local/bin/deno

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY templates templates

RUN useradd --create-home app && install -d -o app -g app /app/work
USER app

# Listen on all interfaces inside the container; publish the port to choose who can reach it.
ENV HOST=0.0.0.0 PORT=8765 NO_BROWSER=1 PYTHONUNBUFFERED=1
EXPOSE 8765
CMD ["python", "app.py"]
