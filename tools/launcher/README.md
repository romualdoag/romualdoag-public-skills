# Launcher das skills de mídia (issue #210)

Monta e roda os comandos documentados nos `SKILL.md` (`scan` / `review` /
`apply` / `undo`) sem que você digite PATHs longos e flags na mão.
Só monta comandos que já existem nos docs — a lógica dos plugins não muda.

- **Nativo no Windows, igual no macOS/Linux:** só Python 3.9+ stdlib
  (`tkinter` incluso no Python oficial), sem instalar nada, sem rede.
- **Consentimento explícito:** pré-visualiza o comando idêntico ao do doc;
  qualquer coisa destrutiva (`--apply`, `replace`/`undo` sem `--dry-run`,
  `purge`) só roda com `APLICAR` digitado (purge: com o TOKEN impresso na
  listagem). A GUI recusa `--apply`/`--yes`/`--confirm`/`--purge-quarantine`/
  `--no-backup` no campo "Extra flags" e pede o `--expect-sha256` real do
  passo de diagnose (o placeholder nunca executa).
- **Logs:** cada execução grava `launcher-logs/launcher-DATA-HORA-ms-op-PID.log`
  (`-N` antes de `.log` só quando o relógio repete o carimbo; nunca sobrescreve
  um log existente)
  com comando, pasta, saída e exit code; o exit code do comando é também o
  exit code do launcher (falha nunca aparece como OK).
- **Gates:** dry-run é o padrão; `--apply` roda o dry-run primeiro e só
  continua se ele sair 0; `OUT` dentro da pasta varrida é recusado
  (`o-scan`, `s-scan`, `c-scan` e a GUI); `purge` sem TOKEN é recusado.

## Abrir

Windows (Python de python.org, com **Add python.exe to PATH**):

```bat
py -I tools\launcher\launcher.py --gui
```

ou duplo-clique em `tools\launcher\launcher.bat`. Sem janela gráfica
(SSH, servidor), o modo texto faz o mesmo:

```powershell
py -I tools\launcher\launcher.py o-scan --help
```

macOS/Linux:

```bash
python3 -I tools/launcher/launcher.py --gui
sh tools/launcher/launcher.command   # atalho que abre o wizard
```

## Uso (modo texto)

Tudo só **mostra** o comando; `--run` executa (e grava o log):

```powershell
# 1. pré-requisito da skill (no Windows: win-setup.ps1 -VerifyOnly)
py -I tools\launcher\launcher.py doctor --skill media-organize --run

# 2. plano somente-leitura (igual ao SKILL.md)
py -I tools\launcher\launcher.py o-scan D:\Fotos --dest D:\Organizadas --out C:\Plano --tz America/Sao_Paulo --run

# 3. dry-run: imprime, não escreve nada
py -I tools\launcher\launcher.py o-apply C:\Plano\plan.json --mode copy --run

# 4. aplicar de verdade: dry-run roda primeiro; so continua se sair 0
py -I tools\launcher\launcher.py o-apply C:\Plano\plan.json --mode copy --apply --run --consent APLICAR

# 5. desfazer
py -I tools\launcher\launcher.py o-undo C:\Plano\journal.jsonl --dry-run --run
```

Convert e sensitive seguem o mesmo molde (`c-scan`, `c-apply`, `c-undo`,
`s-scan`, `s-apply`, `s-undo`); repair usa `r-diagnose`, `r-replace`
(`--run` sozinho = `--dry-run`; `--apply --consent APLICAR` executa) e
`r-metadata`. `s-models` só mostra o comando de baixar modelos — o launcher
nunca o executa (precisa de rede; rode você após ler `references/privacy.md`).
`s-purge --journal ... --run` só lista e imprime o TOKEN; apagar exige
`--confirm TOKEN --run --consent TOKEN`.

## Comandos cobertos (idênticos aos docs)

| Wizard / CLI | Comando montado (o doc manda; `py -I` = o seu Python com `-I`) |
|---|---|
| `doctor` (POSIX) | `bash scripts/check_prereqs.sh --json` |
| `doctor` (Windows) | `powershell -ExecutionPolicy Bypass -File .\win-setup.ps1 -VerifyOnly` |
| `o-scan` | `scan.py SRC... --dest DEST --out PLANO --tz ZONA` |
| `o-recover` | `recover_dates.py PLANO --tz ZONA [--search ...] [--sheets]` |
| `o-apply` | `apply.py PLANO/plan.json --mode copy [--set-file-date]` + `--apply` |
| `o-undo` | `undo.py PLANO/journal.jsonl [--dry-run]` |
| `c-scan` | `scan.py ROOT... --out PLANO [--reference ...] [--min-age ...] [--cache ...] [--jobs N] [--exclude-list ...] [--hwaccel ...] [--include-excluded]` |
| `c-apply` / `c-undo` | `apply.py PLANO [--only ...] [--limit N] [--apply]` · `undo.py PLANO [--dry-run] [--only ...]` |
| `s-scan` (sem `-I`, como no doc) | `scan.py ROOT... --out RELATORIO [--sensitive-at ...] [--review-at ...] [--min-age ...] [--no-second-opinion] [--no-blur]` |
| `s-apply` (sem `-I`) | `apply.py RELATORIO/plan.json --disposition rename --tiers sensitive [--only ...] [--dest ...] [--apply]` |
| `s-undo` / `s-purge` | `undo.py RELATORIO/journal.jsonl [--dry-run]` · `apply.py --purge-quarantine --journal ... [--yes --confirm TOKEN]` |
| `r-diagnose` | `diagnose.py COPIA [--apple] [--full] [--json]` |
| `r-replace` | `replace_original.py ORIGINAL CORRIGIDO --expect-sha256 HASH [--apple] [--keep-mtime] [--dry-run]` |
| `r-metadata` | `exiftool -tagsFromFile COPIA -all:all -o NOVA CORRIGIDO` |

Detalhe herdado dos docs e mantido aqui de propósito: `media-sensitive`
usa `python` **sem** `-I` (o scan escolhe o venv sozinho); as demais usam
`python -I`. Flags avançadas de cada script passam como estão no doc;
o teste `test_launcher.py` trava essa igualdade (fail-before da #210).

## Testes

```bash
python3 -I tools/launcher/test_launcher.py   # 27 verificações, exit 0 = pass
```

Mais os gates do repo: `python3 -I tests/check_repo.py` (inclui
`check_launcher`, que executa este teste no `repo-check` e no
`tests/ci/run.sh`), `python3 tools/sync_shared.py --check` e o grep de
privacidade do `AGENTS.md`.
