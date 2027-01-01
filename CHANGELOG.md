# Changelog

## [2.0.18] - 2027-01-01

### media-dedup — same-capture ContentIdentifier class + multi-stream HEIC decode (#675)

- New evidence class **same capture**: stills sharing the Apple `ContentIdentifier` (MakerNotes/Keys), the same `DateTimeOriginal` + `OffsetTimeOriginal` and the same camera model are candidates; they are only duplicates when the existing perceptual check confirms the same picture (allowing resize/rotation/format, including a 90/180/270-degree rotation fallback for copies whose orientation was lost). Confirmed pairs join a `same` group marked `same_capture`; a same-ID pair that fails the visual check (edit/crop/burst) stays `related`, never moved. An orphan JPEG-in-`.heic` with no same-ID partner is never flagged.
- Keeper rule for this class: highest resolution / original format wins (a real HEIC/HEIF beats a JPEG low-res copy; JPEG bytes in a `.heic` file rank last only in same-capture groups, so normal keeper ranking is unchanged).
- Live units move together: a same-capture loser keeps its motion video; findings on the loser report the extension mismatch (JPEG bytes in `.heic`, Google Photos low-res copy) with the Takeout `googlePhotosOrigin` explanation and when the loser's motion video is byte-identical to the keeper's.
- Metadata hints/report are always shown (people/GPS/description from the loser's Takeout JSON); `--merge-metadata` stays opt-in and writes the merged people/GPS/description into `<keeper>.xmp` with byte-identical undo, following #590.
- Decode: `simlib.py` parses the HEIF container (primary item, tile grid, `irot`, Exif orientation), selects the primary item stream or assembles the primary Tile Grid from its tile streams with ffmpeg `xstack`, and applies the displayed orientation in comparison, hashing and thumbnail paths. This fixes multi-stream iPhone 17/iOS 26 HEICs (several Tile Grid groups plus auxiliary images) where naive ffmpeg picked a tile/auxiliary stream and ignored `Rotate 90 CW`.
- Summary: `same-capture low-res copies: N groups (M files, X GB)`; if ffprobe has no HEIF item streams for tiled/multi-stream files, decode fails closed and `summary.txt` adds `HEIC not decodable: N` (no auxiliary-stream comparison). The candidate key uses the strict Apple `ContentIdentifier` (never the `MediaGroupUUID` fallback), the capture offset only from `OffsetTimeOriginal`/DateTimeOriginal, and a copy missing offset or subsec still reaches the visual check. Libraries without `ContentIdentifier` collisions keep the old plan/report shape (byte-identical `plan.json`/`report.csv`, no `same_capture`/`findings` keys).
- Tests: `plugins/media-dedup/tests/test_same_capture_675.py` (synthetic multi-group HEIC original + JPEG-in-`.heic` copy + identical Live motion videos, same-ID visually different -> related, orphan never flagged, primary Tile Grid + orientation decoder, rotation fallback, opt-in merge/undo, no-CID plan shape; fail-before on origin/main). Existing #589/#590/#591/#592/#593/#595 suites preserved.
- Version bump: all seven plugins at 2.0.18.

## [2.0.17] - 2027-01-01

### media-convert — benign full-decode noise is not repair-first (#674)

- The full-decode gate (scan) and the post-encode gate (apply) now reuse media-repair's stderr classification, moved into `shared/medialib.py` (`classify_decode_lines`, `decode_scrub`, `decode_jpeg_markers_ok`, `decode_audio_only_errors`, shared rules from #571): only real decoder-origin errors stay `repair-first`/R1; muxer/probe-only noise (null-muxer non-monotonic dts, alphamerge, mjpeg overread with exit 0 and intact markers) is informational.
- Scan records benign lines on the item as `decode_warnings` + an informational `flags` entry (shown in `report.html` and `review.csv`); planned class follows the codec as before (K1/E1/M1), never R1. Items and libraries without these lines keep byte-identical plans (no new keys/flags).
- `decode_result()` runs the gate with the same strictness as media-repair (`-err_detect crccheck+bitstream+buffer`); apply ignores benign noise on the output and still rejects real decoder errors (`decode errors: ...`).
- Tests: new `decode_noise_674_tests` (synthetic duplicate-dts HEVC fixture K1 with `decode_warnings`, hev1 M1 candidate, damaged MP4 still R1, clean plan without new keys, report.html/review.csv show the informational line, apply `structural_checks` accepts benign output and rejects a real error, cross-skill check that media-repair `diagnose.py` returns OK/informational vs DECODE_ERRORS on the same fixtures).

### media-organize — date priority Keys vs QuickTime and Takeout title collisions (#676)

- Videos with Apple `Keys:CreationDate` (explicit offset) and `QuickTime:CreateDate`/Track/Media dates that disagree beyond 2 min and not by a whole/quarter-hour UTC-local offset now prefer `Keys:CreationDate`; QuickTime and a filename matching that re-encode timestamp can no longer outvote Keys by consensus. The resolved conflict is recorded as `resolved: Keys:CreationDate preferred over QuickTime CreateDate ...` (`status: ok`, visible in `review.csv`/plan) and counted in `summary.txt` as `date conflicts resolved: N (keys vs quicktime)`; whole-hour/quarter-hour gaps keep the existing `conflict: timezone?` review policy.
- Two units whose Takeout JSONs share the same `title` but have different EXIF `DateTimeOriginal` dates stay separate and keep their own EXIF+JSON date (a title collision never overrides per-file evidence); each carries a `title collision: Takeout title shared ...` flag (listed in `review.csv`) and the summary reports `title collisions split: N`.
- Tests: new `date_priority_676_tests` (unit Keys vs QuickTime with non-tz gap and whole-hour guard; synthetic MP4 with Keys 2025-09-18 10:07:34-04:00 and all QuickTime/Track dates 2025-09-19 19:46:52 named from Keys; two synthetic JPEGs with the same Takeout title and different EXIF/JSON dates each named from its own date; summary lines and review.csv flags; existing priority tests unchanged). Docs updated (SKILL, date-sources.md, grouping.md, README).

### shared

- `shared/medialib.py` gains the shared decoder stderr classification helpers (also synced into every skill copy); `media-repair/diagnose.py` keeps its historical function names as aliases to the shared helpers. Existing #571 behaviour is unchanged and the repair suite stays green.
- Version bump: all seven plugins at 2.0.17.

## [2.0.16] - 2026-12-26

### media-convert — parity accepts the XMPToolkit writer stamp (#671)

- `XMP-x:XMPToolkit` (the ExifTool version that serialized the XMP packet) is allowlisted with condition `always` and the reason "XMP writer stamp: ExifTool rewrites it with its own version when it re-serializes the packet; holds no user content" (`references/parity-allowlist.tsv`, documented in `references/metadata.md`). On a real Takeout VP9 -> `--profile hevc` run, items whose XMP came from an older ExifTool were rejected only because ExifTool 13.68 rewrote the stamp from 12.87 while every XMP date and description stayed identical; such items now finish `done`.
- A differing `XMP-x:XMPToolkit` writer stamp (old -> new) is logged in the journal as information (`tags_allowed`), never a failure; path/layout statistics are not logged there to avoid noise.
- Guard test: the only XMP row allowed is the exact named `XMP-x:XMPToolkit` (never `XMP*` or any other XMP tag/pattern); `XMP-exif:DateTimeOriginal`, `XMP-xmp:CreateDate` and every other XMP tag remain strictly compared, and a change still FAILS (pure and end-to-end tests). `SPEC.md` allowlist notes updated.
- Tests: media-convert `c06_pure` guard/pure checks and `xmptoolkit_671_tests` (synthetic MP4 with an older `XMPToolkit` converts `done`, stamp becomes the installed ExifTool version, old/new is journaled, a changed `XMP-exif:DateTimeOriginal` is still rejected).
- Version bump: all seven plugins at 2.0.16.

## [2.0.15] - 2026-12-26

### media-convert — growth forecast per target profile + HEVC suggestion (#670)

- Growth forecast factors are now keyed by `(source codec, target profile)`: the compat/H.264 table is unchanged; the new HEVC table calibrates `vp9->hevc` (1.8x, range 1.1-2.7x, 51% >2x) and `av1->hevc` (1.6x, range 1.1-2.4x, 23% >2x) on the #597 synthetic suite (libx265 CRF 20 vs libx264 CRF 17/18; paired HEVC/H.264 median ratio 0.88 for VP9 and 0.94 for AV1). Mixed plans report non-default target profiles as `codec@hevc`; hwaccel keeps its 1.2 multiplier for both profiles.
- `--profile hevc` scans of VP9/AV1 sources now print HEVC-specific forecast factors/ranges instead of the H.264 ones; `profile: hevc` marks the stored forecast and pre-#670 HEVC plans recompute it.
- When a compat plan's forecast rejection share is high (>20%) and the HEVC forecast lowers it, `summary.txt`, `report.html` and `apply.py --dry-run` add `tip: --profile hevc (Apple-native) forecasts ~X.Xx, ~N rejections` with the trade-off (less universal outside Apple devices/older players; HEVC CRF quality policy unchanged; low-confidence 5 s synthetic estimate). The formatted line is stored in `growth_forecast.hevc_tip.line` so consolidate/space_plan print the same text; older compat plans without the field print no tip in any tool. The tip is omitted when already `hevc` or risk is low; the default stays `compat`.
- Low-risk compat plans keep the legacy `growth_forecast` key set and summary output byte-identical (golden fixture); `media-consolidate`/`space_plan.py` resolve forecasts per profile (including `codec@hevc` mixed entries) and surface the stored HEVC tip.
- Docs: `references/quality.md` "Size growth forecast" documents the per-profile tables, calibration method/ranges and the tip; SPEC/SKILL/storage notes and consolidate SPEC/stages updated.
- Tests: media-convert `growth_profile_670_tests` (VP9 compat/hevc scans, HEVC apply ratio within range, tip in summary/report/dry-run, no tip on hevc/low-risk golden, AV1 when libsvtav1 is present) + media-consolidate `test_convert_growth_670` (tip rendering, hevc plan, `codec@hevc` lookup).
- Version bump: all seven plugins at 2.0.15.

## [2.0.14] - 2026-12-24

### media-consolidate — convert runs after sensitive and declutter (#667)

- New stage order: `intake -> repair -> dedup -> organize -> sensitive -> declutter (optional) -> convert` (reverses #519). Convert reads only the year folders, so files moved/quarantined by sensitive (`_sensivel/`, `_sensivel/_quarentena/`) or declutter (`_declutter/`) are never encoded nor backed up; skipping sensitive or declutter never blocks convert.
- A `.nsfw` rename stays in the year folder and IS converted: the marker is kept in the converted output name and in the backup original (expected; the backup warning only fires if the marker is missing).
- Strict reverse undo: `convert -> declutter -> sensitive -> organize -> dedup -> repair`; undo sensitive is refused while convert is applied (run `undo --to convert` first); broader undo reverses convert before sensitive/declutter.
- Sensitive/declutter journal results recorded before convert still apply to converted files: reports/journal counts remain undoable, and release keeper resolution follows the sensitive rename/declutter moves to the convert backup.
- State files from the old `convert-before-sensitive` order are refused with a clear message, never reordered midway; current marker is `sensitive-before-convert`.
- Tests: new `test_order_667.py` e2e in the new order with full undo back to the starting hashes, quarantine exclusion from the convert plan, marker preservation, inverted undo guard, old-order refusal, skip independence, keeper resolution; existing suites updated.

### media-organize — GoPro factory-default reset dates (#668)

- GoPro detection from tags (Make/Model/UserData, handler `GoPro AVC`/`GoPro H.265`, firmware, Encoder) or file name (`GOPR*/GH*/GX*/GS*`, which survives Takeout re-encodes even without Make).
- Factory-default dates 2000/2001/2002/2009/2010/2013/2015-01-01 (2009-01-01..09) are rejected for any camera Make; for GoPro files the default day plus the next 7 days (Jan 1..8) is rejected too, covering multi-day reset sessions (the reset clock keeps running). Suspects always go to `_revisar/`, never filed by that date; clips with a correct clock outside the window are dated normally.
- Reset suspects are grouped into session clusters (`plan.json` `clusters`, `clusters.csv`, summary count) so one session is one decision.
- `recover_dates.py` accepts `--trip-window START:END` and dated `--reference-photos DIR` (`reference_photos.csv`), renders per-clip contact sheets with `--sheets`, and proposes a day and per-cluster offset in `cluster_recovery.csv` with separate day/time confidence: single-day window proposes the day (medium); multi-day window proposes no day until `--cluster-day ID=DATE`; `--cluster-time ID=HH:MM[:SS]` uses a matched start time (high); otherwise the offset is synthetic (noon start, real clock intervals preserved, time of day unknown). `--overrides FILE` writes the approval file with `approved_datetime` left empty.
- Approved overrides persist as an XMP sidecar beside the organised copy (journaled, undone with it), so rescanning DEST after apply keeps the corrected date instead of reverting to the reset default; `--overrides` on scan also works for any manual date override.
- Tests: new `test_gopro_668.py` synthetic fixtures for every default day incl. multi-day session and Takeout re-encode, correct-clock real clips not moved, clusters, recovery with trip window/reference photos, separate confidence, relative intervals preserved, XMP persistence + rescan, undo; existing fixture renamed.

Mudanças relevantes deste repositório são registradas aqui. O formato segue o
[Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e cada plugin segue
[SemVer](https://semver.org/lang/pt-BR/).

## [2.0.13] - 2026-12-24

O **media-declutter** ganha o passe opt-in de vídeos (`--video`, #641) e o
re-rank local keep/junk (`declutter_learn.py`/`--learn-model`, #643); os sete
plugins passam a **2.0.12**. Quem já tem os plugins instalados precisa
atualizar (veja "Como atualizar" no [README](README.md)); o Claude Code só
troca os arquivos instalados quando o número da versão muda.

### Adicionado

- **media-declutter** - passe opt-in de vídeos (`--video`, #641):
  `clip_origin.py` (decisão pura) + `clip_scan.py` (uma passada local de
  ffmpeg por vídeo candidato: `freezedetect`/`scdet`/`cropdetect`; freeze
  aberto no fim do arquivo fechado na duração => clipe estático = 1.0).
  Lista só `review`/`forwarded video` nunca `junk-candidate`, exige pelo menos
  duas famílias independentes (proveniência por nome de downloader, estrutura,
  texto queimado via OCR local só em clipes não resolvidos, fala opcional) e
  `video_likely` só com pista forte (nome de downloader ou frase
  motivacional/CTA multi-palavra); veto de câmera/Android/GPS vence, Live
  Photos/vetados/HEIC nunca são sondados, overlap de barras/OCR não persiste
  texto, OCR ausente só remove sinal, nenhuma rede/download, cache
  retomável no cache compartilhado; contadores só em summary/report.
- **media-declutter** - re-rank local opcional (`declutter_learn.py`,
  `--learn-model` no scan, #643): regressão logística stdlib sobre features
  determinísticas de metadados, labels locais keep/junk (rejeita labels,
  modelos e caches do media-sensitive e vice-versa), cache local sensível
  (0600, SHA-256 + versão de features/modelo, sem caminhos/labels,
  `--purge-cache`/`--delete-embeddings`), modelo privado com
  `only_reranks`/`never_auto_clear`/`never_propagates_labels`, avaliação
  held-out por grupo near-duplicate (usa `declutter_eval` quando presente)
  comparando cues/zero_shot/text_ratio/combined/probe/probe+text_ratio.
  Flag desligada mantém a saída idêntica; ordenação apenas, nunca propaga
  rótulo por grupo perceptual-hash.
- **shared/learn_core.py** - `fit_logistic`, `predict_proba`,
  `group_near_duplicates` e escrita JSON privada extraídos do
  `media-sensitive/scripts/learn_review.py` (saída byte-idêntica do
  media-sensitive, P9); cópias sincronizadas em media-sensitive e
  media-declutter.
- **Bump de versão** - os sete plugins passam a **2.0.13** (shared alterado);
  `shared/review_ui.py` e `shared/learn_core.py` sincronizados nas cópias e com `VERSION` 2.0.13.

### Testes

- `plugins/media-declutter/tests/test_video_641.py` (48 checks: freeze aberto
  fechado na duração, DoD negativos/positivos, OCR via shim Tesseract, privacidade
  de texto, paridade com flag desligada); `plugins/media-declutter/tests/test_learn_643.py`
  (66 checks: rejeição cross-label/modelo/cache, cache 0600 com versão e purge,
  rank sem copiar rótulo, modos do `--eval`, scan com flag desligada idêntico);
  `plugins/media-sensitive/tests/test_learn_review_613.py` (91 checks, saída
  byte-idêntica do media-sensitive, P9); `test_apply_638.py` e `run_tests.py`
  do media-declutter incluem os novos testes.

## [2.0.12] - 2026-12-24

Revisão agrupada e apply/undo no **media-declutter** (#638) e estágio
**declutter** opcional no **media-consolidate** (#642); os sete plugins
passam a **2.0.12**. Quem já tem os plugins instalados precisa atualizar (veja
"Como atualizar" no [README](README.md)); o Claude Code só troca os arquivos
instalados quando o número da versão muda.

### Adicionado

- **media-declutter / revisão e apply (#638)** - perfil `declutter` do
  `shared/review_ui.py` agora agrupa por `classe|origem|AAAA-MM-DD` (burst
  mensal/diário); voto em lote rotula só o grupo e o resume pula linhas já
  rotuladas. Novos `apply.py` e `undo.py`: só linhas `junk` aprovadas pelo dono
  (`--only labels.csv`) movem; dry-run com token; unidade inteira (membros,
  sidecars e JSON Takeout); unidade stale/mudada recusada; quarentena
  `_declutter/` por padrão com journal SHA-256 e undo byte-idêntico. Delete é
  opção explícita (`--action delete`, nunca pré-selecionada): lista completa,
  token ligado aos SHA-256 e dry-run, unidade inteira, recusa de sidecar extra
  ou hard-link/alias; undo reporta deletados como deletados por comando do
  usuário. Exclusão de Live Photo roda antes da de media-sensitive; unidades
  `_sensivel/`/`.nsfw.` nunca aparecem. Listas de skip de todos os irmãos
  (dedup, social_scan, convert, organize, repair, sensitive, consolidate)
  ignoram `_declutter/` e `_sensivel/`, com teste por skill.
- **media-consolidate / estágio declutter opcional (#642)** - `--with-declutter`
  no `init` (desligado por padrão; fluxo existente com saídas idênticas quando
  omitido); estágio `declutter` roda por último (depois de sensitive), com
  checkpoint, scan/dry-run/apply pelo irmão, token ligado ao plano, labels e
  journal; `skip --reason` e undo em ordem reversa obrigatória (desfazer
  declutter antes das etapas anteriores); doctor combinado e SKILL.md
  atualizados. Preserva #596/#597/#598 (jobs, growth, hybrid).
- **Bump de versão** - os sete plugins passam a **2.0.12** (shared alterado);
  `shared/review_ui.py` sincronizado nas sete cópias e com `VERSION` 2.0.12.

### Testes

- `plugins/media-declutter/tests/test_apply_638.py` (apply/undo/delete,
  revisão agrupada, listas de skip) e
  `plugins/media-consolidate/tests/test_declutter_642.py` (estágio declutter
  opcional, checkpoint, token, undo em ordem reversa); os `run_tests.py` dos
  dois plugins incluem os novos testes.

## [2.0.11] - 2026-12-24

Lista compartilhada de pastas de sistema/lixeira/snapshot e tags Android no
social-stamp (#646, #634); os sete plugins passam a **2.0.11**. Quem já tem os
plugins instalados precisa atualizar (veja "Como atualizar" no [README](README.md));
o Claude Code só troca os arquivos instalados quando o número da versão muda.

### Corrigido

- **todos os plugins** - `shared/medialib.py` ganha uma lista única e
  case-insensitive de pastas de sistema/lixeira/snapshot (`#recycle`,
  `@Recycle`, `#snapshot`, `@Recently-Snapshot`, `$RECYCLE.BIN`,
  `System Volume Information`, `lost+found`, nome exato); os scans do dedup
  (inclusive `social_scan.py`), organize, convert e sensitive, o walk do repair
  (que não tinha lista) e o consolidate (walks, archives, intake e repair)
  podam essas pastas e reportam contagens de pastas/arquivos em
  `plan.json`/`stats.json`/`summary.txt`; no dedup o `apply.py` também recusa
  um keeper dentro de uma delas (exact-delete e quarentena), então uma cópia
  reciclada nunca apaga a cópia da biblioteca (#646).
- **media-dedup** - o social-stamp passa a pedir `-Android*`, `-Encoder` e
  `-MajorBrand` apenas no `social_scan.py` (`SOCIAL_EXIF_TAGS`; o `EXIF_TAGS`
  global fica intacto para não afetar `is_transcoded()`/datas do organize) e
  `references/social_stamps.json` `no_camera_tags` inclui
  `AndroidMake`/`AndroidModel`/`com.android.manufacturer`/`com.android.model`;
  MP4 com chaves Android deixa de virar `no_camera=True`/`left_out`, arquivo
  Lavf reporta `encoder:Lavf`, e a chave do cache exiftool inclui a lista de
  tags (linhas com `EXIF_TAGS` padrão não são reutilizadas pelo social) (#634).
- **Bump de versão** - os sete plugins passam a **2.0.11** (shared alterado);
  `shared/medialib.py` e `shared/review_ui.py` sincronizados nas cópias dos
  plugins com `VERSION` 2.0.11.

### Testes

- `test_system_dirs.py` por plugin (dedup, organize, convert, sensitive,
  repair, consolidate) com fail-before no código antigo; dedup cobre plano com
  keeper em `#recycle` recusado pelo apply sem apagar a cópia da biblioteca.
- `plugins/media-dedup/tests/test_social_android_634.py` (fail-before:
  Android `no_camera=True`, Lavf sem encoder, cache padrão reutilizado) +
  `tests/test_shared_cache.py` `t_exif_key_tags`; P9: saída do media-organize
  byte-idêntica nos fixtures (`plan.json` menos `created`, `plan.csv`,
  `summary.txt`, `review.csv`).

## [2.0.10] - 2026-12-24

Passes opt-in locais de OCR e de detecção de screenshot por píxels no
media-declutter (#637, #639); os sete plugins passam a **2.0.10**. Quem já tem os
plugins instalados precisa atualizar (veja "Como atualizar" no [README](README.md));
o Claude Code só troca os arquivos instalados quando o número da versão muda.

### Adicionado

- **media-declutter - OCR opt-in local (#637)** - `scripts/textclass.py` com
  Tesseract CLI + `tessdata_fast` (Apache-2.0; decisão, licenças, tamanhos e
  latência em `references/ocr-engines.md`): OCR em candidatos de screenshot
  (marcador ou píxels), classes keyword/shape em memória
  (`keep_suggested`/`chat`/`review`/`screenshot_other`), persistindo apenas
  ids de categoria (`ocr_*`) e a razão numérica `text_area_ratio`; recibo
  dentro de conversa vira `review`, conversa vira `junk-candidate`/`chat`,
  sem match vira `screenshot_other` (nunca lixo). Falha de OCR por arquivo
  rebaixa candidato marcado para `review` (`ocr_failed`); linha só de píxels
  permanece `review` mesmo com chat no OCR. Sem texto OCR em saída,
  cache ou log; sem rede e sem instalar/baixar nada no scan; motor ausente
  gera um aviso, sai 0 e produz saída idêntica à sem `--ocr`. Flag `--ocr`
  desligada por padrão.
- **media-declutter - detecção de screenshot por píxels opt-in (#639)** -
  `scripts/pixels.py`: sonda ffmpeg 160x320 em Python puro (cobertura top-8
  4 bits, linhas uniformes, densidades de borda/plano/suave, barra de status,
  layout de balões de conversa), aspecto retrato >= 1.95, tamanhos de tela
  aprendidos de arquivos confirmados por marcador (sem tabela fixa), sem
  cache de quadros; só adiciona linhas `review` com motivo
  (`pixel_screenshot*`), nunca sobe para lixo sozinha; HEIC/HEIF, Live Photos,
  placeholders, vídeos e vetos continuam fora; ffmpeg ausente gera um aviso,
  sai 0 e mantém a saída idêntica à sem `--pixels`. Limiares não calibrados e
  números sintéticos com intervalos de Wilson em `references/thresholds.md`
  (calibração real fica para o cartão de avaliação).
- **media-declutter** - `requirements.tsv` ganha linha opcional `tesseract`
  (instalação/download de dados só com consentimento), `SPEC.md`,
  `README.md`, `SKILL.md` e `DEVLOG.md` atualizados; testes sintéticos novos
  para OCR, píxels, paridade sem motor/ferramenta, HEIC/Live/placeholder e
  privacidade (marcador renderizado nunca aparece em saída/cache/log).
- **Bump de versão** - os sete plugins passam a **2.0.10** (shared alterado);
  `shared/review_ui.py` sincronizado nas cópias e com `VERSION` 2.0.10.

## [2.0.9] - 2026-12-23

O **media-declutter** ganha a avaliação local opt-in e o bakeoff opt-in de
embeddings/texto (#636/#640); os sete plugins passam a **2.0.9**. Quem já tem
os plugins instalados precisa atualizar (veja "Como atualizar" no
[README](README.md)); o Claude Code só troca os arquivos instalados quando o
número da versão muda.

### Adicionado

- **media-declutter** - avaliação local opt-in (`declutter_eval.py`, #636):
  `declutter_scan.py --eval-inventory FILE` grava (off por padrão) um CSV
  privado local, fora da biblioteca, com todas as unidades analisadas
  inclusive `keep` (Live Photos, `_sensivel`/`.nsfw`, placeholders e unidades
  não lidas continuam ausentes); amostragem determinística por seed nos modos
  **uniforme** ou **estratos targeted** (`--stratum origin|class|subclass|kind`),
  nunca misturados; templates no protocolo do `review_ui.py` perfil
  `declutter` (`keep`/`junk`); métricas com intervalos de Wilson 95%: taxa de
  falso positivo em keepers recebidos de mensageiro (primária), em todos os
  keepers, recall/precisão de lixo, por classe e recall por subclasse; split
  treino/teste por grupo near-duplicate (dHash 9x8 + luma via ffmpeg; nunca
  propaga rótulo); resumo compartilhável só com contagens e JSON agregado sem
  caminhos/nomes (P12); script modelado no harness do media-sensitive,
  reproduzível a partir do seed em fixtures sintéticas; ~300 keepers
  rotulados com zero falsos positivos limitam a taxa abaixo de 1% (299
  unilaterais exatos / 300 regra de três / 381 Wilson bilateral,
  documentado em `references/eval.md`).
- **media-declutter** - bakeoff opt-in de embeddings/texto
  (`declutter_bakeoff.py`, `declutter_fetch_models.py`,
  `declutter_bakeoff_models.json`, `declutter_phash.py`,
  `references/model-bakeoff.md`, #640): candidatos pinados por commit
  Hugging Face + SHA-256 + tamanho verificados via API pública em 2026-12-23
  (CLIP ViT-B/32 vision int8 Xenova MIT 88.648.877 B com caveat de deployment
  out of scope da OpenAI, SigLIP2 base int8 onnx-community Apache-2.0
  94.553.333 B, PP-OCRv5 mobile det PaddlePaddle Apache-2.0 4.826.518 B;
  MobileCLIP rejeitado por licença research-only e classificadores públicos
  de meme rejeitados por licença/ONNX ausentes); zero-shot com vetores de
  texto pré-computados `keep/meme/card/ad/other` (não inventados nem
  embutidos), `junk_score` só ordena; testa pad-to-square contra center crop
  em card alto; compara `cues`, `zero_shot` e `zero_shot+text_ratio` (alpha);
  métricas de ranking (AUC, recall com FPR<=1%, FPR para recall 95%) sem
  escrever rótulo e sem propagar rótulo por grupo perceptual-hash; download
  só depois de mostrar licença/tamanho e consentimento (`--yes`), recusa
  arquivo sem pin ou com SHA/tamanho divergente, nenhum peso no repo/CI;
  testes mock sem download/numpy/onnxruntime em CI; scan default e opção off
  inalterados; **decisão no-go** para integrar ao scan (pesos não baixados
  nesta rodada e sem rótulos do dono; pendências honestas registradas na nota
  de pesquisa).
- Bump de versão dos sete plugins para **2.0.9** (arquivos shipped alterados:
  scripts/referências do media-declutter e bump de consistência entre os
  plugins/release); `shared/review_ui.py` sincronizado nas sete cópias com
  `VERSION` 2.0.9.

## [2.0.8] - 2026-12-23

Classificadores graduados opt-in no media-sensitive (#626); os sete plugins
passam a **2.0.8**. Quem já tem os plugins instalados precisa atualizar (veja
"Como atualizar" no [README](README.md)); o Claude Code só troca os arquivos
instalados quando o número da versão muda.

### Adicionado

- **media-sensitive** - classificadores graduados sem ONNX como passes extras
  opt-in no `review` (#626): `freepik-nsfw-detector` (MIT, EVA02-base 448 px,
  4 níveis; score = P(medium)+P(high), `low` sugestivo fora) e
  `lukejacob-nsfw-detector` (Apache-2.0, ViT-B/16 224 px, 5 classes; score =
  P(hentai)+P(porn), `sexy` fora). `scripts/export_graded_models.py` é o export
  local reproduzível e consentido: baixa config+safetensors pinados do HF,
  confere SHA-256/tamanho, exporta ONNX opset 17 no ambiente fixado
  (Linux x86_64, Python 3.13, torch 2.6.0+cpu, transformers 4.48.1, timm 1.0.15,
  safetensors 0.5.3, onnx 1.24.0, onnxruntime 1.32.0, numpy 2.5.5), valida inferência sintética e
  confere o pin do ONNX exportado
  (`freepik` 358.241.262 B `f2fd5ce8…af3805e`, fonte 172.725.672 B
  `024a9d48…8fdaa7ab`; `lukejacob` 343.357.620 B `9379dd3b…5069e79`, fonte
  343.233.204 B `54d25f4f…610fa1f`); os pesos nunca vão para o repo.
  `fetch_models.py` recusa os dois (sem ONNX hospedado) e `bakeoff.py`/
  `tiebreak.py` apontam para o exportador. Agreement report em 6 fixtures
  sintéticas (sem rótulos do dono): Freepik concorda 5/6 buckets com Falconsai
  int8 e Owen-s (MAE 0,0367/0,1315), Luke 5/6 com Owen-s (MAE 0,1421);
  inferência CPU mediana 1628,6 ms/img (Freepik) e 227,7 ms/img (Luke).
  Decisão em `references/model-bakeoff.md`: ambos adotados como passes
  experimentais opt-in, default off, tiers e quórum 75% inalterados; se
  encolhem o `unsure` real fica PENDENTE de rótulos do dono (nenhum número
  fabricado), descartando o que não encolher sem novos misses. Testes CI-safe
  em `plugins/media-sensitive/tests/test_models_626.py`.
- **Bump de versão** - os sete plugins passam a **2.0.8** (shared alterado);
  `shared/review_ui.py` sincronizado nas cópias e com `VERSION` 2.0.8.

## [2.0.7] - 2026-12-23

Correções de estado/cache e recuperação segura com o filesystem mudando ou
offline. Quem já tem os plugins instalados precisa atualizar (veja "Como
atualizar" no [README](README.md)); o Claude Code só troca os arquivos
instalados quando o número da versão muda.

### Corrigido

- **media-dedup / shared** - no Windows `st_ctime_ns` é o horário de criação,
  não de mudança: uma edição de mesmo tamanho com mtime restaurado devolvia o
  SHA-256 antigo do cache compartilhado (#649). A identidade do arquivo passa a
  usar o NTFS `ChangeTime` (`GetFileInformationByHandleEx`), e quando essa
  consulta falha o arquivo é tratado como não confiável (miss, nunca
  armazenado) em vez de cair no horário de criação; `ident_tuple`/`file_ident`
  seguem a mesma regra. No `scan.py` do dedup, `vget`/`vput` e a criação da
  tabela `v` capturam `sqlite3.Error` e degradam para sem-cache como o
  `SharedCache`, então um banco travado não aborta mais a varredura. Testes:
  `tests/test_shared_cache.py` (Windows simulado com `st_ctime_ns` congelado e
  ChangeTime avançando; edição de mesmo tamanho com mtime restaurado falha no
  cache antigo) e `plugins/media-dedup/tests/test_cache_identity.py`
  (`SQLiteDegrade`: banco travado em `vget`/`vput` e falha ao criar a tabela).
- **media-organize / media-repair** - `undo` tratava alvo ausente como "already
  gone" e gravava registro `undo`; com a pasta de volta, o undo revertia 0
  arquivos (#654). Raiz registrada no journal (`dest_root`; `src_root` no modo
  move) ou alvo ausente agora mantém o registro armado (nenhum registro `undo`
  é escrito) e sai não-zero; no repair_batch o output ausente é recusado sem
  journalar `undone`. Registros `pending` do organize passam a carregar o
  SHA-256 da origem (e `src_root`; `apply.py` pré-computa os hashes em paralelo
  com `--jobs > 1` antes de escrever qualquer pending, sem hash extra no
  `do_op`) e o undo verifica o destino antes de mover; arquivo estranho no alvo
  é deixado quieto (e um pending legado sem hash nunca é movido). Pasta de
  origem apagada em copy-undo ou subpasta apagada em move-undo continuam
  revertendo (recriação de pais como antes). Docs: SKILL/README/DEVLOG e
  `references/batch.md`. Testes fail-before:
  `plugins/media-organize/tests/test_undo_offline_654.py` (offline→online em
  copy/move, raiz de origem ausente, pasta de origem apagada, subpasta apagada,
  alvo estranho, pending com hash/legado, falha de leitura sem pending, kill
  seam com sha nos pendings) e `test_repair_batch.py`
  (`test_undo_offline_654`); `undo_wal_472_tests` atualizado para o novo
  contrato de alvo ausente.
- **Bump de versão** - os sete plugins passam a **2.0.7** (shared alterado);
  `shared/medialib.py` sincronizado nas sete cópias e `shared/review_ui.py`
  com `VERSION` 2.0.7.

## [2.0.6] - 2026-12-23

### Corrigido

- **medialib compartilhado** - segurança de caminho/rename (#647, #648):
  - `no_replace_rename`: o fallback de hard link + unlink agora só remove `dst`
    depois de provar que `src` ainda existe como o mesmo arquivo (inode/device
    iguais); se `unlink(src)` remover a origem e ainda assim lançar erro (pedido
    reencenado/interrompido), `dst` fica preservado como única cópia. O último
    fallback deixou de ser um `os.rename` simples no POSIX (que pode sobrescrever
    um destino criado na corrida): sem `renameat2`/`RENAME_EXCL` e sem hard
    links a chamada falha fechado com `OSError(ENOTSUP)` (#647).
  - Erros Windows 1 e 50 (sem suporte a hard link, mapeados para `EINVAL`)
    agora entram nas listas de fallback de media-dedup (`_link_noclobber`),
    media-sensitive (`_link_noclobber`) e media-repair (`link_backup`), com
    checagem extra de `winerror` 1/50 (#647).
  - `path_inside` compara também identidade de diretório (`st_dev`/`st_ino` +
    realpath canônico) subindo a cadeia de pais de `path` contra a pasta alvo,
    reconhecendo o mesmo diretório via UNC (`\\localhost\C$`, hostname, IP, FQDN)
    vs caminho local e bind mounts; `norm_path_key` normaliza admin shares locais
    do Windows para a forma de drive. Falha fechada (conta como dentro) quando
    a identidade não pode ser verificada, mantendo a proteção de `--reference`
    contra alias (#648).
  - Testes fail-before sintéticos: dedup `test_storage_move.py` e
    `test_path_guards.py`, sensitive `test_storage.py`, repair `test_storage.py`;
    `tests/check_repo.py` e `tools/sync_shared.py --check` verdes.

## [2.0.5] - 2026-12-23

### Adicionado

- **media-declutter** (novo plugin, #633/#635) - especificação de taxonomia e
  contrato de segurança (`plugins/media-declutter/SPEC.md`, decisões do dono em
  `plan/DECISIONS.md`) e varredura somente leitura `declutter_scan.py` baseada
  só em metadados: agrupa unidades de captura inteiras, pula placeholders sem
  ler (`ml.is_placeholder` antes de qualquer leitura), nunca analisa nem lista
  Live Photos (fail-closed, com e sem `ContentIdentifier`), HEIC não-Live só
  metadados (sem pixels no v1), exclui `_sensivel`/`.nsfw`, aplica vetos de
  keep (make/model ou exposição, GPS, favoritos; tag de pessoas não é veto),
  proíbe sinais isolados (EXIF/make/data ausentes, WhatsApp, duração curta,
  baixa resolução), trata prints úteis como review/keep, lê `UserComment`
  (EXIF e XMP) via `exiftool_json_cached(..., extra=ml.EXIF_TAGS + ["-UserComment",
  "-ExposureTime","-FNumber"])` sem alterar a lista compartilhada, lê
  title/origem do sidecar Takeout, reusa journals do media-organize para
  nomes/datas, nunca usa `-fast2` em vídeo e não chama ffmpeg (zero pixels);
  escreve `plan.json`, `review.csv`, `report.html` e `summary.txt` (contagens
  apenas). `DEVLOG.md` com 17 ciclos e testes sintéticos próprios.
- **shared/review_ui.py** - perfil `declutter` (labels `keep`/`junk`,
  cabeçalho `path,label,class,subclass,reasons`, grupos por classe, sem
  export consumível ainda), sincronizado em todas as cópias.
- **shared/medialib.py** - `SCREEN_RECORDING_NAME_TOKENS` e
  `screen_recording_name_token()` reutilizados por `media-dedup/social_stamp.py`
  e `media-declutter` (sem cópia de tokens).
- Bump de versão dos sete plugins para **2.0.5** (shared alterado) e novo
  plugin `media-declutter` na mesma versão de lançamento.

## [2.0.4] - 2026-12-23

### Adicionado

- **media-sensitive** - modelos extras opt-in no `review` (#624/#625):
  `owenelliott-safety-xs-onnx` ganha pin (MIT, commit `2b336257`, 13.137.569 B,
  SHA-256 `8c28c49d…6f3fb689`); OwenElliott s/xs/m corrigem o preprocessing
  (`normalize:false`: o grafo ONNX já embute normalização ImageNet + softmax e
  espera RGB 0-255) e mapeiam NSFL+NSFW -> sensitive, SFW -> safe
  (`sensitive_indices:[0,1]`, `sensitive_reduce:sum`, `max` e logits via
  softmax documentados/testados); `xs` mantido após critério/medição em 6
  fixtures sintéticas (black diff 0,2286; noise 0,0852 likely_safe vs 0,1376
  unsure). Falconsai int8/fp32: base Apache-2.0, conversão onnx-community com
  licença vazia/sem LICENSE (não confirmada) mantida experimental/opt-in com
  caveat no consentimento; irmão fp32 pinado (343.401.688 B, SHA-256
  `a4316a4f…a7d9c`) e `gpu_entry` no int8; `tiebreak.py`/`bakeoff.py` recusam
  int8 quando provider GPU é selecionado (apontam fp32 + fetch, nunca fingem
  GPU); int8-vs-fp32 em fixtures CPU diff máx 0,0053. `tiebreak.json`,
  `summary.txt` e `report.html` reportam concordância pairwise (cross-tab de
  buckets, taxa, MAE/max diff de score) e `--labels` reporta precision/miss
  rate por bucket e por passe + cross-tab só nos rotulados. Todos por nome via
  `--tiebreak-model`, consentimento/hash antes de download; quórum 75%,
  Marqo e saídas sem flag permanecem idênticos. Testes CI-safe em
  `plugins/media-sensitive/tests/test_models_624_625.py`; docs
  `references/tiebreak-models.md`, `references/model-bakeoff.md`, SKILL/README/
  DEVLOG.

## [2.0.3] - 2026-12-23

### Adicionado

- **media-dedup** - bakeoff opt-in e somente leitura de modelos locais para
  selo/wordmark social (#630): `scripts/social_bakeoff.py --plan SOCIAL_PLAN
  --models NAME[,NAME]` roda só nas linhas incertas (`likely`/experimental/
  name-only) do `social_plan.json`, nunca em `confirmed` (0 demovido por
  construção), reusa os 5 tempos/360 px/min(R,G,B)/cantos do `social_stamp`,
  mantém journal retomável por modelo (`bakeoff-<model>.jsonl`, chave hash,
  linha truncada tolerada, `--no-resume`) e grava só relatórios agregados
  (`social_bakeoff.json`/`.txt`) fora das raízes escaneadas; buckets advisory
  com quórum do dono `ceil(0.75*N)` para N>=2 (1 modelo = `single`, sem fingir
  quórum) e sem `--models` o CLI sai 2 sem mudar nada. `scripts/
  social_bakeoff_models.json` registra licença, URL de commit pinada +
  SHA-256 + tamanho, preprocess e status dos candidatos (Tesseract local
  baseline, PP-OCRv5 det/rec ONNX Apache-2.0, YOLO `.pt`/ONNX com caveats de
  licença/export, OWLv2/SigLIP2/DINOv2; pddlyp rejeitado sem licença); pesos
  nunca vão no repo/CI e não há download sem consentimento. Nenhum candidato
  foi integrado ao `social_scan.py`: o padrão validado de templates TikTok/
  Kwai/Likee fica intacto; medições sintéticas (Tesseract: 4/8 likely clean
  advisory, 2/2 FP em negativos de texto/overlay, 0 confirmed demovido,
  ~3,8 s/item CPU; candidatos ONNX não medidos por falta de consentimento) e
  decisão em `plan/research/SOCIAL-STAMP-MODEL-BAKEOFF.md` e
  `references/social-bakeoff.md`. Testes mock sem download e fixtures
  sintéticas em `tests/test_social_bakeoff_630.py` (52 checks; fail-before:
  runner/registry ausentes).

### Decidido

- **media-sensitive** - `latentdivergence/nsfw-detector-384-int8` (#627)
  **rejeitado** como passe extra do #621: o card e as tags declaram
  `base_model: Marqo/nsfw-image-detection-384` quantizado (int8, 8,0 MB vs
  22,5 MB), a mesma base já ligada como `marqo-nsfw-384-onnx`; proveniência
  fraca (0 downloads/0 likes, sem LICENSE, alegações não verificadas) e sem
  evidência independente/rótulos do dono; nenhum registry entry nem passe no
  `tiebreak.py` foi adicionado; razão e condição de revisita em
  `references/model-bakeoff.md`.

## [2.0.2] - 2026-12-23

### Adicionado

- **media-sensitive** - passes extras locais opt-in no `review` (#621/#623):
  `scripts/tiebreak.py --out OUT --tiebreak-model NAME` roda um modelo ONNX
  por invocação só nas unidades `review` (nunca `sensitive`/`safe`), reusa os
  tempos/scores armazenados, extrai todos os frames escolhidos de cada vídeo
  em uma chamada ffmpeg (#601) e mantém journal próprio retomável por modelo
  (`tiebreak-<model>.jsonl`). Grava score e bucket advisory
  (`likely_safe`/`unsure`/`likely_sensitive`) em `report.csv`, `report.html` e
  `review.csv`, com concordância entre passes em `tiebreak.json`; com N
  modelos o bucket só fecha com quórum `ceil(0.75*N)` (`--tiebreak-quorum`,
  default 0.75), 1 modelo não finge quórum, `--only-unsure` permite funilar os
  incertos e `--labels` reporta precision/miss rate por bucket. Buckets nunca
  mudam tier nem auto-limpam; mover para `sensitive` continua decisão
  explícita do dono. `marqo-nsfw-384-onnx` (Apache-2.0, 22.5 MB, hash fixado
  em `bakeoff_models.json`) é o primeiro passe extra, selecionável por nome,
  com recusa/consentimento antes de download e preprocessamento Catmull-Rom
  exato (paridade com o PyTorch upstream não validada; `bilinear` vs
  `catmullrom` medido em fixtures sintéticas e documentado em
  `references/tiebreak-models.md`). As UIs de revisão (`review_app.py` e
  `review_ui.py --profile sensitive`) ordenam e fazem voto em lote por bucket
  (ação explícita, sem propagação). Sem o passe extra, as saídas do scan
  continuam byte-idênticas.

## [2.0.1] - 2026-12-23

Correções depois da 2.0.0. Quem já tem os plugins instalados precisa atualizar
(veja "Como atualizar" no [README](README.md)); o Claude Code só troca os
arquivos instalados quando o número da versão muda.

### Adicionado

- **Repositório/CI** - `tests/check_repo.py` falha quando arquivos instalados de
  um plugin (`skills/**`, `.claude-plugin/**`, `README.md`, `LICENSE`,
  `QUICKSTART-WINDOWS.md`) mudam desde a base git sem bump de versão; docs e
  testes internos (`DEVLOG.md`, `SPEC.md`, `tests/**`, `evals/**`, `fixture/**`)
  ficam de fora. Base configurável por `REPO_VERSION_BASE`/`GITHUB_BASE_REF`,
  com `SKIP` claro sem git/base e override para CI/local; a 2.0.0 é a linha de
  base do lançamento anterior (#620).

### Corrigido

- **media-sensitive** - diretórios temporários `media-sensitive-*` deixados por
  varreduras interrompidas à força (SIGKILL/TerminateProcess) agora têm um
  marcador de dono (`.owner.json`: PID + horário + token) e são removidos no
  início da varredura seguinte quando o PID dono já morreu; varredura
  concorrente viva, diretório sem marcador, marcador inválido, symlink e
  diretório de outro usuário nunca são tocados (#628). Tensores crus de vídeo
  são apagados por quadro logo após a classificação;
  `references/privacy.md` documenta onde os temporários podem ficar e como
  limpar.

## [2.0.0] - 2026-12-23

Primeira versão publicada com tag e GitHub Release. A 1.0.0 circulou apenas pela
branch `main`; como o número da versão não mudava, quem já tinha os plugins
instalados podia continuar rodando os arquivos antigos (#620). Atualize as seis
skills juntas (veja "Como atualizar" no [README](README.md)).

### Mudanças de comportamento desde a 1.0.0

- **Lixeira do Google Takeout** fica de fora das varreduras por padrão
  (`--include-takeout-trash` inclui).
- **media-organize** não usa a data, o GPS nem as pessoas de um JSON do Takeout
  que contradiz a data da câmera ou que não pode ser corroborado; o arquivo vai
  para revisão.
- **media-consolidate** separa arquivos quebrados (`repair-list.csv`) de vídeos
  válidos em codec pouco compatível (`transcode-list.csv`).
- **media-sensitive** não retoma uma varredura interrompida na 1.0.0: ela
  recomeça. Com GPU, o segundo modelo passa a ser o fp32, que precisa ser baixado
  (`fetch_models.py --only adamcodd-vit-fp32`).

### Adicionado

- **media-repair** - reparo em lote (`repair_batch.py`: plano, dry-run com token e
  apply), também como estágio do media-consolidate; classificação dos erros do
  decodificador; corte sem perda de bytes sobrando no fim de um JPEG.
- **media-sensitive** - avaliação e calibração locais (`eval_review.py`), comparação
  de modelos de segunda opinião, reordenação opcional da revisão com cache local e
  grupos de quase duplicados, parada antecipada em vídeos.
- **media-consolidate** - `--social-labels` para aplicar só os selos aprovados na
  revisão, repasse de `--jobs`, `--hwaccel` e das opções de crescimento ao
  media-convert, aviso dos arquivos recentes demais (`--min-age`).
- **media-convert** - previsão de crescimento por codec de origem antes do apply e
  `--skip-growth-risk`.

### Melhorado e corrigido

- **media-dedup** - comparação de vídeos muito mais rápida em bibliotecas grandes,
  escolha da cópia mantida considera a informação de cada arquivo, menos ruído nos
  avisos de sidecar e itens `related` categorizados e ordenados.
- **media-repair** - menos falsos positivos (avisos benignos do decodificador,
  preenchimento após o fim do JPEG); as varreduras ignoram `media-repair-backup/`.
- **Windows** - nomes com caracteres fora da página de código não derrubam mais os
  scripts; o doctor encontra ferramentas recém-instaladas pelo winget; CUDA por
  wheels do pip.
- **media-consolidate** - selos já tratados pelo dedup não contam como recusa.
- **Doctor** - no Arch, os diretórios de Perl só entram no PATH no Linux.

## [1.0.0] - 2026-12-20

Primeiro lançamento público das skills para bibliotecas pessoais de fotos e
vídeos: as seis skills (`media-repair`, `media-dedup`, `media-organize`,
`media-convert`, `media-sensitive` e `media-consolidate`), todas na 1.0.0,
estáveis e com testes sintéticos.

### Adicionado

- **media-repair 1.0.0** - diagnostica e repara vídeos, fotos e áudios que
  "parecem corrompidos", localmente, com ffprobe/ffmpeg e, quando necessário,
  untrunc, exiftool, PhotoRec e ddrescue. Copia e confere o hash antes de qualquer
  reparo, escolhe o playbook pelo veredito, verifica o resultado e só substitui o
  original com pedido explícito e backup. Inclui lote retomável (`scan.py`),
  triagem de áudios, `--apple` (AVFoundation, macOS) e doctor que só instala depois
  da aprovação do usuário.
- **media-dedup 1.0.0** - encontra duplicados por conteúdo (bytes idênticos, ou a
  mesma imagem/vídeo reencodada, redimensionada, HEIC vs JPEG, girada ou baixada
  com selo de rede social), escolhe uma cópia a manter por regra explícita e move
  as demais para `_duplicados/`. Itens `related` (rajadas, cortes, filtros) são só
  listados; sidecars e parceiros Live Photo viajam junto. Plano, revisão
  (`report.html`), `apply` e `undo` com diário e SHA-256; nunca apaga nem toca
  pastas de referência. Inclui UI local de revisão e mescla de metadados opt-in.
- **media-organize 1.0.0** - renomeia e organiza pela hora local de captura
  (`AAAA/AAAA-MM-DD_HHMMSS.ext`, sufixo `_0001` só em colisão), mantendo sidecars
  XMP/AAE/Takeout JSON, Live Photos e pares RAW+JPEG juntos. Valida e recupera
  datas (relógio da câmera reiniciado, UTC/local, datas inventadas por
  Google/iCloud), aceita lista de exclusão por unidade inteira e traz guia de
  iCloud Photos no Windows. Plano, `apply` e `undo`; nunca sobrescreve nem apaga.
- **media-convert 1.0.0** - planeja (somente leitura) a padronização de vídeos
  para H.264/AAC em MP4 ou HEVC Main 10 para HDR/10 bits, com id de regra e
  motivo por arquivo; `apply` converte com portão de paridade de metadados,
  verificações estruturais e relatório de qualidade (SSIM/PSNR/VMAF), guarda os
  originais em `media-convert-backup/` e `undo` restaura. Nunca toca Live Photo
  motion, Dolby Vision, vídeo espacial, câmera lenta, `*.photoslibrary` nem
  placeholders de nuvem.
- **media-sensitive 1.0.0** - varredura local e somente leitura que sinaliza
  possível conteúdo sexual adulto para revisão, com dois modelos em concordância
  e relatório de miniaturas borradas; inclui revisão local em escala, exclusão
  obrigatória de Live Photos e HEIC e apply/undo com diário e SHA-256.
- **media-consolidate 1.0.0** - orquestra as skills irmãs em ordem fixa com
  aprovação antes de cada etapa; plano, dry-run com token, apply e undo completo,
  sem apagar arquivos.

### Segurança

- **Leitura de metadados (núcleo)** - os caminhos passam direto na linha de comando
  no POSIX e o arquivo de argumentos do Windows recusa quebras de linha e ancora
  caminhos relativos iniciados por `-`; um nome de arquivo malicioso não consegue
  mais injetar opções do exiftool durante varreduras somente leitura.
- **media-organize** - `apply` cria temporários com criação exclusiva e nome único:
  um link simbólico plantado no destino não é seguido nem movido para o arquivo
  final, e um arquivo do usuário com o sufixo antigo não é sobrescrito; o `undo` só
  limpa temporários registrados no diário.
- **media-convert** - `undo` verifica o SHA-256 dos sidecars de legenda antes de
  remover e deduplica os caminhos; um sidecar editado pelo usuário é recusado e
  mantido. `scan` recusa `*.photoslibrary` em raiz (inclusive via link simbólico),
  `--out`, `--cache` e pasta de backup antes de qualquer escrita.
- **media-repair** - `png_fix_crc.py` recusa `*.photoslibrary` na entrada e na saída.
- **media-organize / media-dedup** - `scan`, `social_scan` e `cross_root_report`
  recusam `--out`/`--cache`/saída dentro de `*.photoslibrary`.
- **Política única de links** - raízes com link simbólico ou junction do Windows são
  recusadas e diretórios ligados/loops (junction, bind mount) não são percorridos;
  placeholders de nuvem continuam preservados.
- **media-dedup** - o mesmo arquivo físico visto por caminho alternativo (junction,
  compartilhamento administrativo local, `subst`, bind mount ou hard link) conta
  como uma única unidade e aparece como alias; `apply` recusa grupos em que keeper e
  perdedor têm a mesma identidade física, evitando colocar a única cópia em
  `_duplicados/`.
- **Setup no Windows nativo** - a documentação do `win-setup.ps1` pede confirmação
  antes de provisionar e indica `-VerifyOnly` (e `-Hwaccel` no media-convert) para
  checagem sem download.

### Compatibilidade e correções

- **Checkout em LF** - `.gitattributes` normaliza os arquivos de texto para LF
  (fixtures de mídia preservadas como binárias; `.bat`/`.cmd` continuam CRLF), e o
  doctor ignora o CR de `requirements.tsv`; evita scripts quebrados em checkouts
  Windows com `core.autocrlf=true`.
- **Doctor de ffmpeg** - testa a capacidade do filtro `scale` (`force_divisible_by`)
  em vez de exigir versão `N.N`; builds git/snapshot compatíveis (ffmpeg >= 4.3) são
  aceitos e o número de versão fica só na mensagem.
- **Windows nativo sem `tzdata`** - o doctor mostra um passo manual acionável em vez
  de beco sem saída; `tzdata` passa a recomendado em media-organize e media-convert
  (organize funciona sem ele no fuso local padrão).
- **Fusos fixos negativos** - `--tz -03:00` passa a ser aceito em Python 3.9-3.13 em
  media-convert, media-sensitive e media-consolidate, com validação no parse.
- **media-dedup** - volta à regra D01 de escolha do keeper (a regra de orientação do
  #367 foi revertida) e acelera a comparação de vídeos e o agrupamento sem mudar
  veredictos nem thresholds (plano, relatório e miniaturas byte-idênticos no perfil
  sintético).

### Notas

- Seção atualizada em 2026-12-20 para o lançamento único v1.0.0 com as seis
  skills (decisão do dono em #449) e para incluir as correções de segurança e
  compatibilidade mergeadas após 2026-12-18. Atualize a data se a tag/Release
  for criada em outro dia.
- Requisitos: Python 3.9+, ffmpeg/ffprobe e exiftool; cada skill verifica o que
  falta com `check_prereqs.sh --json` e nada é instalado sem autorização.
- Plataformas: macOS, Linux e Windows nativo (PowerShell, `py -I`); detalhes de
  instalação, atualização (`install.sh --force`, `/plugin`) e suporte no
  [README](README.md).