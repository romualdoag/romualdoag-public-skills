# media-declutter - triagem de conteúdo de baixo valor

Skill portável (Agent Skills / `SKILL.md`) que lista candidatos a conteúdo de
baixo valor numa biblioteca de fotos/vídeos - capturas de tela, gravações de
tela e, em camadas futuras, conversas, cards/memes, anúncios e vídeos
encaminhados - com scan **somente leitura**, revisão agrupada, quarentena em
`_declutter/` com undo e delete explícito só com token (nunca pré-selecionado).

**Estado (2.0.16):** varredura por metadados (scan core) com passes opt-in
locais: OCR (`--ocr`, Tesseract; só ids de categoria e razão numérica), sonda
de píxels (`--pixels`, ffmpeg; linhas `review` para prints sem marcador),
vídeos (`--video`, ffmpeg local por vídeo candidato + OCR local opcional só em
clipes não resolvidos; linhas só `review`/`forwarded video`, nunca
`junk-candidate`) e aprendizado local (`declutter_learn.py`/`--learn-model`:
re-rank a partir de labels keep/junk, só ordenação) + revisão agrupada
(classe, origem e burst mês/dia) + `apply.py`/`undo.py` (quarentena padrão em
`_declutter/`, journal SHA-256, unidade inteira, stale recusada) + delete
explícito opcional + avaliação local opcional (`declutter_eval.py`, labels do
dono, intervalos de Wilson, split por near-duplicate) e bakeoff opt-in de
embeddings/texto (`declutter_bakeoff.py`, sem pesos no repo, sem download
automático; no-go para integrar ao scan).

> English: read-only scan that lists low-value photo/video candidates from
> metadata, with optional opt-in local OCR (category ids only, no text
> stored), opt-in pixel screenshot probe adding review-only rows, opt-in local
> video structure/OCR signals (review rows only, two independent families) and
> opt-in local keep/junk re-ranking (ordering only), plus grouped review,
> owner-reviewed quarantine to _declutter/ with undo and explicit token-gated
> delete (never preselected). Live Photos are never analysed or listed
> (fail-closed); HEIC not part of a Live Photo gets metadata only;
> media-sensitive units are excluded; reports carry counts only.

## Por que existe

A biblioteca acumula capturas de conversa, prints sem sentido, cards/memes,
anúncios e vídeos encaminhados que não têm valor pessoal. Nenhuma skill
`media-*` detectava isso. O scan padrão usa apenas metadados (sem pixels, sem
rede, sem ffmpeg decodificando) e produz uma lista de revisão conservadora.
O OCR e a análise de píxels são opcionais, locais e desligados por padrão.

## Como funciona

```bash
cd plugins/media-declutter/skills/media-declutter
bash scripts/check_prereqs.sh --json
python3 -I scripts/declutter_scan.py CAMINHO --out PLANO --min-age 10 --cache ""
# opcionais, somente com consentimento e ferramentas locais já instaladas:
python3 -I scripts/declutter_scan.py CAMINHO --out PLANO --ocr --pixels --video [--learn-model MODELO.json]
```

Saídas em `PLANO/` (fora de toda raiz varrida):
- `plan.json` - candidatos por unidade de captura, contagens e opções;
- `review.csv` - `path,class,subclass,reasons,origin,capture_date,size_bytes`,
  sem coluna `label` (nada pré-selecionado);
- `report.html` e `summary.txt` - **somente contagens**, sem caminhos ou nomes.

Classes: `keep` (não listado), `review` e `junk-candidate` (revisão do dono).
Subclasses: `chat`, `screenshot`, `card/meme`, `ad`, `forwarded video`,
`screen recording`.

## Segurança e limites

- **Somente leitura**: o scan só escreve na pasta do plano, que precisa ficar
  fora de todas as raízes.
- **Live Photos nunca são analisadas nem listadas** (nem a foto, nem o vídeo
  pareado); na dúvida, pula a unidade inteira (fail-closed).
- **HEIC/HEIF fora de Live Photo**: só metadados, sem pixels, sem OCR e sem
  sonda de píxels.
- **Vetos de keep**: make/model da câmera ou dados de exposição, GPS,
  favoritos; tag de pessoas **não** é veto limpo.
- **Sinais proibidos sozinhos**: EXIF ausente, make ausente, data ausente,
  origem WhatsApp, duração curta e baixa resolução nunca classificam sozinhos.
- **Prints úteis** (reservas, recibos, extratos, print de foto antiga, chamada
  de vídeo) caem em `review`/`keep`; OCR `keep_suggested`, `review` e
  `screenshot_other` viram `review`, nunca lixo.
- **OCR local opt-in**: só ids de categoria (`ocr_*`) e a razão numérica de
  área de texto são persistidos; nenhum texto reconhecido é gravado, cacheado
  ou enviado. Motor ausente gera um aviso, sai 0 e mantém a saída idêntica à
  do scan sem `--ocr`. Instalar Tesseract ou baixar `tessdata_fast` exige
  consentimento do dono; o scan não instala nem baixa nada.
- **Píxels opt-in**: a sonda `--pixels` só adiciona linhas `review` com motivo
  (`pixel_screenshot*`), nunca sobe para lixo sozinha; usa ffmpeg local para
  um quadro 160x320 e recursos em Python puro, sem cache; tamanhos de tela são
  aprendidos de arquivos confirmados por marcador, sem tabela fixa. ffmpeg
  ausente gera um aviso, sai 0 e mantém a saída idêntica à sem `--pixels`.
- **Sem rede no scan**; limites não calibrados até o cartão de avaliação
  próprio (números sintéticos em `references/thresholds.md`).
- **media-sensitive vence**: unidades em `_sensivel/` ou com marcador `.nsfw`
  nunca aparecem nas galerias.
- Placeholders de nuvem nunca são lidos; unidade inteira espera.
- **Vídeos (opt-in `--video`)**: nunca `junk-candidate`, exigem duas famílias
  independentes; texto de OCR só vira flags booleanas, sem persistir texto;
  Live/vetados/HEIC nunca são sondados; sem rede/download no scan.
- **Aprendizado local (opt-in)**: labels keep/junk locais, nunca enviados;
  cache sensível 0600 com hash+versão e `--purge-cache`; modelo e cache
  rejeitam os do media-sensitive; só ordena, nunca limpa nem copia rótulo
  para near-duplicados.

## Avaliação local e bakeoff de modelos (opcionais)

- `declutter_scan.py --eval-inventory ARQUIVO.csv` grava um inventário
  **privado** local (fora da biblioteca) com todas as unidades analisadas,
  inclusive `keep`, para amostragem de calibração; sem a flag nada muda.
- `declutter_eval.py`: amostragem com seed (uniforme OU estratos targeted,
  nunca misturados), rótulos `keep`/`junk` pelo `review_ui.py` (perfil
  `declutter`), taxa de falso positivo em keepers recebidos de mensageiro,
  depois todos os keepers, recall por subclasse de lixo, intervalos de Wilson
  e split treino/teste por grupo near-duplicate (nunca propaga rótulo).
  Resumo compartilhável só com contagens; cerca de 300 keepers rotulados
  limitam a taxa abaixo de 1% com zero falsos positivos.
- `declutter_bakeoff.py`: bakeoff opt-in de embeddings (CLIP ViT-B/32 int8,
  SigLIP2 base int8) e do detector de texto PP-OCRv5 mobile, com vetores de
  texto pré-computados (`keep/meme/card/ad/other`), teste pad-to-square e
  comparação cues / zero-shot / zero-shot+texto. `junk_score` só ordena;
  `declutter_fetch_models.py` só baixa pesos pinados por SHA-256/tamanho
  depois de consentimento; nenhum peso fica no repo/CI. Decisão atual:
  **no-go** para integrar ao scan (sem pesos baixados nem rótulos do dono).
  Detalhes em `references/eval.md` e `references/model-bakeoff.md`.

## Instalação

```
/plugin install media-declutter --marketplace romualdoag/romualdoag-public-skills
```

Ou `./install.sh --agent <cliente> --skill media-declutter` na raiz do
repositório. Requer Python 3.9+ e exiftool no PATH; ffmpeg é opcional (só para
`--pixels`/`--video`) e Tesseract é opcional (só para `--ocr`, instalado
apenas após consentimento).

## Arquivos

- `skills/media-declutter/SKILL.md` - contrato do agente;
- `skills/media-declutter/scripts/declutter_scan.py` - scan;
- `skills/media-declutter/scripts/declutter_eval.py` - avaliação local (#636);
- `skills/media-declutter/scripts/declutter_bakeoff.py` - bakeoff opt-in (#640);
- `skills/media-declutter/scripts/declutter_fetch_models.py` - download pinado com consentimento;
- `skills/media-declutter/scripts/declutter_phash.py` - hash perceptual (split/diagnóstico);
- `skills/media-declutter/scripts/textclass.py` - OCR opt-in e classes em memória;
- `skills/media-declutter/scripts/pixels.py` - sonda de píxels opt-in;
- `skills/media-declutter/scripts/apply.py` - quarentena/delete aprovados;
- `skills/media-declutter/scripts/undo.py` - restauração byte-idêntica;
- `skills/media-declutter/scripts/clip_origin.py` - decisão pura de vídeo;
- `skills/media-declutter/scripts/clip_scan.py` - features de vídeo/OCR local;
- `skills/media-declutter/scripts/declutter_learn.py` - re-rank local opt-in;
- `skills/media-declutter/scripts/learn_core.py` - cópia sincronizada de shared/learn_core.py;
- `skills/media-declutter/references/taxonomy.md` - resumo de taxonomia;
- `skills/media-declutter/references/eval.md` - guia da avaliação local;
- `skills/media-declutter/references/model-bakeoff.md` - nota de pesquisa do bakeoff;
- `skills/media-declutter/references/thresholds.md` - limiares e calibração sintética;
- `skills/media-declutter/references/ocr-engines.md` - decisão do motor de OCR;
- `skills/media-declutter/references/video.md` - sinais de vídeo;
- `skills/media-declutter/references/learn.md` - aprendizado/re-rank local;
- `SPEC.md` - especificação completa (taxonomia, vetos, contrato de segurança);
- `tests/run_tests.py` - testes sintéticos;
- `DEVLOG.md` - ciclos de melhoria.
