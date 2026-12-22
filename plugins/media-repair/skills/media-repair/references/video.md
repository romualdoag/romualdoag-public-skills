# Video playbooks

All commands read `IN` (a copy) and write a new `OUT`. Use `-nostdin` in
automated runs and never pass an input path as output.

## Incompatible codec

Symptom: plays in VLC/mpv/Chrome but QuickTime, Photos, iPhone, a TV or
Windows "Films & TV" says it is damaged, shows only audio, or a black frame.
`diagnose.py` reports `INCOMPATIBLE_CODEC` (0 decode errors) and, with
`--apple`, `playable=false` for the video track.

Typical cases: VP9 or AV1 inside `.mp4` (WhatsApp/Telegram/Chrome/YouTube
downloads, screen recorders), HEVC on old Windows, Opus audio in MP4, MKV
on iPhone.

Convert only the incompatible stream; copy the rest:
```bash
# video -> H.264, audio copied
ffmpeg -nostdin -i IN -map 0 -c:v libx264 -crf 18 -preset medium -pix_fmt yuv420p \
       -c:a copy -movflags +faststart -map_metadata 0 OUT.mp4
# if the audio is also unsupported (opus/vorbis), add: -c:a aac -b:a 192k
# macOS hardware encoder (faster, larger): -c:v h264_videotoolbox -b:v 8M
```
`-crf 18` is visually lossless; the file may grow (H.264 is less efficient
than VP9/AV1). Verify with `diagnose.py OUT.mp4 --apple` -> `OK`.

## Missing index

`MISSING_INDEX`: the `mdat` (media data) exists but the `moov` atom (index)
was never written - camera/phone lost power, app crashed, card removed while
recording. Players say "cannot open". ffmpeg cannot fix this on its own.

1. Ask the user for a **reference file**: a healthy clip recorded by the same
   device, same app, same resolution/frame-rate/codec settings.
2. Check untrunc is installed (`bash scripts/check_prereqs.sh --json`, `untrunc` row), ask
   before installing (see prerequisites.md).
3. Run:
   ```bash
   untrunc REFERENCE.mp4 BROKEN.mp4            # writes BROKEN.mp4_fixed.mp4
   untrunc -s REFERENCE.mp4 BROKEN.mp4         # -s: step through unknown bytes (slower, more robust)
                                               #     writes BROKEN.mp4_fixed-s1.mp4
   ```
4. Diagnose the `_fixed*.mp4` file (untrunc also prints `Bytes NOT matched` -
   a few hundred bytes is normal; a large share means a poor reference); check the recovered duration with ffprobe.
   GoPro/DJI/Sony sometimes need `-sv` or a reference from the very same
   recording session.

5. If the `_fixed` file reports `DECODE_ERRORS` (typically non-monotonic
   timestamps on the last frames, where the recording was cut), re-encode it
   with the command in [Decode errors](#decode-errors) step 2 - a plain remux
   does not fix it. Expect to lose the final, incomplete frame.

If `moov` is missing **and** a large part is zeros, the recording itself may
not have reached the card - see recovery.md.

## Truncated

`TRUNCATED`: index or atom sizes point past end-of-file (incomplete
download/copy/sync). The tail is gone; salvage what exists:
```bash
ffmpeg -nostdin -err_detect ignore_err -fflags +genpts+discardcorrupt -i IN \
       -map 0 -c copy -movflags +faststart OUT.mp4
```
If the output is still broken, re-encode (next section). Then look for a
complete copy (sender, cloud, original device): it is the only way to get the
missing part back.

## Decode errors

`DECODE_ERRORS`: container OK, damaged packets (bit rot, bad sectors, network
corruption). `diagnose.py` runs the strict check `-err_detect crccheck+bitstream+buffer`
and names it in the verdict; the first lines are stored in `decode_lines`
(and `decode_errors_sample`). Muxer-only noise (`[null @ ...]` non-monotonic
dts on playable multi-stream HEVC) is informational, not damage. Escalate:
```bash
# 1) remux tolerating errors (no quality loss)
ffmpeg -nostdin -err_detect ignore_err -fflags +genpts+discardcorrupt -i IN -map 0 -c copy OUT_remux.mp4
# 2) re-encode so damaged frames are concealed/dropped and timestamps rebuilt
ffmpeg -nostdin -err_detect ignore_err -fflags +discardcorrupt -i IN \
       -map '0:v?' -map '0:a?' -c:v libx264 -crf 18 -pix_fmt yuv420p -c:a aac -b:a 192k \
       -movflags +faststart OUT_reenc.mp4
```
Expect visible glitches where data was damaged; report their timestamps from
the `decode_lines` / `decode_errors_sample` lines. If only one stream is broken,
re-encode that stream and `-c copy` the other. Audio-only errors (e.g.
`[aac @ ...] TNS filter order ...` or `Error submitting packet to decoder:
Invalid data found`, video clean) are marked `decode_audio_only`: copy the
video and re-encode only the audio, preserving the source sample rate and
channels (a full video re-encode is needless):
```bash
ffmpeg -nostdin -err_detect ignore_err -i IN -map 0:v:0 -map 0:a:0 \
       -c:v copy -c:a aac -b:a 32k -ar 8000 -ac 1 -af aresample=async=1 \
       -movflags +faststart -map_metadata 0 OUT.mp4
```
Use the source's `sample_rate`/`channels` and a compatible `-b:a` (32k for
8 kHz mono, 64k mono, 128k stereo); report the exact audio duration delta
(one AAC frame may be dropped). `scripts/repair_batch.py` picks this recipe
automatically from `decode_audio_only` and reports the delta in its journal
([batch.md](batch.md)).

## Other containers

- **MKV/WebM**: `ffmpeg -nostdin -i IN -map 0 -c copy OUT.mkv` rebuilds cues/index.
- **AVI**: missing index -> `ffmpeg -nostdin -fflags +genpts -i IN -c copy OUT.avi`.
- **MPEG-TS/MTS (camcorders)**: usually just remux to MP4 with `-c copy`.
- **A/V out of sync** after repair: `-itsoffset SECONDS -i IN` on one input
  plus `-map`, or re-encode audio with `-af aresample=async=1`.
