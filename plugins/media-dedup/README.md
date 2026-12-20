# media-dedup - achar e separar fotos/vídeos duplicados por conteúdo

Skill portável (Agent Skills / `SKILL.md`) que encontra o **mesmo conteúdo** em arquivos
diferentes (bytes idênticos, ou a mesma foto/vídeo reencodada, redimensionada, HEIC vs JPEG,
recomprimida pelo WhatsApp/Google, girada pelo EXIF), escolhe **uma cópia a manter** por
regra explícita e move as demais para `_duplicados/`. A quarentena é reversível (`undo`); o
`apply.py` nunca apaga. Liberar espaço definitivamente é um passo separado e explícito
(`apply.py --release-quarantine --journal ...`, dry-run + token, padrão só `exact`). Nunca
mexe em pastas de referência.

> English: finds duplicate photos/videos by content, keeps one explained keeper per group,
> quarantines the rest in `_duplicados/`. Plan -> review -> apply -> undo; apply never deletes.
> Freeing the space for good is a separate explicit `--release-quarantine` step (dry run + token).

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
  outros números, vídeo cortado) - só listado, **nunca movido**. Quando duas classes exatas
  (cópias idênticas) são related, um único registro de par de classes traz os membros dos
  dois lados e a contagem de pares, sem expandir o produto cartesiano.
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
  diário (`journal.jsonl`, `mapping.csv`); recusa `*.photoslibrary`; pula arquivos alterados
  nos últimos 10 min e placeholders de nuvem.
- Metadados (data/GPS que só a cópia descartada tem) por padrão **não** são mesclados:
  aparecem como dica no resumo; opt-in `--merge-metadata` copia data/GPS para `<keeper>.xmp`
  (o arquivo de mídia nunca é modificado).

Ordem recomendada do pipeline: **dedup -> organize** (depois sensitive/convert).

## Pré-requisitos

`bash skills/media-dedup/scripts/check_prereqs.sh` - python3 3.9+, ffmpeg/ffprobe e exiftool
(obrigatórios); ffmpeg lendo HEIC (recomendado, fotos de iPhone). Nunca instala nada sozinho.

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
python3 -I skills/media-dedup/scripts/apply.py ~/plano/plan.json --reference ~/Fotos --apply --merge-metadata
python3 -I skills/media-dedup/scripts/undo.py  ~/plano/journal.jsonl
# Re-downloads com selo de rede social (TikTok/Kwai/Reels): detecta, classifica e quarentena
python3 -I skills/media-dedup/scripts/social_scan.py ~/Importadas --out ~/plano-social
python3 -I skills/media-dedup/scripts/review_ui.py ~/plano-social/social_review.csv --out labels.csv  # aprovar/rejeitar
python3 -I skills/media-dedup/scripts/social_apply.py ~/plano-social/social_plan.json --only labels.csv  # simulação
python3 -I skills/media-dedup/scripts/social_apply.py ~/plano-social/social_plan.json --only labels.csv --apply
python3 -I skills/media-dedup/scripts/social_undo.py  ~/plano-social/journal.jsonl
```

## Testes

```bash
python3 -I plugins/media-dedup/tests/run_tests.py
```
Biblioteca sintética (ffmpeg + exiftool) com casos exact/same/related/different, escolha do
keeper e ciclo apply/undo, mais os fixtures do social-stamp (selo fixo, selo que muda de
canto, cartão final, vídeo limpo, marca de editor, original de câmera) com ciclo
scan -> review -> apply -> undo; melhorias registradas em [DEVLOG.md](DEVLOG.md). Nenhuma mídia
pessoal é usada ou versionada.

Duração esperada: a suite completa (`run_tests.py`, end-to-end com biblioteca sintética)
leva ~20-30 min (447 checks; a última medição do gate R01 foi 443 checks em 1255 s em
a98e678, mais 4 módulos adicionados desde então em #424/#489). Para retorno rápido, rode as
fatias unitárias (segundos cada, sem fixtures pesadas):
```bash
python3 -I plugins/media-dedup/tests/test_d06_loops.py      # argv/walk/undo/plano (~3 s)
python3 -I plugins/media-dedup/tests/test_parallel.py ReviewUnits
python3 -I plugins/media-dedup/tests/test_win_native.py
python3 -I plugins/media-dedup/tests/test_cross_root.py     # relatório cross-root (rápido, inclui 1 scan e2e)
```
