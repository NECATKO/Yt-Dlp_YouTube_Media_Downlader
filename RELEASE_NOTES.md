# Release Notes for v0.5.1

## GitHub Release Title
```
v0.5.1 - Safer archive repair, phone access and GIFs
```

---

## GitHub Release Body

```markdown
# yt-dlp Downloader v0.5.1

A bug fix and security release for v0.5.0. Updating is recommended, above all if you use archive repair or phone access (`--lan`). Full details: [CHANGELOG.md](https://github.com/NECATKO/Yt-Dlp_YouTube_Media_Downlader/blob/v0.5.1/CHANGELOG.md).

## Security (phone access, `--lan`)
- **The PIN could be skipped behind a reverse proxy.** Anything forwarded by `tailscale serve`, nginx or a tunnel on the same computer was trusted as local. Such requests now need the PIN.
- The PIN no longer appears in a request address: the QR link carries it in the part the browser does not send.
- A phone or other remote client can no longer open local files by path, or download from this computer or its private network.
- A custom `--pin` must be exactly 6 digits.

## Fixed
- **Archive repair with the download drive unplugged** planned to remove every record. Those records are now reported as *cannot be checked* and left alone.
- **A GIF without an end time** could turn a whole episode into several gigabytes. GIFs over 60 seconds, or estimated above 200 MB, now have to be confirmed.
- **The live job panel** no longer freezes after a dropped connection; it reconnects to the job.
- **Stopping the Web GUI** with SIGTERM or by closing the terminal (Linux) no longer leaves ffmpeg/yt-dlp running.
- **A channel archive whose listing failed** could be started under the channel's handle instead of its id; it now stops before downloading.
- Saving settings no longer lowers the version of a `config.json` written by a newer app; comment lines in archive files are not read as video ids.

## Changed
- **Web GUI downloads run one at a time**, in the order you started them, so that they do not provoke a YouTube block. Waiting ones show as *queued* and can be cancelled.
- API clients that want a GIF longer than the limits send `gif.allow_long: true`.

## Updating
- **From v0.5.0**: close the app and unpack the new ZIP over the program folder. `config.json`, `logs/`, `archives/`, `downloads/` and `runtime/` stay as they are.
- **From v0.3.x**: `Run.bat` updates itself at the next launch, then downloads the portable runtime (needs an internet connection, takes a few minutes).

## Installation
- **Windows**: unpack `YtDlpDownloader-Portable.zip` and double-click `Run.bat` (console) or `Run_GUI.bat` (Web GUI).
- **Linux**: unpack it and run `bash run.sh` or `bash run-gui.sh`.

Check the download against `YtDlpDownloader-Portable.zip.sha256`.
```

---

## Git Tag Command

```bash
git tag -a v0.5.1 -m "v0.5.1 - Safer archive repair, phone access and GIFs"
git push origin v0.5.1
```
