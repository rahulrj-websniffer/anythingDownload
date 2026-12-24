# AnythingDownload

Paste a YouTube or YouTube Music link. The server fetches it as MP4 or MP3, then
you save it from the browser to wherever you like.

    ./run.sh

Opens http://127.0.0.1:8765.

- Needs Python 3.10+, ffmpeg, and Node 22+ or Deno.
- Chrome and Edge ask where to save. This needs localhost or https. Otherwise the
  browser does a normal download; turn on "Ask where to save each file" in its settings to choose.
- Playlist and album links (`/playlist?list=...`) arrive as one zip.
  A `watch?v=...&list=...` link downloads only that one video.
- Files wait in `work/` and are deleted after an hour, and whenever the app restarts.
- Each browser sees only its own downloads, with up to 3 in progress at a time.
- If downloads start failing, restart the app: `run.sh` updates yt-dlp on each start.

Settings (environment variables): `PORT`, `HOST`, `ALLOWED_HOSTS`, `WORK_DIR`,
`KEEP_MINUTES`, `NO_BROWSER`.

To let other devices on your network use it, give this computer's address:

    HOST=0.0.0.0 ALLOWED_HOSTS=192.168.1.20 ./run.sh

There is no login, so don't put it on the public internet as is.

Download only content you own or have permission to save.
