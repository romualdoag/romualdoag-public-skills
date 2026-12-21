# QUICKSTART-Windows (nativo, sem Git Bash/WSL)

`media-consolidate` roda o fluxo Python inteiro no Windows nativo com `py -I`,
sem bash: `init`, `scan`, `dry-run`, `apply`, `report` e `undo` funcionam com
as skills irmãs instaladas. O que **não** roda sem bash é o **doctor combinado**
(`scripts/consolidate.py doctor`), que chama o `check_prereqs.sh` de cada
irmã: sem Git Bash/WSL ele não verifica nada e falha fechado
(`required_ok: false`, `doctor_ran: false`, `stages_skipped` com o motivo,
exit 1). O instalador e o `check_prereqs.sh` também são scripts bash.

## 1. Verificação sem bash (manual)

No PowerShell, na pasta da skill (a que contém `scripts/`):

```powershell
py --version
ffmpeg -version
exiftool -ver
```

`py --version` precisa ser 3.9+ (o scan da skill irmã media-sensitive exige
3.9-3.14 para os wheels de onnxruntime/numpy). Se `ffmpeg`/`exiftool`
faltarem, instale as ferramentas portáteis pelo win-setup.ps1 da skill media-organize
(ou `winget install -e --id Gyan.FFmpeg` e
`winget install -e --id OliverBetz.ExifTool`) e confira de novo. Depois de
`winget install`, abra um terminal novo ou rode a linha `export PATH=...` que o
`check_prereqs.sh` imprime no doctor (a sessão atual do Git Bash não herda o
PATH que o winget grava no registro). Para as
demais skills irmãs, copie as pastas de plugins manualmente ou rode o
instalador no WSL/Git Bash.

`scripts/consolidate.py doctor --state STATE --json` sem bash continua saindo
1 com `doctor_ran: false`: trate como **não verificado**, nunca como
"prereqs ok". Em máquina com Git Bash/WSL, use o doctor combinado normal
(`bash scripts/check_prereqs.sh --json` e `scripts/consolidate.py doctor`).

## 2. Uso normal (sem bash)

```powershell
py -I scripts\consolidate.py init --state STATE --source ORIGEM --dest DESTINO --tz America/Sao_Paulo --work-mode copy --min-age 0
py -I scripts\consolidate.py scan --state STATE intake
py -I scripts\consolidate.py dry-run --state STATE intake
py -I scripts\consolidate.py apply --state STATE intake --confirm TOKEN
```

Repita `scan` -> `dry-run` -> pergunta explícita ("Aplicar agora?") ->
`apply --confirm TOKEN` para cada etapa (repair, dedup, organize, convert,
sensitive), como em `SKILL.md`. `--work-mode move` é alias do padrão `in-place`
(mover: as pastas informadas são alteradas); `--work-mode copy` é copiar (intake
só existe no modo copiar; zips são extraídos um por vez). As etapas chamam os scripts irmãos com `py -I`;
os modelos da sensitive pedem consentimento próprio (`fetch_models.py` da skill irmã media-sensitive:
mostre tamanhos/licenças antes de `--yes`).
