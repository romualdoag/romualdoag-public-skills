# Recorded user decisions (media-convert)

Defaults below are the user's final choices. Do not re-ask; re-scan with a
different flag when the user wants something else.

- **D1 output `replace`**: the original moves to `media-convert-backup/<same tree>`,
  never deleted. Only the user empties the backup folder.
- **D2 audio**: AC-3/E-AC-3 become AAC (`copy` keeps them and stays compliant).
- **D3 interlaced**: kept interlaced; `bwdif` is opt-in (frame count x2).
- **D4 quality**: metrics below threshold apply and warn, including severe floors
  (a hardware encode below the severe floor is retried on the CPU instead, #531);
  structural and metadata-parity failures still block (`quality_warning_policy`).
- **Never touch**: Live motion parts (rule N4) and probable Live motion without
  ContentIdentifier (rule N4b: short video + same-stem still or motion-photo marker),
  Dolby Vision, spatial video, > 61 fps, Apple data tracks, reference folders,
  `*.photoslibrary`, cloud placeholders, files still syncing.
- **Defaults**: H.264 High CRF 18 (17 for height <= 576) or HEVC Main 10 CRF 20 for
  HDR/10-bit; x264/x265 preset `slow`; E2 recompress applies only at <= 90 % of the
  source (`--min-saving 0.10`); backup folder `media-convert-backup/`.

Rule ids and predicates: [decision-table.md](decision-table.md). How each file is
measured and what a result means: [quality.md](quality.md). What apply checks before
replacing anything: `../SKILL.md` §3.
