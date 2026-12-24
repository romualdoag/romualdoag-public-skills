# media-sensitive

Varredura **local e somente-leitura** que sinaliza fotos e vídeos com possível conteúdo sexual
adulto, para você revisar antes de compartilhar, exportar ou reimportar uma biblioteca.

**Estado (2.0.11 + S-TIE2 #177):** scan (S02) + aplicar/desfazer (S03) + tie-break
opt-in (S06) + `review_app` local (S-LABEL #143; `labels.csv` vale no apply desde
S-LABEL2 #178) + `--dense` (S07) + `--jobs` (S-PAR #140) + resume por `units.jsonl`
(S-RESUME #146). Regra atual: `sensivel` só com os dois modelos de acordo; `revisar`
exige segunda opinião >= 0.30, com ou sem detector sugestivo (um second alto sozinho é `review`
e pode discordar); segunda ausente/baixa (< 0.30) = seguro. A fila do tie-break pode ter
unidades `review` divergentes. Depois de revisar o relatório, a skill
sempre pergunta o que fazer (renomear com `.nsfw` = sugestão pré-selecionada, mover para
`_sensivel/`, ou quarentena).

## O que faz
- Detector de nudez (NudeNet 320n, ONNX) + segunda opinião (ViT int8 no CPU; fp32 nos backends
  GPU, porque o grafo int8 tem `DynamicQuantizeLinear` sem kernel CUDA; baixe com
  `fetch_models.py --only adamcodd-vit-fp32`). `sensivel` só quando
  os dois concordam; `revisar` exige segunda opinião >= 0.30, com ou sem detector sugestivo;
  sem segunda opinião (ou abaixo de 0.30) é seguro (S-TIE2 #177 / S04 #46).
- Vídeos: quadros em mudanças de cena + 20 pontos igualmente espaçados; `sensivel` exige >= 2
  quadros (>= 1 s de distância) ou um quadro muito forte. A amostragem para cedo assim que a
  unidade já é `sensitive` (mesmos tiers; contagens de hits/miniaturas podem diferir) e o
  detector é pulado quando a segunda opinião fica abaixo de 0.30 (`frame_tier` já é `safe`).
- **Regra do usuário: Live Photos e arquivos HEIC/HEIF nunca são analisados.** O scan os exclui antes
  de qualquer decodificação, miniatura ou modelo: HEIC por extensão, cabeçalho e tipo de conteúdo
  (um HEIC renomeado para `.jpg` também é pego) e Live Photos (foto + vídeo, inclusive JPG+MOV) por
  ContentIdentifier/par de nome. Aparecem em `plan.json` (`excluded`, motivo
  `user rule: Live Photo/HEIC`) e na contagem do `summary.txt`, sem miniatura no relatório, e
  `apply.py`/`undo.py` recusam esses arquivos mesmo que o `review.csv` seja editado.
- Sidecars tratados junto da unidade; ignora placeholders de nuvem, arquivos
  recentes (< 10 min) e `*.photoslibrary`. Com `--exclude-list ARQUIVO` (um caminho
  por linha) o scan pula esses arquivos - por exemplo, os que o media-repair marcou
  como `repair-first` (aparecem em `skipped` com o motivo).
- Saídas em pasta separada: `plan.json`, `report.csv`, `report.html` (miniaturas **borradas**),
  `summary.txt`, `review.csv`, `units.jsonl` (diário de checkpoint: repetir o scan retoma
  de onde parou; `--no-resume` força tudo de novo; `--incremental` só processa o
  novo/modificado com saídas completas e apontador `scan-state.json`; `--since
  7d|...` reprocessa o que mudou depois do corte; `--jobs N` paraleliza por unidade).
- Nenhuma rede durante o scan; pesos baixados uma vez, com SHA-256 fixado, no cache do usuário.
  O scan usa o venv da skill ou o interpretador de `MEDIA_SENSITIVE_PYTHON`; valor inválido
  aborta com erro curto (saída 3), sem traceback. `--mock` ignora a troca (testes não precisam de venv).
- GPU opt-in (S-GPU #182, CPU padrão): `scan.py --gpu-provider cpu|auto|cuda|dml|coreml`
  (CUDA = NVIDIA, DirectML = Windows, CoreML = macOS; `auto` tenta GPU e cai para CPU).
  Backend ausente avisa e usa CPU; no GPU a segunda opinião usa o ViT fp32 pinado
  (`--only adamcodd-vit-fp32`), registrado no header de retomada (journal CPU int8 continua
  retomando; journal GPU antigo com int8 reprocessa). Instalar o extra exige consentimento: Linux+NVIDIA =
  `pip install onnxruntime-gpu==PIN` no venv da skill (mesmo PIN do onnxruntime + driver NVIDIA);
  Windows = `win-setup.ps1 -Gpu DirectML|CUDA` (`-Gpu` É o consentimento; para CUDA o
  setup provisiona o runtime sozinho, nesta ordem — S-GPU #200: pip `nvidia-cublas` +
  `nvidia-cudnn-cu13` com as DLLs no PATH do usuário, sem login/admin; depois `winget
  install -e --id Nvidia.CUDA`; depois os links manuais CUDA 13 + cuDNN 9 + MSVC;
  `-VerifyOnly` só reporta); macOS = sem pacote extra (CoreML já vem no
  onnxruntime). `check_prereqs.sh --json` mostra as linhas `gpu-*`; CI roda só CPU + `--mock`.
  No Windows o scan pré-carrega as DLLs dos wheels pip `nvidia-*`
  (`site-packages/nvidia/**`) antes das sessões ORT (sem ajuste manual de PATH) e o
  doctor roda uma inferência mínima (reporta DLL/erro + correção quando não roda).
- Decode/batching: uma chamada ffmpeg por vídeo extrai os tensores crus dos dois
  modelos de todos os frames (antes: um spawn por frame por modelo); `--hwaccel`
  fica só em `plan.json` (trocar não descarta o diário de retomada).
- Revisão em escala: `scripts/review_app.py` serve o `review.csv` no navegador local
  (só 127.0.0.1) para rotular Sensível/Não sensível em lote. No Windows nativo
  (sem Git Bash/WSL), siga o `QUICKSTART-WINDOWS.md`: rode `win-setup.ps1 -VerifyOnly`
  primeiro e só rode a forma provisionadora (sem `-VerifyOnly`) após pergunta explícita
  e sim do usuário (baixa ferramentas portáteis e instala os pacotes Python com pin).
- **Avaliação local e calibração (#611):** `scripts/eval_review.py` reproduz os scores
  armazenados do `plan.json` contra os rótulos locais do dono (amostra de `review` +
  amostra aleatória de `safe`, gerada com `--sample-safe N --sample-out labels-safe.csv`)
  e informa em um comando recall, miss rate, review rate e review rate a um piso de
  recall fixo (varredura do corte unificado de 0.30). O framework `scripts/calibration.py`
  suporta thresholds por classe do detector (classes fracas `body`/`covered` nunca
  disparam sozinhas), temperature scaling do segundo score e re-tuning do corte de
  corroboração; `--emit-config` grava um candidato sem alterar os padrões atuais.
  Rótulos ficam locais (CSV local, sem upload; a saída traz só contagens agregadas);
  coletar rótulos e recalibrar é passo do dono. Detalhes: `references/calibration.md`.
- **Bakeoff experimental de segunda opinião (#612):** `scripts/bakeoff.py` +
  `scripts/bakeoff_models.json` medem tamanho, SHA-256 fixado, licença e latência
  CPU (e GPU via `--provider` quando disponível) de modelos ONNX candidatos (Marqo, OwenElliott, Falconsai;
  Freepik e LukeJacob2023 exportados localmente de safetensors pinados via `export_graded_models.py`;
  NudeNet 640m AGPL-3.0 só borderline; VLM local opcional só re-rank de `review`, nunca
  auto-clear) em fixtures sintéticas; `--score-paths`/`--scores-out` alimentam o
  `eval_review.py --second-scores` quando houver rótulos. Nenhum candidato muda o
  default (AdamCodd int8); métricas dependentes de rótulos estão pendentes. Detalhes:
  `references/model-bakeoff.md`.
- **Re-rank aprendido e quase-duplicados (#613, opt-in):** `scripts/learn_review.py`
  guarda scores/embeddings num cache local sensível (hash de conteúdo + versão,
  0600 onde suportado; sem caminhos/rótulos; `--purge-cache`/`--delete-embeddings`
  apaga; sem rede), treina uma regressão logística pequena (stdlib, L2 + pesos
  balanceados) sobre `labels.csv` e permite `--learn-model`/`--learn-near-dup` no
  `review_app.py`/`review_ui.py` (fila só reordenada; nunca auto-clear nem copiar
  veredicto safe para quase-duplicado) e no `eval_review.py --learn-model`
  (redução da fila a igual recall). Grupos de quase-duplicados usam pHash/dHash
  stdlib e são só agrupamento/ordenação com voto explícito do dono. Detalhes:
  `references/learn-review.md`.
- **Passes extras locais no `review` (#621/#623/#624/#625, opt-in):** `scripts/tiebreak.py --out RELATORIO --tiebreak-model NAME`
  roda **um** modelo ONNX extra por invocação só nas unidades `review` do `plan.json`
  (nunca `sensitive`/`safe`), reusa tempos/scores armazenados, extrai todos os frames
  escolhidos de um vídeo em uma chamada ffmpeg (#601) e mantém journal próprio
  retomável (`tiebreak-<modelo>.jsonl`). `marqo-nsfw-384-onnx` (Apache-2.0, 22.5 MB,
  hash fixado em `bakeoff_models.json`) é o primeiro passe extra, com resize
  Catmull-Rom exato para o manifest da conversão (paridade com o PyTorch upstream
  não validada; ver referência). Também selecionáveis por nome: `owenelliott-safety-s-onnx`,
  `owenelliott-safety-xs-onnx`, `owenelliott-safety-m-onnx` (MIT; ONNX com
  normalização/softmax embutidos, entrada RGB 0-255; NSFL+NSFW contam como
  sensitive e SFW como safe; `xs` mantido após critério/medição em fixtures) e
  `falconsai-nsfw-int8-onnx`/`falconsai-nsfw-fp32-onnx` (base Apache-2.0,
  conversão com licença não confirmada, experimental; int8 só em CPU, GPU exige
  fp32 ou recusa com aviso), e os classificadores graduados `freepik-nsfw-detector`
  (MIT, 4 níveis; score = P(medium)+P(high)) e `lukejacob-nsfw-detector`
  (Apache-2.0, 5 classes; score = P(hentai)+P(porn)), sem ONNX publicado:
  `scripts/export_graded_models.py` baixa o safetensors pinado após consentimento,
  exporta ONNX no ambiente fixado e confere os hashes (pesos ficam no cache local,
  nunca no repo; #626). `tiebreak.json`, `summary.txt` e `report.html`
  trazem concordância cross-tab entre passes; `--labels` reporta precision/miss
  rate por bucket e por passe. Grava score e bucket advisory
  (`likely_safe`/`unsure`/`likely_sensitive`) em `report.csv`/`report.html`/`review.csv`;
  com N modelos, o bucket só fecha com quórum `ceil(0.75*N)` (`--tiebreak-quorum`),
  1 modelo não finge quórum, `--only-unsure` funila os incertos e `--labels` reporta
  precision/miss rate por bucket. Buckets nunca mudam tier nem auto-limpam; mover
  para `sensitive` continua decisão explícita do dono. As UIs de revisão ordenam e
  fazem voto em lote por bucket (explícito, sem propagação). Detalhes e limites:
  `references/tiebreak-models.md`.

## Uso
```bash
bash plugins/media-sensitive/skills/media-sensitive/scripts/check_prereqs.sh
python3 -I plugins/media-sensitive/skills/media-sensitive/scripts/fetch_models.py  # pergunta antes
python3 -I plugins/media-sensitive/skills/media-sensitive/scripts/scan.py FOTOS --out ~/relatorio
python3 -I plugins/media-sensitive/skills/media-sensitive/scripts/tiebreak.py --out ~/relatorio --tiebreak-model marqo-nsfw-384-onnx
python3 -I plugins/media-sensitive/skills/media-sensitive/scripts/tiebreak.py --out ~/relatorio --tiebreak-model owenelliott-safety-s-onnx --only-unsure
python3 -I plugins/media-sensitive/skills/media-sensitive/scripts/eval_review.py --plan ~/relatorio/plan.json --labels labels.csv
python3 -I plugins/media-sensitive/skills/media-sensitive/scripts/bakeoff.py --list
python3 -I plugins/media-sensitive/skills/media-sensitive/scripts/export_graded_models.py --list
python3 -I plugins/media-sensitive/skills/media-sensitive/scripts/learn_review.py --plan ~/relatorio/plan.json --labels labels.csv --train --model-out learn-model.json
python3 -I plugins/media-sensitive/tests/run_tests.py
```

## Aplicar e desfazer
```bash
S=plugins/media-sensitive/skills/media-sensitive/scripts
python3 -I $S/apply.py RELATORIO/plan.json --disposition rename            # simulação (padrão)
python3 -I $S/apply.py RELATORIO/plan.json --disposition rename --apply
python3 -I $S/apply.py RELATORIO/plan.json --disposition move --dest DESTINO --tiers sensitive,review --apply
python3 -I $S/apply.py RELATORIO/plan.json --disposition quarantine --dest DESTINO --only review.csv --apply
python3 -I $S/undo.py RELATORIO/journal.jsonl
python3 -I $S/apply.py --purge-quarantine --journal RELATORIO/journal.jsonl   # lista + token; apagar: --yes --confirm TOKEN
```
- `rename`: `foto.nsfw.jpg`; sidecars e par de Live Photo recebem o mesmo marcador; idempotente.
- `move`: `DESTINO/_sensivel/AAAA/` (ou `sem-data/`), unidade junta, permissões herdadas.
- `quarantine`: `DESTINO/_sensivel/_quarentena/<caminho relativo>`; exclusão definitiva só com
  `--purge-quarantine` + `--yes` + token impresso pela ferramenta; nunca é o padrão.
- Recusa plano desatualizado (tamanho, data ou SHA-256), `*.photoslibrary`, pastas de referência
  (`--reference`) e colisões de nome; nunca sobrescreve; verifica SHA-256 após cada operação;
  grava `journal.jsonl` e `mapping.csv`. `undo.py` recusa a unidade cujo arquivo mudou depois.

## Limites
Ferramenta de triagem, não veredito: falsos positivos (praia, bebês, arte, médico) e falsos
negativos (desenhos, vídeos longos). Limiares calibrados (S04; ver
`skills/media-sensitive/references/thresholds.md`). Leia
`skills/media-sensitive/references/ethics-limits.md` (inclui o que fazer se suspeitar de conteúdo
sexual envolvendo criança: parar e denunciar às autoridades) e `privacy.md` (licença AGPL-3.0 do NudeNet).

## Instalação

Pelo instalador do repositório: `./install.sh --agent all --skill media-sensitive`
ou, no Claude Code:
```
/plugin marketplace add romualdoag/romualdoag-public-skills
/plugin install media-sensitive --marketplace romualdoag/romualdoag-public-skills
```
Detalhes por cliente: [README principal](../../README.md#instalação).
