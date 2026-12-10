# media-convert - padronizar vídeos sem perder qualidade nem metadados

Skill portável (Agent Skills / `SKILL.md`) que leva uma biblioteca de vídeos a um padrão tocável em
qualquer lugar (H.264 + AAC em MP4; HEVC Main 10 para HDR/10 bits), **sem perda visível** e **sem perder
metadados**. Esta versão (0.1.0) só faz o **plano, somente leitura**: `scan.py` analisa cada vídeo e
classifica em `never`, `keep`, `remux`, `reencode`, `review` ou `repair-first`, com o id da regra e o motivo.
A conversão (`apply`/`undo`) vem nas próximas versões.

> English: read-only probe + decision engine for a video library; apply/undo come later.

## Uso

```bash
bash plugins/media-convert/skills/media-convert/scripts/check_prereqs.sh --json
python3 -I plugins/media-convert/skills/media-convert/scripts/scan.py PASTA --out PLANO
```

Gera `plan.json` (determinístico), `report.csv`, `review.csv`, `report.html` e `summary.txt`.
Nunca toca: Live Photos, Dolby Vision, vídeo espacial, câmera lenta (> 61 fps), arquivos com identificador
Apple, `*.photoslibrary`, pastas de referência, placeholders de nuvem e arquivos recentes (`--min-age`).
Também não toca a parte de movimento de Live Photos exportada pelo Google Takeout sem identificador (regra N4b): vídeo de até 4,5 s com foto de mesmo nome na pasta, ou marcado como foto em movimento.

Decisões do usuário já aplicadas como padrão: substituir com original em `media-convert-backup/`;
AC-3 vira AAC; entrelaçado é mantido (`--deinterlace bwdif` é opcional); avisos de qualidade aplicam e avisam.

Legendas bitmap (DVD/PGS/DVB) só com `--extract-bitmap-subs`: vão para `<nome>.<idioma>.mks` ao lado do MP4
(cópia exata, verificada, desfeita pelo undo). Vídeo entrelaçado nunca vira HEVC (regra V6). No macOS, cada arquivo
novo passa pelo teste de reprodução do AVFoundation; no Linux esse teste aparece como `skipped`.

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
