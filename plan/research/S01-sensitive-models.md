# S01 - Model spike for `media-sensitive`

Status: research only (card S01). No code, no weights, no installs in the repo.
Date of research: 2026-12-09. Author tier: M (researcher); needs tier-L review before S02 pins anything.
Scope: local (offline after one download), CPU-capable models that flag *possibly adult sexual content* in a
personal photo/video library, for the owner's own review. No face recognition, no age estimation, no identity.

Evidence labels used below: **[V]** verified by me in this session (fetched/hashed), **[R]** reported by the
upstream page/model card (not independently verified), **[E]** my estimate or general knowledge (unverified),
**[?]** not found.

## 1. Constraints recap (from AGENTS.md and HANDOFF sections 7-8)

- Primary: ONNX nudity detector with boxes (explainable evidence). Second opinion: CLIP-embedding classifier, ON by default.
- Balanced thresholds: uncertain -> `review`, never `sensitive`. Video: scene changes + 20 even points.
- Weights downloaded once, SHA-256 pinned, user cache, never committed. Prefer one pip dep (`onnxruntime`).
- Python 3.9+ stdlib + ffmpeg is the repo baseline (AGENTS.md rule 6); ML packages are `recommended`, base scan still runs.

## 2. Candidate comparison

### 2.1 Summary table

| # | Candidate | Output | Code licence | Weights licence | Weights size | ONNX | Input | Maintenance |
|---|---|---|---|---|---|---|---|---|
| A | NudeNet v3 (320n, 640m) | 18 classes + boxes + scores | **Ambiguous**: PyPI metadata MIT, bundled LICENSE file is AGPL-3.0 [V] | Not stated; built on Ultralytics YOLOv8 (AGPL-3.0) [E]; a mirror labels itself Apache-2.0 (cannot override upstream) | 320n 12.15 MB [V]; 640m ~104 MB [R, mirror listing] | Official (both) | 320x320 / 640x640 | Last release 3.4.2, 2024-07-03 [V]; author seeks maintainers [V]; upstream repo page requires login for anonymous access on 2026-12-09 [V] |
| B | OpenNSFW2 (Keras port of Yahoo open_nsfw) | 1 score (NSFW prob) | MIT [V] | Yahoo weights, BSD-2-Clause [E, README does not state it] | not stated [?] | **None**; needs Keras 3 + TF/JAX | 224x224 | PyPI 0.19.0, 2026-09-13 [V]; 551 stars [V]; Yahoo model discontinued |
| C | LAION CLIP-based-NSFW-Detector (head on CLIP embeddings) | 1 score 0-1 | MIT [V] | MIT (same repo) [V] | B/32 head zip 231,831 B (SavedModel 2.5 MB unpacked); L/14 head zip 1,094,585 B; H/14 `.pth` 22,182,219 B [V] | **No official ONNX**; B/32 is a TF SavedModel (AutoKeras), L/14 likewise, H/14 is PyTorch | embedding 512 (B/32), 768 (L/14) | 21 commits, models from 2022 [V]; stable but static |
| C2 | CLIP image encoder as embedder | embedding | MIT (Xenova repo) | MIT [V] | ViT-B/32 vision: fp32 351.7 MB, fp16 176.1 MB, int8 88.6 MB [V] | Yes (community export, `Xenova/clip-vit-base-patch32`) | 224x224 | HF last modified 2026-10-28 [V] |
| D | Falconsai/nsfw_image_detection (ViT-B/16) | 2 classes normal/nsfw | n/a (transformers) | Apache-2.0 [V] | 343 MB fp32 safetensors [V] | Community ONNX `onnx-community/nsfw_image_detection-ONNX` (13 files; licence field empty) [V]; INT8 ~87 MB [R via nsfwpy-onnx] | 224x224 | 1.39 M downloads, 1.2k likes, modified 2026-09-07 [V] |
| E | AdamCodd/vit-base-nsfw-detector | 2 classes | n/a | Apache-2.0 [V] | ONNX fp32 344.6 MB, int8 88.5 MB, q4f16 50.3 MB [V] | Official ONNX folder in repo | 384 [E] (card mentions no size here) | Modified 2024-12-03; 685k downloads [V] |
| F | Marqo/nsfw-image-detection-384 (ViT-tiny) | 2 classes | n/a (timm) | Apache-2.0 [V] | 22.4 MB safetensors, 5.6 M params [V] | **None** (export it ourselves) | 384x384 | Modified 2024-11-27; 739k downloads [V] |
| G | GantMan nsfw_model / nsfwjs | 5 classes (drawings, hentai, neutral, porn, sexy) | MIT (nsfwjs [V]; nsfw_model licence file not read [?]) | Not stated for weights [?]; training data not distributed | MobileNetV2 3.5 MB (nsfwjs bundled) [R]; Inception v3 larger | **None** (Keras .h5, TF .pb, TFJS); would need tf2onnx | 224 (MobileNetV2), 299 (Inception) | nsfwjs 9.0k stars [V]; models from 2019-2020 |
| H | Stable Diffusion safety checker (CompVis) | concept similarity | n/a | Card: "More information needed" [V]; historically CreativeML OpenRAIL-M [E] | ~1.2 GB [E] | None official | CLIP L/14 | Tuned for generated images, not photos; poor fit |
| I | Freepik/nsfw_image_detector | classifier | n/a | MIT [V] | not stated [?] | None found | not stated [?] | Not evaluated further: card gave no usable details |
| J | nsfwpy-onnx (PyPI wrapper) | 2 classes | MIT (package) [R] | Falconsai + ONNX Community | INT8 ~51-87 MB [R] | Yes | 224 | Wrapper only; reports ~270 ms/image [R, vendor figure] |

### 2.2 Per-candidate notes

**A. NudeNet v3** (best match to the plan: detector with per-region evidence)
- Classes (18) [V from README]: FEMALE_GENITALIA_COVERED/EXPOSED, FEMALE_BREAST_COVERED/EXPOSED, MALE_GENITALIA_EXPOSED,
  BUTTOCKS_COVERED/EXPOSED, ANUS_COVERED/EXPOSED, BELLY_COVERED/EXPOSED, ARMPITS_COVERED/EXPOSED,
  FEET_COVERED/EXPOSED, MALE_BREAST_EXPOSED, FACE_FEMALE, FACE_MALE. The two FACE_* classes must be ignored (we do
  no face/identity/gender features); they must not appear in any report.
- Models: `320n` (YOLOv8n based, 320x320, bundled in the wheel) and `640m` (YOLOv8m based, 640x640, separate download).
  Output tensor is YOLOv8 style: per anchor 4 box values then 18 class scores; the reference code applies
  score >= 0.2 then NMS (score 0.25, IoU 0.45) and `1/255` normalisation with RGB swap [V from reading the wheel's
  `nudenet.py`]. We can re-implement this in ~60 lines with numpy only (the pip package pulls `opencv-python-headless`
  for no reason we need).
- Hashes [V]: PyPI wheel `nudenet-3.4.2-py3-none-any.whl` 10,595,223 B, SHA-256
  `5937dbd84e5d8e5de038f08ffea5a1bb50a08475776bf2b4795914ce0eaf0331`; the `320n.onnx` inside it is 12,150,158 B,
  SHA-256 `c15d8273adad2d0a92f014cc69ab2d6c311a06777a55545f2c4eb46f51911f0f`. The same file is mirrored at
  `deepghs/nudenet_onnx` with the identical LFS SHA-256 (independent confirmation).
- 640m: official link `https://github.com/notAI-tech/NudeNet/releases/download/v3.4-weights/640m.onnx`. On 2026-12-09
  anonymous requests to the NudeNet repository, its releases and this asset were redirected to a login page [V], so the
  official URL cannot be relied on for anonymous download. Mirrors list a ~104 MB `640m.onnx` (HF Spaces / model repos),
  and one mirror snippet shows a hash starting `04fe3d77` which I did NOT verify. **No 640m hash is recorded here; S02
  must obtain the file from a mirror, hash it, and cross-check against at least two independent mirrors before pinning.**
- Licence caveat [V]: PyPI metadata says MIT, but the wheel ships `LICENSE`/`LICENSE.md` containing the AGPL-3.0 text.
  YOLOv8 (Ultralytics) is AGPL-3.0 [E], so the weights are a derivative of AGPL work. Practical reading for us: the skill
  repo does not redistribute the weights and runs them locally for the owner (no network service, no distribution), so the
  AGPL network/distribution clauses are not triggered, but the licence status is *unclear* and must be disclosed to the
  user in `references/ethics-limits.md`/README. Do not vendor or re-host the weights in our repo.
- Reported performance: no official benchmark [V]. A 2024 art-centric study found a relatively high false-positive rate for
  exposed female genitalia on generated images and frequent male-breast -> female-breast confusion [R, search summary of
  arXiv 2409.17156; paper not read in full because the PDF exceeded the fetch limit]. So expect false positives on art,
  statues, drawings and shirtless male torsos; this supports requiring a second opinion before `sensitive`.
- CPU speed: not reported upstream [?]. YOLOv8n at 320 px is a few GFLOPs; my estimate is tens of ms per image on a
  laptop CPU [E]. S02 must measure.
- Bias: no analysis published [?]. Class definitions are gendered (FEMALE_/MALE_); we use them only as region types.

**B. OpenNSFW2**: single probability; Yahoo's model is a ResNet-50 fine-tune, 224x224, discontinued upstream. Requires
Keras 3 plus TensorFlow or JAX (hundreds of MB, heavy on macOS arm64 and aarch64), no ONNX, weights downloaded from
`https://github.com/bhky/opennsfw2/releases/download/v0.1.0/open_nsfw_weights.h5` with **no checksum** (only an HDF5
magic-byte check) [V]. No accuracy or speed numbers in the README [V]. Rejected on dependency footprint and lack of
region evidence. Could be wrapped through a one-off ONNX conversion, but then we would host a derivative: not worth it.

**C. LAION CLIP-based-NSFW-Detector**: tiny MLP head on L2-normalised CLIP embeddings. The README gives no accuracy
numbers and warns that the training embeddings are not fully manually annotated [V]. Independent evaluation (arXiv
2312.16338, zero-shot): F1 0.882 on a 3-label NudeNet-derived set, 0.974 on AdultContent, but only 0.791 on LSPD with a
porn-class F1 of 0.692 [V from the paper's HTML]; the authors call the "sexy" label ill-defined across datasets. Reading:
good at coarse "adult content or not", weaker at explicit-vs-suggestive and on drawings/hentai.
- Files [V, I downloaded the small ones into a temp dir outside the repo and ran nothing]:
  `clip_autokeras_nsfw_b32.zip` 231,831 B, SHA-256 `78715ab9d64485167e8c9ade3b8e6761a17a16c24d114bd47431ac1dab46462b`;
  `clip_autokeras_binary_nsfw.zip` (L/14) 1,094,585 B, SHA-256 `905520bb0336accc73ee282c605d926aef90cf14248889d44b9cee50eef71f8a`;
  `h14_nsfw.pth` 22,182,219 B, SHA-256 `ed87167db4dd6676f921d37f3f1b26a1f32275724cb5e7925017277f435ca78e`.
  URL pattern: `https://raw.githubusercontent.com/LAION-AI/CLIP-based-NSFW-Detector/main/<file>` (note: `main` is a moving
  ref; pin by commit SHA or re-host as a release asset when S02 pins).
- The B/32 zip is a TensorFlow SavedModel (`saved_model.pb` 2.37 MB + 82 KB of variables). It cannot be run by
  onnxruntime directly. Options: (1) one-off conversion with `tf2onnx` done by the maintainers, result hosted and
  hash-pinned (MIT allows redistribution, but "weights never committed" means a release asset or HF repo, not the
  repo tree: user decision); (2) extract the dense-layer weights to `.npz` and run the 3-4 layer MLP with numpy
  (no extra runtime dep; needs a faithful architecture dump, to be verified by S02 against the TF model on a few
  synthetic embeddings); (3) fall back to model E (not CLIP-based).
- Embedder: head expects OpenAI CLIP ViT-B/32 image embeddings (512-d, L2-normalised, per the LAION code) [R]. The
  community ONNX export `Xenova/clip-vit-base-patch32` (MIT) provides `onnx/vision_model*.onnx` with these hashes [V]:
  fp32 `fd6e1402a588279d1723c7534d4bcba5bc0b14b47dfab0e46f8c47b8270d7d40` (351,685,709 B);
  fp16 `35c4e0fb0aeee527dcde1693520b214a34424a786babd530f35366bad5844efd` (176,080,659 B);
  int8 `0ab0c1b3ace708e539633af1744d5a95247fe4e14d3e08ff197ef82a6cb9bd93` (88,648,877 B);
  quantized `583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299` (89,117,001 B).
  Caveat: INT8 embeddings drift from the fp32 embeddings the head was trained on; S02 must measure cosine similarity
  and score deltas before allowing quantized weights. Correctness over speed: default to fp32 or fp16 unless proven equal.
  Also verify the exported graph outputs the *projected* `image_embeds` (not the pooled hidden state).
- Preprocessing mismatch risk: CLIP expects bicubic resize of the short side to 224 then a 224 centre crop, with CLIP
  mean/std. Centre crop discards the edges of wide photos; S02 should evaluate pad-to-square vs crop on synthetic cases.
- CPU speed: ViT-B/32 at 224 is ~4.4 GFLOPs; my estimate is 30-100 ms/image on laptop CPUs [E], to be measured.
- Bias/limits: CLIP itself shows documented performance disparities across race and gender [R, CompVis safety checker
  card quoting CLIP]; the LAION head inherits them. Calibration must include skin-tone gradients (already in the plan).

**D. Falconsai ViT** (binary normal/nsfw): Apache-2.0 [V]; trained on a proprietary ~80,000-image set, reported eval accuracy
0.9804 [R]; no bias or failure analysis [V]. 343 MB fp32 [V]. Community ONNX exists (licence field empty -> inherit
Apache-2.0 from base, to be confirmed). Hashes for the PyTorch weights [V]: `model.safetensors` SHA-256
`97b2ce64ec146884b37f98ee7944ca4891aa72f6827dc0cb10684a1cbecd5830`. No hashes recorded for the ONNX files (not fetched).
Good licence, no region evidence, large. Independent evaluations found ViTs weaker than CNNs when fine-tuned (arXiv
2312.16338) [V], though that is about their own training runs.

**E. AdamCodd ViT-base**: Apache-2.0, official ONNX folder with many quantisations. Reported (unverified) accuracy 0.9654,
AUC 0.9948 [R]. ONNX hashes [V]: fp32 `dce8f5af8509fee39c453b78a66076ead5c97321ddcee0ddfa16f67dc8286384` (344,569,044 B);
int8 `432763a6899ebc418c55f784b98f90565e5fc694c778d2ffcb0294b12f6a7404` (88,500,985 B);
q4f16 `8402aaf2e181980706e1e264727ca9c3b65cc96bd715d6969e75da4010f8b734` (50,302,325 B).
Best *permissively licensed, ONNX-native, non-CLIP* classifier; use as the documented fallback second opinion.

**F. Marqo ViT-tiny**: Apache-2.0, 22 MB, 384x384, trained on a proprietary 220k image set (real photos, drawings, rule34,
memes, AI images), claims 98.56% accuracy on its own test set and to beat A/E-style ViTs (comparison only in images) [R].
Very attractive size, but no ONNX export (we would need to export and host one) and training data is opaque.
Watch-list for S02 if the CLIP head path fails. SHA-256 of safetensors `6bf2e0f64a1d20169736c2836e3a787b12379fdc08ba87f7d94a7a3d58eeefce` [V].

**G. nsfwjs / GantMan**: 5-class (drawings, hentai, neutral, porn, sexy), MobileNetV2 ~90% and Inception ~93% accuracy
[R, README]; no bias analysis. Models are Keras/TF/TFJS only; ONNX would require our own tf2onnx conversion and the
weights licence is not stated. The extra classes (drawings/hentai vs photo porn) are valuable for edge cases but the
legal/provenance gap and the 2019 training data make it a poor primary. nsfwjs cannot be used from Python without
conversion.

**H, I, J**: H is built for diffusion outputs and its card has no licence; I has an MIT label but no usable card; J is a
wrapper around D. Not pursued.

### 2.3 What I could not find
- No independent, same-dataset benchmark of NudeNet v3 vs Falconsai vs OpenNSFW2 with false-positive rates [?].
- No published CPU timings for NudeNet v3 or the LAION head, so all speed numbers are estimates until S02 measures them.
- No newer (2025-2026) *detector with boxes* than NudeNet v3 surfaced; newer entries (Marqo, Freepik, AdamCodd) are binary
  classifiers. Apple/Android on-device systems are not usable outside their platforms (ideas only, per HANDOFF).

## 3. Recommendation

**Primary detector: NudeNet 320n** (YOLOv8n, 12.15 MB, official ONNX, boxes + exposed/covered classes), run through our
own numpy+onnxruntime code (no `nudenet`/OpenCV dependency), weights from the hash-pinned file above. Optional
`--thorough` profile with 640m once its hash is established from independent mirrors (S02 task).

**Second opinion (ON by default): CLIP ViT-B/32 embedder (Xenova ONNX, fp32 or fp16) + LAION B/32 head** converted once
to ONNX or numpy (see 2.2 C). It is the only candidate that matches the user's "CLIP classifier" decision, is MIT end to
end, is tiny on the head side, and catches drawings/memes/"suggestive" cases the detector misses. Total extra download
about 176-352 MB (one time).

**Fallback second opinion** if the head conversion cannot be validated: AdamCodd ViT-base ONNX int8 (88.5 MB, Apache-2.0,
published hashes). If both fail, ship detector-only with the second opinion reported as `unavailable` and all `sensitive`
decisions downgraded to `review` (fail closed to the safer user-facing tier).

**Rejected:** OpenNSFW2 (heavy deps, no ONNX, no checksum), Falconsai fp32 (size, no boxes), GantMan/nsfwjs (conversion,
unclear weights licence, old), SD safety checker (wrong domain, licence unclear).

**Licence disclosure to ship with the skill (non-negotiable):** NudeNet weights are derived from AGPL-3.0 YOLOv8 and the
upstream licence metadata is inconsistent. We neither bundle nor redistribute them; the doctor shows source, licence note
and SHA-256 before downloading, and the user confirms. Legal confirmation is an open item for the user/tier-L reviewer.

## 4. Combining scores into tiers ("balanced")

All numbers are provisional starting points for S04 calibration (tier L), not tuned values.

Per frame (or still image):
- `det_core` = max NudeNet score over {FEMALE_GENITALIA_EXPOSED, MALE_GENITALIA_EXPOSED, ANUS_EXPOSED, FEMALE_BREAST_EXPOSED}.
- `det_body` = max score over {BUTTOCKS_EXPOSED}. Ignore FACE_*, FEET_*, ARMPITS_*, BELLY_*, MALE_BREAST_EXPOSED,
  and treat *_COVERED as weak context only (they may nudge `review`, never `sensitive`).
- `clip` = LAION head probability (0-1).

Frame verdict (balanced):

| Tier | Rule (any frame, still image) |
|---|---|
| `sensitive` | `det_core >= 0.60` AND `clip >= 0.50` (both models agree); or `det_core >= 0.85` AND `clip >= 0.30` |
| `review` | `det_core >= 0.35`, or `det_body >= 0.50`, or `clip >= 0.70`, or (`*_COVERED` genitalia/breast >= 0.50 AND `clip >= 0.40`) |
| `safe` | otherwise |

Rationale: the detector gives where and what, the CLIP head gives holistic context, and the known weaknesses are
complementary (detector over-fires on art/statues/male torsos; CLIP head is weak on explicit-vs-suggestive and drawings).
Requiring agreement for `sensitive` implements "uncertain -> review, never sensitive". `--sensitive-at` and `--review-at`
scale the det/clip constants together (e.g. strict lowers them, lenient raises them); the structure stays fixed.
If the second opinion is unavailable, `sensitive` is not assignable and everything above the `review` rule is `review`.
Never combine by averaging scores across models (different calibration); use the rules above and log both raw scores.

## 5. Frame sampling and per-video aggregation

Sampling (user decision U2.5): ffmpeg scene changes `select='gt(scene,0.3)'` plus 20 evenly spaced instants.

Implementation notes:
- Extract with `-vsync vfr`/`-fps_mode vfr` and `showinfo` (or `-frame_pts`) so each frame keeps its timestamp; the scene
  filter must decode the whole file, so it costs one full decode per video (usually far cheaper than inference).
- Cap scene frames (e.g. 60 per video, evenly thinned) and drop frames within ~0.5 s of an already chosen instant, so a
  strobe/fast-cut clip does not produce hundreds of inferences. Always keep the 20 even points: they guarantee coverage
  of single-shot videos (no scene change = zero scene frames).
- Even points: use midpoints of 20 equal segments rather than 0 and 100 % (first/last frames are often black/fades).
- Scene-change frames sit right on cuts: fades, dissolves and encoder artefacts. Take the frame ~1-2 frames after the cut.
- Interaction: scene frames add *event-driven* coverage (new shot = new content), even points add *time-driven* coverage.
  They overlap on some clips, so aggregate on the union after de-duplication, never on counts that double-count.

Aggregation (per video and per Live Photo/burst unit):
- Per-frame verdict via section 4. Keep the full per-frame table (time, raw det, raw clip, top class) in `plan.json` so the
  reviewer can jump to the timestamp.
- Video tier = highest frame tier, **but** `sensitive` needs either >= 2 distinct frames at `sensitive` (>= 1 s apart) or
  one frame at `sensitive` with `det_core >= 0.85`. A single `sensitive` frame otherwise becomes `review`
  (glitch/blend-frame protection). Report `max`, `n_hit_frames / n_frames` and first hit time; do not use the mean
  (it dilutes short events). The HANDOFF text mentions "max + mean"; this research recommends replacing the mean by hit
  count/fraction, to be confirmed by tier L.
- Known blind spot: 20 points + cuts can miss a short event inside a long single-shot video (a 1 h video leaves a 3 min
  gap). Correctness-over-speed implies shipping a `--dense` option (e.g. 1 frame per N seconds with a capped total) and
  stating the limit plainly in `references/ethics-limits.md`; the default stays as decided by the user.
- Cost model [E]: ~(detector 20-60 ms + CLIP 50-150 ms) per frame; 80 frames/video is under ~15 s on a laptop CPU, so
  10k videos is a multi-hour overnight job. The skill needs resumable scans (cache per-file results keyed by SHA-256).

## 6. Dependency footprint

| Item | Finding |
|---|---|
| `onnxruntime` latest | 1.32.0 (2026-11-13), requires Python >= 3.11 [V]. Wheels for macOS arm64, Linux x86_64 and aarch64 exist for cp311-cp314 [V] |
| Python 3.10 | last release with wheels on all three platforms: 1.23.2 (macOS arm64, manylinux x86_64/aarch64) [V]; 1.24.x needs >= 3.10 then >= 3.11 |
| Python 3.9 | last: 1.19.2 (macOS `universal2`, Linux x86_64 13.2 MB, aarch64 11.5 MB) [V] |
| Wheel size | ~12-17 MB per platform for 1.19-1.24 [V]; 1.22 macOS wheels grew to ~34 MB in one case [V] |
| Extra runtime deps | `numpy` only (onnxruntime depends on it). No OpenCV/Pillow: decode and resize with ffmpeg (raw `rgb24` over a pipe) and do letterboxing/normalisation in numpy |
| NudeNet pip package | not needed; it would add `opencv-python-headless` |
| `open_clip` / `torch` | not needed: use the ONNX vision encoder; the head is a tiny MLP (ONNX or numpy). Avoids ~GB-scale installs |
| TensorFlow / `tf2onnx` | needed only once, by maintainers, to convert the LAION head; never by end users |

Doctor guidance: `requirements.tsv` should specify `onnxruntime` as `recommended` with a resolver-friendly range and
document that Python 3.9 users get 1.19.2 and Python 3.10 users 1.23.2 (pip resolves this automatically from
`requires_python`); the skill must still run its base scan and report "models unavailable" otherwise. Apple Silicon
CPU execution provider only (CoreML EP is optional and risks numeric drift: not for the default).
Weights cache layout proposal: `<user cache>/romualdoag-media-sensitive/<sha256>/<file>`, download via stdlib `urllib`,
verify SHA-256 before first use and on every load of a changed mtime, refuse on mismatch, `--offline` fails closed.

## 7. Pinning table for S02 (verified entries only)

| Artifact | Source URL | Bytes | SHA-256 | Licence note |
|---|---|---|---|---|
| `320n.onnx` (NudeNet 3.4.2) | `https://huggingface.co/deepghs/nudenet_onnx/resolve/main/320n.onnx` (also inside PyPI wheel 3.4.2) | 12,150,158 | `c15d8273adad2d0a92f014cc69ab2d6c311a06777a55545f2c4eb46f51911f0f` | AGPL/unclear, see 3 |
| NudeNet PyPI wheel 3.4.2 | PyPI `nudenet==3.4.2` | 10,595,223 | `5937dbd84e5d8e5de038f08ffea5a1bb50a08475776bf2b4795914ce0eaf0331` | as above |
| `clip_autokeras_nsfw_b32.zip` | `https://raw.githubusercontent.com/LAION-AI/CLIP-based-NSFW-Detector/main/clip_autokeras_nsfw_b32.zip` | 231,831 | `78715ab9d64485167e8c9ade3b8e6761a17a16c24d114bd47431ac1dab46462b` | MIT |
| `vision_model.onnx` (CLIP B/32 fp32) | `https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/main/onnx/vision_model.onnx` | 351,685,709 | `fd6e1402a588279d1723c7534d4bcba5bc0b14b47dfab0e46f8c47b8270d7d40` | MIT |
| `vision_model_fp16.onnx` | same repo, `onnx/vision_model_fp16.onnx` | 176,080,659 | `35c4e0fb0aeee527dcde1693520b214a34424a786babd530f35366bad5844efd` | MIT |
| AdamCodd `onnx/model_quantized.onnx` (fallback) | `https://huggingface.co/AdamCodd/vit-base-nsfw-detector/resolve/main/onnx/model_quantized.onnx` | 88,500,985 | `432763a6899ebc418c55f784b98f90565e5fc694c778d2ffcb0294b12f6a7404` | Apache-2.0 |
| NudeNet `640m.onnx` | official URL requires login now; mirrors only | ~104 MB [R] | **not verified** | AGPL/unclear |
| Converted LAION head (ONNX or npz) | to be produced and hosted by S02 | - | to be computed | MIT (derivative of MIT) |

The `resolve/main` URLs are moving refs: S02 should pin a HF commit revision in the URL and keep the SHA-256 as the real
integrity check. HF-reported LFS SHA-256 values were read from the HF API; the two small LAION/NudeNet files were also
hashed locally and the `320n.onnx` local hash matches the HF value.

## 8. Open risks

1. **NudeNet licensing and availability.** Inconsistent MIT vs AGPL-3.0 metadata, AGPL-derived weights, no named
   weights licence, author seeking maintainers, upstream repo unreachable anonymously on 2026-12-09, 640m asset only on mirrors.
   Mitigation: pin 320n by hash from two sources (PyPI wheel + HF mirror), disclose licence, do not redistribute.
   Needs user/legal acknowledgement.
2. **LAION head has no ONNX.** Conversion (or numpy port) must be validated against the TF model; hosting the converted file
   is a decision for the user (release asset vs generate at install time with TensorFlow). Fallback exists (model E).
3. **Quantisation drift.** INT8/FP16 CLIP embeddings may shift head scores; do not allow quantised weights until measured.
4. **False positives on art, statues, beach/swimwear, medical, babies, male torsos; false negatives on drawings,
   unusual poses, low light, partial crops.** Neither model has published bias analysis; CLIP shows documented
   race/gender disparities. Needs the skin-tone-gradient and edge-case calibration already planned (S04), plus a
   user-visible statement in `ethics-limits.md`.
5. **Sparse video sampling** can miss short events; dense mode needed and the limit disclosed.
6. **Child-safety constraint.** These models are not age estimators and we must not add one. The documented stop-and-report
   procedure in `references/ethics-limits.md` is the only handling; nothing here should be used to classify or characterise
   age.
7. **Unverified speed and accuracy.** All CPU timings are estimates and all accuracy figures are vendor or third-party,
   on datasets unlike a personal library. S02 must benchmark on synthetic images only; real-library audits stay in the
   audit lane with explicit user consent.
8. **Python version skew.** The newest onnxruntime requires Python >= 3.11; users on 3.9/3.10 get older ONNX Runtime
   builds. Test the op set (YOLOv8 export opset, CLIP export opset) against ORT 1.19.2 (Python 3.9) specifically.
9. **Supply chain.** Moving refs (`main`) and community mirrors; mitigated by SHA-256 pinning and refusing on mismatch.
10. **Report handling.** Detection class names are explicit; the report shows only blurred thumbnails and a coarse
    category (e.g. "exposed region detected"), not raw class dumps, unless the user opts in.

## 9. Proposal for S02 (scan.py, read-only)

1. Add `models.json` (name, URL with commit revision, bytes, SHA-256, licence note) from section 7; downloader with
   verification, `--offline` fail-closed, cache dir, consent prompt showing licence notes.
2. Numpy-only NudeNet 320n runner (letterbox-to-square, 1/255, RGB, YOLOv8 decode, NMS 0.25/0.45), verified against the
   reference `nudenet.py` output on synthetic images (shapes, gradients, text) for decode parity.
3. CLIP B/32 ONNX embedder + converted head; parity test against the TF SavedModel on random embeddings (tolerance
   1e-4) and fp32 vs fp16 vs int8 score-delta report. Decide the fallback (model E) by those results.
4. ffmpeg frame extraction with timestamps, scene + 20 midpoints, dedup window, per-video cap, resumable cache keyed by SHA-256.
5. Tier function from section 4 with `--sensitive-at/--review-at`, per-frame table in `plan.json`; mocked-classifier
   pipeline tests; real-model test skips without weights.
6. Benchmark script (synthetic only) reporting ms/image on macOS arm64 and Linux; record in this file's section 2.
7. Tier-L review items: confirm threshold structure (section 4), replace "mean" by hit-count in aggregation, decide the
   hosting of the converted head, accept the NudeNet licence disclosure.

## 10. Sources

- NudeNet PyPI metadata and description (3.4.2, 640m links): https://pypi.org/project/nudenet/ , https://pypi.org/pypi/nudenet/3.4.2/json
- NudeNet repository (README classes/variants; anonymous access currently redirects to login): https://github.com/notAI-tech/NudeNet
- NudeNet ONNX mirror with Apache-2.0 label and matching hash: https://huggingface.co/deepghs/nudenet_onnx
- OpenNSFW2: https://github.com/bhky/opennsfw2 , https://pypi.org/project/opennsfw2/ , weights loader https://raw.githubusercontent.com/bhky/opennsfw2/master/opennsfw2/_download.py
- LAION CLIP-based-NSFW-Detector: https://github.com/LAION-AI/CLIP-based-NSFW-Detector
- Falconsai: https://huggingface.co/Falconsai/nsfw_image_detection , ONNX community conversion https://huggingface.co/onnx-community/nsfw_image_detection-ONNX , wrapper https://pypi.org/project/nsfwpy-onnx/
- AdamCodd: https://huggingface.co/AdamCodd/vit-base-nsfw-detector
- Marqo: https://huggingface.co/Marqo/nsfw-image-detection-384
- Freepik: https://huggingface.co/Freepik/nsfw_image_detector
- onnx-community large ViT detector (MIT, 1.2 GB fp32): https://huggingface.co/onnx-community/vit-Large-nsfw-detector-ONNX
- CLIP ONNX export: https://huggingface.co/Xenova/clip-vit-base-patch32 ; CLIP-only ONNX of unclear licence: https://huggingface.co/Vijish/Clip-nsfw
- GantMan nsfw_model: https://github.com/GantMan/nsfw_model ; nsfwjs: https://github.com/infinitered/nsfwjs
- SD safety checker card: https://huggingface.co/CompVis/stable-diffusion-safety-checker
- Comparative study of nudity classifiers and safety checkers: https://arxiv.org/abs/2312.16338 (HTML https://arxiv.org/html/2312.16338v1)
- Art-centric nudity moderation study (NudeNet false positives; summary only): https://arxiv.org/abs/2409.17156
- onnxruntime release metadata: https://pypi.org/project/onnxruntime/
