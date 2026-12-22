# Audio playbooks

## Bad header

`BAD_HEADER` on WAV: the RIFF/data size fields do not match the file (recorder
crashed, copy interrupted). The samples are intact; rewrite the header:
```bash
ffmpeg -nostdin -err_detect ignore_err -i IN.wav -map 0 -c copy OUT.wav
```
If ffprobe cannot read the header at all but you know the format (e.g. 48 kHz,
24-bit, stereo from the recorder settings), import the payload as raw PCM:
```bash
ffmpeg -nostdin -f s24le -ar 48000 -ac 2 -i IN.wav -c:a pcm_s24le OUT.wav
```
(try `s16le`/`s32le`/`f32le` and 44100/48000/96000 until it sounds right;
skip the first 44 bytes with `-skip_initial_bytes 44` if the old header remains.)

## Decode errors (MP3, AAC/M4A, FLAC, OGG)

The decoders conceal damage silently; `diagnose.py` enables strict checks
(`-err_detect crccheck+bitstream+buffer`, named in the verdict) so it surfaces
as `DECODE_ERRORS`. The first lines are stored in `decode_lines` /
`decode_errors_sample`. Re-encode only the audio, tolerating errors:
```bash
ffmpeg -nostdin -err_detect ignore_err -i IN.mp3 -map 0:a -c:a libmp3lame -q:a 2 OUT.mp3
ffmpeg -nostdin -err_detect ignore_err -i IN.m4a -map 0:a -c:a aac -b:a 256k OUT.m4a
ffmpeg -nostdin -err_detect ignore_err -i IN.flac -map 0:a -c:a flac OUT.flac
```
Damaged spots become short gaps/clicks; report where (`decode_lines` /
`decode_errors_sample`). For an MP4/MOV whose video decodes cleanly and only
the audio stream errors (e.g. AAC `TNS filter order` / `Invalid data found`),
copy the video and re-encode only the audio, keeping the source sample
rate/channels (`scripts/repair_batch.py` does this automatically and reports
the audio duration delta; [batch.md](batch.md)):
```bash
ffmpeg -nostdin -err_detect ignore_err -i IN.mp4 -map 0:v:0 -map 0:a:0 \
       -c:v copy -c:a aac -b:a 32k -ar 8000 -ac 1 -af aresample=async=1 \
       -movflags +faststart -map_metadata 0 OUT.mp4
```
For lossless sources (FLAC/WAV) prefer a lossless output.

## Truncated

`.m4a` from a voice-memo/recorder app that crashed behaves like a video with a
missing index - use `untrunc` with a healthy recording from the same app
(video.md#missing-index). Truncated MP3/WAV: re-encode / rewrite header as above.

## Metadata

Tags (title, artist, cover) can be copied back with
`exiftool -tagsFromFile IN -all:all -o OUT_meta.ext OUT.ext` or ffmpeg
`-map_metadata 0`.
