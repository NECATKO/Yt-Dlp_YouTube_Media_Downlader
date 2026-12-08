# Release Notes for v0.5.0

## GitHub Release Title
```
v0.5.0 - Web GUI, GIF mode, portable runtime and honest results
```

---

## GitHub Release Body

```markdown
# yt-dlp Downloader v0.5.0

The first release since v0.3.1. It also carries the work of 0.4.0, which was never published. Full details: [CHANGELOG.md](https://github.com/NECATKO/Yt-Dlp_YouTube_Media_Downlader/blob/v0.5.0/CHANGELOG.md).

## Highlights

### Local Web GUI ("yt-dlp Studio")
`Run_GUI.bat` / `bash run-gui.sh` / `downloader.py gui`, or `w` at the URL prompt. Download jobs with live progress and cancel, GIF preview and gallery, archive check and repair, and a settings editor. Standard library only. It listens on `127.0.0.1`; add `--lan` for PIN-protected phone access with a QR code (Wi-Fi or Tailscale). `downloader.py shortcut` puts it on the Desktop.

### Animated GIF
Mode 4 turns one video into a two-pass palette GIF (presets Small / Balanced / High or custom FPS and width, optional start and end time); `g` at the URL prompt converts a local video file.

### Push notifications
ntfy and/or Telegram when a download or GIF finishes or fails (`settings.notifications`, off by default).

### Fully portable
On first launch Python, yt-dlp, ffmpeg and Deno are downloaded into the program folder (`runtime/`), pinned with SHA-256 checksums. No administrator rights, nothing installed on the system. yt-dlp upgrades itself once a week.

### Honest results
A run is judged by what it left behind (the download archive and the files), not by yt-dlp's exit code: you are told what was downloaded, what was already there, what failed and what is missing. Archive check and repair (`a` at the URL prompt, or `downloader.py audit`) compares the archives with the disk.

### Also
- Archive mode keeps a whole channel with description, subtitles, thumbnail and metadata, paced against rate limits; a YouTube block stops the run instead of hammering on.
- Video ids in file names; compatibility MP4 profile (H.264 + AAC, verified); every setting in `config.json` (see `settings.example.json`).
- English interface; Windows and Linux (macOS support was dropped).

## Updating from v0.3.x
At the next launch the v0.3.1 `Run.bat` updates itself to v0.5.0, keeping `config.json`, `logs/` and `archives/`; that launch then downloads the portable runtime, which needs an internet connection and takes a few minutes. The old `.venv/` folder and `update.ps1` are no longer used and can be deleted. From now on the app is updated by unpacking a new release ZIP over the folder.

## Installation
- **Windows**: unpack `YtDlpDownloader-Portable.zip` and double-click `Run.bat` (console) or `Run_GUI.bat` (Web GUI).
- **Linux**: unpack it and run `bash run.sh` or `bash run-gui.sh`.

Check the download against `YtDlpDownloader-Portable.zip.sha256`.
```

---

## Git Tag Command

```bash
git tag -a v0.5.0 -m "v0.5.0 - Web GUI, GIF mode, portable runtime and honest results"
git push origin v0.5.0
```
