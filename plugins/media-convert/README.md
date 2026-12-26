# media-convert - padronizar vídeos sem perder qualidade nem metadados

Skill portável (Agent Skills / `SKILL.md`) que leva uma biblioteca de vídeos a um padrão tocável em
qualquer lugar (H.264 + AAC em MP4; HEVC Main 10 para HDR/10 bits), **sem perda visível** e **sem perder
metadados**. O `scan.py` (somente leitura) analisa cada vídeo e classifica em `never`, `keep`, `remux`,
`reencode`, `review` ou `repair-first`, com o id da regra e o motivo. Depois de revisar o plano,
o `apply.py` converte (com portão de paridade de metadados e verificações estruturais) e o `undo.py`
desfaz. Originais nunca são apagados pelo apply: vão para `media-convert-backup/` com a mesma árvore
de pastas. Em disco pequeno, converta em lotes (`--max-new-bytes SIZE`) e libere os backups em um
passo separado e explícito (`--release-backup PLAN_DIR`, dry-run + token); no undo, item liberado fica convertido e os sidecars renomeados voltam ao nome anterior. No release, `size_grew`
é informação; só avisos de qualidade/paridade/estrutura bloqueiam (`--allow-warned`/`--include-warned`).
O undo pula itens já liberados (ficam convertidos) e continua restaurando os demais, sem travar as
etapas anteriores.

> English: read-only probe + decision engine for a video library, plus a gated apply/undo converter.

## Uso

```bash
bash plugins/media-convert/skills/media-convert/scripts/check_prereqs.sh --json
python3 -I plugins/media-convert/skills/media-convert/scripts/scan.py PASTA --out PLANO
# revise PLANO/report.html e PLANO/review.csv, depois:
python3 -I plugins/media-convert/skills/media-convert/scripts/apply.py PLANO        # simulação (dry-run)
python3 -I plugins/media-convert/skills/media-convert/scripts/apply.py PLANO --apply
# desfazer (restaura os originais do backup, só se o convertido estiver intacto):
python3 -I plugins/media-convert/skills/media-convert/scripts/undo.py PLANO --dry-run
python3 -I plugins/media-convert/skills/media-convert/scripts/undo.py PLANO
```

Opções avançadas (tabela completa em `skills/media-convert/SKILL.md`): `--profile hevc`
+ `--recompress` (economia de espaço, com trava de tamanho), `--crf N` / `--preset`,
`--output beside` / `--backup-dir NOME`, `--reference DIR`, `--cache ARQUIVO` /
`--include-excluded`, `--include-takeout-trash` (lixeira do Takeout: `Lixeira`/`Trash`/...), `--drop-data-streams` / `--drop-hdr10plus` /
`--allow-lossy-from-master`, `--extract-bitmap-subs` (detalhe abaixo),
`--sdr-copy` (planejado, sem efeito ainda: registrado no plano), `--progress off`, `--quality-sample N`,
`--accept-growth`, `--skip-growth-risk`, `--jobs N`, `--only ID,...` / `--limit N`, `--max-new-bytes SIZE` (lote),
`--release-backup PLAN_DIR` (libera backups; passo separado, dry-run + token), `--allow-warned`,
`--hwaccel off|auto|hybrid|nvenc|amf|qsv|vaapi|videotoolbox` (`hybrid`: pools CPU `--jobs` +
GPU `--gpu-jobs` numa fila, `--hybrid-route large` opcional, mesmo fallback/gates)
(opt-in: GPU com fallback automático para CPU; matriz de instalação em
`skills/media-convert/references/hwaccel.md`).

Gera `plan.json` (determinístico), `report.csv`, `review.csv`, `report.html` (com seção de qualidade
e veredito por item após o apply), `summary.txt`, e após o apply `quality.csv` mais os arquivos por
quadro em `metrics/`.
Com `--exclude-list ARQUIVO` (um caminho por linha) o scan pula esses arquivos - por exemplo, os que o
media-repair marcou como `repair-first`: cada video listado vira um item `never` (regra N0) com o motivo, junto com seus stills listados (unidade inteira retida, P2; um still listado sozinho vira N0 via a entrada do video, e o video nao listado nao entra no plano).

## Decisões aplicadas como padrão (D1–D4)

| Id | Decisão | Flag para mudar |
|---|---|---|
| D1 | substituir (`replace`): o original vai para `media-convert-backup/`, nunca é apagado | `--output beside` (gera `<nome>.conv.mp4` ao lado para `.mp4`, `<nome>.mp4` para outras extensões) |
| D2 | AC-3/E-AC-3 viram AAC 128k mono / 256k estéreo / 384k 3–5 canais / 512k 5.1+ | `--ac3 copy` (mantém AC-3, que passa a ser conforme) |
| D3 | entrelaçado é mantido (H.264 entrelaçado); `bwdif` é opcional e dobra os quadros | `--deinterlace bwdif` |
| D4 | avisos de qualidade aplicam e avisam (WARN); falhas estruturais/paridade bloqueiam | sem flag CLI (só nas configurações do plano: `thresholds`, `quality_warning_policy`) |

Perfil padrão: H.264 High CRF 18 (17 para altura ≤ 576) preset `slow` + AAC em MP4 com `faststart`;
HDR/10 bits força HEVC Main 10 (`hvc1`), nunca reduz para 8 bits nem faz tone-mapping silencioso.

## O que nunca é tocado

Live Photos (N4, com `ContentIdentifier`) e provável Live/motion do Google Takeout sem identificador
(N4b: vídeo de até 4,5 s com foto de mesmo nome na pasta, ou marcado como foto em movimento);
Dolby Vision (N5), vídeo espacial (N6), câmera lenta (> 61 fps, N7), arquivos com identificador Apple
(N8), `*.photoslibrary` (N1), pastas de referência (N2), placeholders de nuvem e arquivos recentes
(`--min-age`, N3). Interrompidos/inclassificáveis vão para `repair-first` (media-repair diagnostica).
Uma `*.photoslibrary` é recusada antes de qualquer leitura (nem listar/stat): oriente a exportar os originais primeiro (Fotos > Exportar originais não modificados, com Exportar XMP, ou `osxphotos`) e converta a pasta exportada.

Legendas bitmap (DVD/PGS/DVB) só com `--extract-bitmap-subs`: vão para `<nome>.<idioma>.mks` ao lado do MP4
(cópia exata, verificada, desfeita pelo undo). Vídeo entrelaçado nunca vira HEVC (regra V6). No macOS, cada arquivo
novo passa pelo teste de reprodução do AVFoundation; no Linux esse teste aparece como `skipped`.

## Qualidade (D4)

Cada reencode mede SSIM e PSNR em **todos os quadros** (e VMAF quando o ffmpeg tem `libvmaf`;
sem `libvmaf` fica registrado como `skipped (no libvmaf)`). Remux confere hash do vídeo decodificado
(bit-exato). Abaixo do limiar, o item **é aplicado com aviso** (lista no resumo do apply, em
`quality.csv` e no journal); abaixo do piso severo, mesma coisa enquanto `quality_warning_policy`
for `warn`. O que nunca passa em silêncio: paridade de metadados, decodificação, duração/quadros/
timestamps, ordem de campos, HDR, `moov` antes de `mdat`. Itens recusados, rejeitados ou falhados
antes da medição aparecem no `report.html` como `REJECTED`/`REFUSED`/`FAILED: <motivo>`
(nunca como medidos); o que o apply não processou aparece como `n/a (classe X)` ou `not run`.

Os limiares (SSIM/PSNR/VMAF, WARN e pisos) são **provisórios** — a auditoria A03 calibra com arquivos
reais — e vivem nas configurações do plano (`thresholds`, mesma fonte do relatório); a referência é
[`references/quality.md`](skills/media-convert/references/quality.md). Reencode maior que a fonte
ganha o aviso `size_grew` (até 2x; acima disso só com `--accept-growth`). O forecast de crescimento
é por (codec de origem, perfil de destino): `--profile hevc` mostra o forecast HEVC de VP9/AV1, e
quando o risco de rejeição do `compat` é alto e o HEVC reduz, summary/report/dry-run sugerem
`--profile hevc` com o trade-off (default segue `compat`). Na paridade de metadados, o carimbo
`XMP-x:XMPToolkit` (versão do ExifTool que reserializou o XMP) pode mudar e fica registrado no
journal (`tags_allowed`, antigo -> novo); qualquer outro XMP (datas, descrição, título) continua
comparado e uma mudança rejeita o item. Detalhes também na tabela
de decisão [`references/decision-table.md`](skills/media-convert/references/decision-table.md).

Testes: `python3 -I plugins/media-convert/tests/run_tests.py` (somente arquivos sintéticos).
Especificação: [SPEC.md](SPEC.md).

## Instalação

Pelo instalador do repositório: `./install.sh --agent all --skill media-convert`
ou, no Claude Code:
```
/plugin marketplace add romualdoag/romualdoag-public-skills
/plugin install media-convert --marketplace romualdoag/romualdoag-public-skills
```
Detalhes por cliente: [README principal](../../README.md#instalação).
