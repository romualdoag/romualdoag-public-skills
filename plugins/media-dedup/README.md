# media-dedup - achar e separar fotos/vídeos duplicados por conteúdo

Skill portável (Agent Skills / `SKILL.md`) que encontra o **mesmo conteúdo** em arquivos
diferentes (bytes idênticos, ou a mesma foto/vídeo reencodada, redimensionada, HEIC vs JPEG,
recomprimida pelo WhatsApp/Google, girada pelo EXIF), escolhe **uma cópia a manter** por
regra explícita e remove as demais. Por padrão, duplicados **exact** (bytes idênticos) e
vídeos `confirmed` de TikTok/Kwai são **apagados definitivamente** — mas só depois de mostrar
a lista completa, com resposta explícita do usuário e token do dry-run (`--exact-action
delete` / `--action delete`); sem resposta explícita, exact vai para `_duplicados/` e selos
são ignorados (`skip`). A quarentena em `_duplicados/` ou `_social_stamp/` continua sendo a
opção reversível (`undo`); `same` sempre quarentena e só é liberado no passo separado
`apply.py --release-quarantine --journal ...` (dry-run + token, `exact` por padrão). Nunca
mexe em pastas de referência, aliases/hard links ou `*.photoslibrary`.

> English: finds duplicate photos/videos by content, keeps one explained keeper per group,
> and deletes exact byte-identical copies / confirmed TikTok-Kwai stamps by default only
> after an explicit user answer plus dry-run token; quarantine and undo remain the reversible
> option (same is never deleted; `--release-quarantine` releases quarantined files).

## Como funciona

```
scan.py (só leitura) -> report.html / report.csv / summary.txt -> você revisa
        -> apply.py (simulação; --apply move para _duplicados/) -> undo.py
```

- **exact:** bytes idênticos. **same:** mesma imagem/vídeo em outro arquivo (mesma proporção,
  pHash próximo, *todos* os blocos da imagem iguais em cor e nenhum detalhe diferente na
  resolução original - dois comprovantes do mesmo modelo com valores diferentes não são
  "same"; vídeo: todos os pontos de 10 a 90 % no mesmo deslocamento de tempo, e o áudio
  decodificado confere). Cada arquivo de um grupo foi comparado diretamente com o que fica e
  com todos os outros membros: grupos nunca se encadeiam. **related:** parecido, mas **não**
  igual (rajada, recorte, filtro, P&B, brilho, edição local, documento do mesmo modelo com
  outros números, vídeo cortado) - só listado, **nunca movido**. No `report.csv` cada linha
  related traz `category` (código estável: `chained_same`, `edited_or_reencoded`,
  `similar_picture`, `different_framing`, `same_scenes_diff_length`, `video_looks_alike`,
  `other`, `separate_shot_burst`), `partner_path` e mantém `evidence` como evidência; a
  ordem é por acionabilidade (chained "looks the same" primeiro, rajadas/retakes por
  último). `summary.txt` e o dry-run do apply contam por categoria, séries, total e
  acionável (sem bursts/retakes). `--related-detail full|series` (padrão `full`) colapsa
  cada série em uma linha representante no CSV mantendo o `plan.json` completo. Quando duas
  classes exatas (cópias idênticas) são related, um único registro de par de classes traz
  os membros dos dois lados e a contagem de pares, sem expandir o produto cartesiano.
- **same capture (#675):** duas fotos com o mesmo `ContentIdentifier` da Apple
  (MakerNotes/Keys), mesmo `DateTimeOriginal`(+offset) e mesmo modelo de câmera são
  candidatas; só viram grupo `same` depois que o check perceptual existente confirma a
  mesma imagem (resize/rotação/formato permitidos, inclusive rotação de 90/180/270° quando
  uma cópia perdeu a orientação). Par same-ID visualmente diferente (edição/recorte/rajada)
  fica `related`, nunca movido; JPEG-em-`.heic` órfão sem parceiro same-ID nunca é
  sinalizado. Grupos same-capture levam `same_capture: true`, o keeper prefere maior
  resolução/formato original (HEIC real sobre JPEG-em-`.heic`), a unidade Live do perdedor
  leva seu vídeo de movimento, e findings no perdedor mostram a extensão trocada (bytes
  JPEG em `.heic`, com `googlePhotosOrigin` do JSON do Takeout) e quando o motion vídeo é
  byte-idêntico ao do keeper. `summary.txt` ganha
  `same-capture low-res copies: N groups (M files, X GB)`; hints/report sempre, merge
  opt-in `--merge-metadata` como no #590. O decode HEIF lê o item primário/Tile Grid
  (HEIC multi-grupo iPhone 17) e aplica `irot`/orientação Exif antes de comparar, gerar
  hash ou miniatura; bibliotecas sem colisão de CID mantêm o plano/relatório byte-idênticos.
- **Qual cópia fica:** pasta de referência > mais pixels > profundidade de bits > original da
  câmera (não reencodado) > cópia datada (data de captura presente) > codec (tipo real do
  arquivo) > bitrate/tamanho (mesmo codec) > Live Photo > mais metadados (conteúdo de sidecars
  conta) > data de captura mais antiga > nome limpo (sem contador `(N)` de Takeout/Drive) >
  caminho. Cada perdedor mostra o motivo. Detalhes:
  [keeper.md](skills/media-dedup/references/keeper.md).
- **Limiares** medidos em amostras sintéticas e reais; na dúvida vira "related":
  [thresholds.md](skills/media-dedup/references/thresholds.md).
- **Junto com o arquivo:** sidecars (`.xmp`, `.aae`, `.json` do Takeout) e parceiro Live Photo.
- **Segurança:** simulação por padrão; plano desatualizado (tamanho, mtime, SHA-256) recusa o
  grupo inteiro; nunca sobrescreve; cada movimento é verificado por SHA-256 e registrado em
  diário (`journal.jsonl`, `mapping.csv`); exclusão permanente de exact/selo social só com
  lista completa, resposta explícita e token próprio do dry-run, conferindo SHA-256 e bytes
  de perdedor e keeper antes de cada unlink (arquivo alterado recusa o lote inteiro; aliases,
  sidecar com metadado extra e Live Photo não exato viram quarentena ou recusa; `--yes`
  sozinho não apaga); recusa `*.photoslibrary`; pula arquivos alterados nos últimos 10 min e
  placeholders de nuvem. `undo` reporta arquivos apagados como "deleted at the user's request,
  cannot be restored" e continua o resto.
- Metadados (data/GPS que só a cópia descartada tem) por padrão **não** são mesclados:
  aparecem como dica no resumo; opt-in `--merge-metadata` copia data/GPS para `<keeper>.xmp`
  (o arquivo de mídia nunca é modificado).

Ordem recomendada do pipeline: **dedup -> organize** (depois sensitive/convert).

## Pré-requisitos

`bash skills/media-dedup/scripts/check_prereqs.sh` - python3 3.9+, ffmpeg/ffprobe e exiftool
(obrigatórios); ffmpeg lendo HEIC e o filtro `find_rect` do ffmpeg (build GPL; recomendado -
o doctor reporta `ffmpeg-find_rect`; sem ele o selo de rede cai para `likely` no máximo e o
resumo avisa). Nunca instala nada sozinho.

## Instalação

Pelo instalador do repositório: `./install.sh --agent all --skill media-dedup`
ou, no Claude Code, `/plugin marketplace add romualdoag/romualdoag-public-skills`
e `/plugin install media-dedup --marketplace romualdoag/romualdoag-public-skills`.

## Uso

```bash
python3 -I skills/media-dedup/scripts/scan.py ~/Importadas --out ~/plano --reference ~/Fotos
python3 -I skills/media-dedup/scripts/cross_root_report.py ~/plano/plan.json  # qual fonte vence, por quê (só leitura)
python3 -I skills/media-dedup/scripts/apply.py ~/plano/plan.json --reference ~/Fotos            # simulação
python3 -I skills/media-dedup/scripts/apply.py ~/plano/plan.json --reference ~/Fotos --apply
python3 -I skills/media-dedup/scripts/apply.py ~/plano/plan.json --reference ~/Fotos --exact-action delete  # simulação + token
python3 -I skills/media-dedup/scripts/apply.py ~/plano/plan.json --reference ~/Fotos --exact-action delete --apply --confirm TOKEN
python3 -I skills/media-dedup/scripts/apply.py ~/plano/plan.json --reference ~/Fotos --apply --merge-metadata
python3 -I skills/media-dedup/scripts/undo.py  ~/plano/journal.jsonl
# Re-downloads com selo de rede social (TikTok/Kwai): detecta, classifica e quarentena ou apaga
# modelos PGM de palavra-chave (Liberation Sans Bold p/ TikTok 28-86 px, Noto Sans Bold
# p/ Kwai 32-88 px; sem imagem de logo; render 150 px + margem 8 px, area-average), busca
# por ffmpeg find_rect a 360 px em 5 quadros nos cantos do catálogo, convertendo para
# min(R,G,B) (texto branco aparece em fundo amarelo). TikTok (cut 0.46 / likely 0.50)
# e Kwai (cut 0.38 / likely 0.43, bottom-right e moves) são "supported" após a
# revalidação do dono em 559 + 1000 vídeos; Likee ficou "name-only" (4 likely, 0 reais);
# Instagram/Reels/Shorts e outros são "name-only";
# marcas de editor (CapCut/KineMaster/PowerDirector) e gravações de tela têm rótulo
# separado e nunca são confirmed. --jobs N dá saída idêntica; --cache reusa
# metadados/probe do dedup; no-camera-tags sozinho nunca lista (exige segundo sinal
# independente) e o resumo mostra quantas linhas ficaram de fora e a contagem por rede.
# --action delete|quarantine|skip: confirmed TikTok/Kwai podem ser apagados (padrão da
# pergunta, token do dry-run) ou ir para quarentena; sem resposta explícita = skip.
python3 -I skills/media-dedup/scripts/social_scan.py ~/Importadas --out ~/plano-social --jobs 4
python3 -I skills/media-dedup/scripts/review_ui.py ~/plano-social/social_review.csv --out labels.csv  # aprovar/rejeitar
python3 -I skills/media-dedup/scripts/social_apply.py ~/plano-social/social_plan.json --action delete  # simulação + token
python3 -I skills/media-dedup/scripts/social_apply.py ~/plano-social/social_plan.json --action delete --apply --confirm TOKEN
python3 -I skills/media-dedup/scripts/social_apply.py ~/plano-social/social_plan.json --action quarantine --only labels.csv --apply
python3 -I skills/media-dedup/scripts/social_undo.py  ~/plano-social/journal.jsonl
```

**Bakeoff de modelos (#630, opt-in e somente leitura):**
`python3 -I skills/media-dedup/scripts/social_bakeoff.py --list` e
`--plan ~/plano-social --models tesseract-local-ocr --out ~/fora/bakeoff` rodam
opiniões extras só nas linhas `likely`/experimental/name-only (nunca
`confirmed`), com journal retomável por modelo e buckets advisory com quórum
`ceil(0.75*N)` (um modelo só não finge quórum); não mudam tier, não movem
arquivo e não escrevem no acervo. `social_bakeoff_models.json` guarda licence,
URL com commit + SHA-256 + tamanho e preprocess dos candidatos; pesos nunca
entram no repo/CI e não há download sem consentimento. Nenhum candidato foi
integrado ao `social_scan.py` (o padrão de templates validado continua); a
medição em fixtures sintéticas, os limites e a decisão estão em
[references/social-bakeoff.md](skills/media-dedup/references/social-bakeoff.md).

## Testes

```bash
python3 -I plugins/media-dedup/tests/run_tests.py
```
Biblioteca sintética (ffmpeg + exiftool) com casos exact/same/related/different, escolha do
keeper e ciclo apply/undo, mais os fixtures do social-stamp (selos TikTok/Kwai com wordmark
renderizado nos dois cantos, móvel, em fundo claro/escuro/ocupado, semitransparente, pequeno e
grande; Kwai branco em amarelo no bottom-right e TikTok pequeno (~32 px a 360) em quadro quase
quadrado; cartão final, vídeo limpo, marca de editor, gravação de tela, original de câmera e
negativos: legenda, placa, outra palavra na mesma fonte, só @handle e vídeo sem tags; --jobs 1
vs 4 byte-idênticos; find_rect ausente e tesseract ausente) com ciclo scan -> review -> apply ->
undo; melhorias registradas em [DEVLOG.md](DEVLOG.md). Nenhuma mídia pessoal é usada ou versionada.

Duração esperada: a suite completa (`run_tests.py`, end-to-end com biblioteca sintética)
leva ~20-30 min (450 checks; última medição local: 450 checks em 1719 s com carga concorrente;
inclui `test_delete_defaults.py` para os defaults de exclusão #555/#558). Para retorno rápido, rode as
fatias unitárias (segundos cada, sem fixtures pesadas):
```bash
python3 -I plugins/media-dedup/tests/test_d06_loops.py      # argv/walk/undo/plano (~3 s)
python3 -I plugins/media-dedup/tests/test_parallel.py ReviewUnits
python3 -I plugins/media-dedup/tests/test_win_native.py
python3 -I plugins/media-dedup/tests/test_cross_root.py     # relatório cross-root (rápido, inclui 1 scan e2e)
```
