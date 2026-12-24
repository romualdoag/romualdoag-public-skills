# Uncalibrated thresholds, features and synthetic checks

Everything here is **uncalibrated**: the DECLUTTER-EVAL card has not yet
measured these rules on a real library. Numbers below come from deterministic
synthetic fixtures only and must not be read as real-world performance.

## Pixel screenshot probe (`pixels.py`)

The scanner probes an image only when `--pixels` is on, the whole capture
unit is non-HEIC/HEIF image files (HEIC is metadata-only; Live Photos,
placeholders, fresh and keep-vetoed units are skipped first), and metadata
gives a portrait aspect (`height / width >= 1.95`). ffmpeg decodes one
160x320 rgb24 frame; all features are computed in pure Python. No frame or
feature cache is written.

Features: 4-bit/channel top-8 colour coverage, near-uniform row fraction,
edge density (luma delta > 24), flat-neighbour ratio (delta 0), smooth-gradient
ratio, mean gradient, status-bar strip uniformity (top/bottom 5%), dominant
background ratio, left/right chat-bubble row layout, and `learned_screen_size`.
Screen sizes are learned from marker-confirmed files in the same scan
(exact `(width, height)` pairs); there is no hard-coded resolution table.

Thresholds in `pixels.THRESHOLDS`:

| Threshold | Value |
|---|---|
| `min_portrait_aspect` (height/width) | 1.95 |
| `top8_coverage_min` | 0.78 |
| `uniform_rows_min` | 0.045 |
| `edge_density_min` | 0.012 |
| `chat_edge_density_min` | 0.008 |
| `flat_neighbor_ratio_min` | 0.45 |
| `status_bar_uniform_min` | 0.55 |
| `chat_layout_min` | 0.10 |
| `uniform_row_tolerance` | 10 |
| `hard_edge_luma` | 24 |

Rule (all require `flat_neighbor_ratio >= 0.45` and `edge_density > 0`, which
rejects dark/smooth gradient photos):

- `pixel_chat_layout`: chat layout >= 0.10 and edge density >= 0.008;
- `pixel_flat_ui`: top-8 coverage >= 0.78 and edge density >= 0.012;
- `pixel_ui_bars`: uniform rows >= 0.045, status-bar uniformity >= 0.55 and
  edge density >= 0.012.

Any trigger produces a `review` row with subclass `screenshot` and reason
`pixel_screenshot` plus the trigger token(s); `pixel_learned_screen_size` is
added when the dimensions match a screen size learned from marker-confirmed
files. This tier never raises a row above `review` by itself.

### Synthetic smoke calibration (not real data)

Deterministic fixtures in the plugin test suite: four screenshot-like portraits
(chat layout, flat UI page, video-call screenshot, screenshot of a photo) and
four photo-like portraits (night scene, smooth selfie-like, sky+trees, warm
textured frame); one landscape flat screen is also skipped by the aspect rule.

| Rule | Screenshot-like flagged | Photo-like false flags |
|---|---|---|
| Combined conservative rule (above) | 4/4 = 100% (Wilson 95% 51-100%) | 0/4 = 0% (Wilson 95% 0-49%) |
| Audit rule ported directly (top-8 >= 78% OR uniform rows >= 4.5%, portrait aspect >= 1.95) | 4/4 = 100% (51-100%) | 4/4 = 100% (Wilson 95% 51-100%) |

That is why the extra flat/edge/chat/status checks exist: the direct audit
rule flags every smooth/night fixture. Real-library precision, recall and
false-flag intervals must come from DECLUTTER-EVAL before any threshold is
trusted; with n=4 synthetic negatives the 0/4 upper bound is still ~49%.

## OCR text classes (`textclass.py`)

- Keep terms (payment/proof/travel, pt-BR + en, accent-insensitive):
  comprovante, recibo, pagamento, pago, pix, transferencia, boleto, fatura,
  extrato, nota fiscal, cupom fiscal, saldo, cartao de credito/debito,
  parcela, fechamento, receipt, invoice, payment, paid, proof of payment,
  bank transfer, statement, balance, transaction, purchase, ticket, boarding
  pass, boarding, reserva, booking, reservation, itinerary/itinerario, hotel,
  check-in/checkin, check-out/checkout, voo, flight, passagem, embarque,
  viagem, travel, trip, ingresso(s), confirmacao, confirmation, order
  confirmation, pedido confirmado.
- Chat shape: at least 3 lines with `HH:MM`, or a presence/typing phrase
  (`digitando`, `typing`, `visto por ultimo`, `last seen`, `gravando audio`,
  `recording audio`, `recording voice`), or `online` together with at least
  one time line.
- Categories: keep-only -> `keep_suggested`; chat-only -> `chat`; both ->
  `review`; neither -> `screenshot_other`. In the scan, `keep_suggested`,
  `review` and `screenshot_other` map to `review` (never junk), `chat` on a
  marker-based `junk-candidate` maps to `junk-candidate`/`chat`; a pixel-only
  row stays `review` even when OCR reports chat, and a useful-name hint keeps
  it `review`. A per-file OCR failure demotes a marked `junk-candidate` to
  `review` with reason `ocr_failed`. Only the category id (`ocr_<category>`)
  and numeric `text_area_ratio` are persisted; recognised text is discarded
  in memory.
- `text_area_ratio` is the union area of kept word boxes divided by the page
  area (both from the TSV), rounded to 4 decimals. Words with confidence < 30
  are ignored. Engine probe and limits are in `ocr-engines.md`.
