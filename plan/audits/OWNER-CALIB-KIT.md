# OWNER-CALIB-KIT — calibração HW #353 (Windows × nvenc) e #354 (macOS × videotoolbox)

Kit copiável para o dono rodar o protocolo §2 de
`plan/research/CALIB-FOLLOWUP-299.md` nas próprias máquinas. Docs-only: não
muda código, mapeamento nem thresholds; os cards #353/#354 continuam abertos
até a medição e a decisão de mapeamento (que, se houver, vai em PR próprio com
o delta pareado de `quality.csv` + `hwaccel_tests` atualizado, conforme a
decisão do dono na #333).

Conferido contra o código atual (`origin/main` c17a000; `scan.py --help`,
`apply.py --help` e execução CPU no Linux): `quality.py` **não** é CLI (é
importado por `apply.py`; `python3 -I quality.py --help` não imprime ajuda e
sai 0), e `hwaccel.py` recebe posicionais `[ffmpeg] [profile]`, não `--help`.
Todas as flags usadas abaixo existem no argparse de `scan.py`/`apply.py`.

## 0. Checklist rápido

1. Conferir ferramentas, registrar versões e provar o encoder de hardware
   (§1 e §4).
2. Criar scratch fora da biblioteca + 4 fontes sintéticas (§2).
3. Rodar N=18 e N=23, `--hwaccel off` vs backend, com cópia limpa por célula
   (§3).
4. Conferir `encoder` e ausência de fallback; extrair a tabela compacta (§5).
5. Preencher a tabela em `CALIB-FOLLOWUP-299.md` §2 e a linha no DEVLOG;
   copiar de volta só números agregados (§6 e §4).

## 1. Segurança, pré-requisitos e prova do backend

- **Nunca rodar na biblioteca real.** Use só o scratch (`$env:TEMP\mc-calib`
  no Windows, `$HOME/mc-calib` no macOS). `apply.py --apply` move o original
  para `media-convert-backup/`; `scan.py` lê/hasheia os arquivos e grava cache.
  O kit só aponta `scan.py`/`apply.py` para cópias descartáveis.
- O conjunto padrão é **sintético** (4 clipes de 6 s, 1280x720, `mpeg4` em
  AVI com MP3). É pequeno de propósito: 4 itens × 4 células ≈ poucos minutos
  em CPU/HW e não carrega nenhum dado do usuário.
- Ferramentas necessárias: Python 3.9+ (stdlib only; `py -I` no Windows
  nativo, `python3 -I` no macOS), `ffmpeg` + `ffprobe` com `libx264` e
  `exiftool` no `PATH`. `libx265` não é usado (`--profile compat`).
- `libvmaf` é opcional: sem ele `quality.csv` registra
  `skipped (no libvmaf)`; o protocolo exige SSIM/PSNR (filtros embutidos).
- Nada aqui instala driver nem baixa ferramenta. No Windows,
  `win-setup.ps1 -VerifyOnly -Hwaccel` **não baixa nada** e só reporta
  PATH/versões/encoder/GPU; o driver NVIDIA é instalação manual. No macOS,
  VideoToolbox é embutido (não há driver).

### Windows (PowerShell)

```powershell
$ErrorActionPreference = "Stop"
$repo = "<REPO>"    # checkout do repo; troque pelo caminho da sua cópia
$skill = Join-Path $repo "plugins\media-convert\skills\media-convert"
# Se instalou as ferramentas portáteis pelo win-setup.ps1:
if (Test-Path "$env:LOCALAPPDATA\media-tools\bin") {
    $env:PATH = "$env:LOCALAPPDATA\media-tools\bin;" + $env:PATH
}

$workspace = Join-Path $env:TEMP "mc-calib"
& "$skill\scripts\win-setup.ps1" -VerifyOnly -Hwaccel
py -I "$skill\scripts\hwaccel.py" ffmpeg compat
ffmpeg -hide_banner -encoders | Select-String -Pattern "h264_nvenc|libx264"
ffmpeg -hide_banner -hwaccels

# Prova que o nvenc realmente codifica (flags exatas do mapeamento N=18).
ffmpeg -nostdin -hide_banner -v error -f lavfi -i "testsrc2=s=1280x720:r=30:d=2" -an `
  -c:v h264_nvenc -preset p4 -tune hq -rc vbr -cq 18 -b:v 0 -f null -
"smoke nvenc rc=$LASTEXITCODE"
```

Se o smoke falhar (rc != 0), corrija driver/PATH antes de calibrar: o
`apply.py` faz fallback automático para CPU e a célula sairia com `libx264`
(não é medida de hardware). `win-setup.ps1` sem `-VerifyOnly` baixa as
ferramentas portáteis e instala pacotes — só rode se precisar e aceitar isso;
ele nunca instala driver.

### macOS (shell)

```sh
REPO="<REPO>"    # checkout do repo
SKILL="$REPO/plugins/media-convert/skills/media-convert"
export WORK="$HOME/mc-calib"

bash "$SKILL/scripts/check_prereqs.sh" --json
python3 -I "$SKILL/scripts/hwaccel.py" ffmpeg compat
ffmpeg -hide_banner -encoders | grep -E "h264_videotoolbox|libx264"
ffmpeg -hide_banner -hwaccels

# Prova que o videotoolbox realmente codifica (flag exata do mapeamento N=18: q:v 71).
ffmpeg -nostdin -hide_banner -v error -f lavfi -i "testsrc2=s=1280x720:r=30:d=2" -an \
  -c:v h264_videotoolbox -q:v 71 -f null -
echo "smoke videotoolbox rc=$?"
```

`check_prereqs.sh` só reporta; não passa `--install --yes` no kit.

## 2. Fontes sintéticas (foto + clipe, fácil/difícil)

O `scan.py` só caminha extensões de vídeo (`medialib.VIDEO_EXT`) e o
`apply.py` só converte itens de vídeo; uma foto solta (`.jpg`/`.png`) não
gera item. Por isso o eixo **foto** entra como clipe derivado de uma imagem
estática (PNG → loop de 6 s em AVI `mpeg4`), e o eixo **clipe** como vídeo
sintético com movimento. Os 4 ficam em AVI `mpeg4`+MP3 para o scan planejar
**reencode E1** (não remux/keep).

- `foto_easy`: barras SMPTE (conteúdo liso).
- `foto_hard`: still de `mandelbrot` (alto detalhe espacial).
- `clip_easy`: `testsrc2` com movimento.
- `clip_hard`: zoom animado de `mandelbrot`.

Regras importantes: 1280x720 (altura > 576 para o CRF N valer exatamente; em
SD o `crf_h264_sd` é N−1) e 6 s (> 4.5 s; clipe curto com JPG de mesmo stem
vira N4b "Live Photo" e nunca é convertido). Os PNGs ficam um nível acima de
`src/`, fora do scan; ainda assim os stems são distintos.

Os blocos de shell/PowerShell assumem a mesma sessão de terminal aberta em
§1–§2 (as variáveis `$skill`/`$workspace` no Windows, `$SKILL`/`$WORK`/`$SRC`
no macOS); em sessão nova, redefina-as antes de continuar.

### Windows (PowerShell)

```powershell
$src = Join-Path $workspace "sources"
if (Test-Path $workspace) { Remove-Item -Recurse -Force $workspace }
New-Item -ItemType Directory -Path $src -Force | Out-Null

ffmpeg -nostdin -v error -y -f lavfi -i "smptebars=s=1280x720" -frames:v 1 (Join-Path $workspace "foto_easy.png")
ffmpeg -nostdin -v error -y -loop 1 -framerate 30 -i (Join-Path $workspace "foto_easy.png") -f lavfi -i "sine=d=6" -t 6 -c:v mpeg4 -q:v 5 -c:a mp3 -shortest (Join-Path $src "foto_easy.avi")
ffmpeg -nostdin -v error -y -f lavfi -i "mandelbrot=s=1280x720:r=30:start_scale=2:end_scale=1" -frames:v 1 (Join-Path $workspace "foto_hard.png")
ffmpeg -nostdin -v error -y -loop 1 -framerate 30 -i (Join-Path $workspace "foto_hard.png") -f lavfi -i "sine=d=6" -t 6 -c:v mpeg4 -q:v 5 -c:a mp3 -shortest (Join-Path $src "foto_hard.avi")
ffmpeg -nostdin -v error -y -f lavfi -i "testsrc2=s=1280x720:r=30:d=6" -f lavfi -i "sine=d=6" -c:v mpeg4 -q:v 5 -c:a mp3 -shortest (Join-Path $src "clip_easy.avi")
ffmpeg -nostdin -v error -y -f lavfi -i "mandelbrot=s=1280x720:r=30:start_scale=2:end_scale=1" -t 6 -f lavfi -i "sine=d=6" -c:v mpeg4 -q:v 5 -c:a mp3 -shortest (Join-Path $src "clip_hard.avi")
```

### macOS (shell)

```sh
SRC="$WORK/sources"
rm -rf "$WORK"
mkdir -p "$SRC"

ffmpeg -nostdin -v error -y -f lavfi -i "smptebars=s=1280x720" -frames:v 1 "$WORK/foto_easy.png"
ffmpeg -nostdin -v error -y -loop 1 -framerate 30 -i "$WORK/foto_easy.png" -f lavfi -i "sine=d=6" -t 6 -c:v mpeg4 -q:v 5 -c:a mp3 -shortest "$SRC/foto_easy.avi"
ffmpeg -nostdin -v error -y -f lavfi -i "mandelbrot=s=1280x720:r=30:start_scale=2:end_scale=1" -frames:v 1 "$WORK/foto_hard.png"
ffmpeg -nostdin -v error -y -loop 1 -framerate 30 -i "$WORK/foto_hard.png" -f lavfi -i "sine=d=6" -t 6 -c:v mpeg4 -q:v 5 -c:a mp3 -shortest "$SRC/foto_hard.avi"
ffmpeg -nostdin -v error -y -f lavfi -i "testsrc2=s=1280x720:r=30:d=6" -f lavfi -i "sine=d=6" -c:v mpeg4 -q:v 5 -c:a mp3 -shortest "$SRC/clip_easy.avi"
ffmpeg -nostdin -v error -y -f lavfi -i "mandelbrot=s=1280x720:r=30:start_scale=2:end_scale=1" -t 6 -f lavfi -i "sine=d=6" -c:v mpeg4 -q:v 5 -c:a mp3 -shortest "$SRC/clip_hard.avi"
```

Conferência rápida (deve dar `reencode 4`, `by rule: E1=4`):

```sh
python3 -I "$SKILL/scripts/scan.py" "$SRC" --out "$WORK/smoke-plan" \
  --min-age 0 --profile compat --crf 18 --hwaccel off \
  --cache "$WORK/smoke-cache.sqlite3" --progress off
```

No Windows, o mesmo com
`py -I "$skill\scripts\scan.py" "$src" --out "$workspace\smoke-plan" ...`.

> Opcional (cópia de trabalho): se quiser uma fonte real, **copie** um vídeo
> para `$workspace/sources/` (nunca mova; nunca aponte o scan para a
> biblioteca), com nome neutro (`real_a.avi`), e rode a mesma matriz. No que
> voltar ao repo, só números — sem nome, data, lugar ou caminho.

## 3. Matriz de execução: N=18 e N=23, off vs backend

Uma célula = um diretório `runs/N<N>-<backend>/` com cópia própria de `src/`,
`plan/` próprio e `timing.txt`. Motivos:

- `apply.py --apply` no modo default `replace` move os originais para
  `media-convert-backup/`; a cópia limpa por célula mantém as 4 fontes
  byte-idênticas entre CPU e HW.
- `quality.csv` é reconstruído do `journal.jsonl` daquele `plan/`; reusar o
  mesmo `plan/` entre duas execuções mistura/sobrescreve linhas por `id`.
- O scan usa `--crf N --profile compat --min-age 0` e `--cache` próprio da
  célula; o apply usa `--hwaccel <backend> --jobs 1 --progress off` e o mesmo
  binário ffmpeg do scan (o plano recusa se a versão do ffmpeg mudar).
- `--jobs 1` fixa a medição serial; `--progress off` só silencia stderr (plano
  e journal ficam byte-idênticos).
- Não use `--hwaccel auto` aqui: o backend tem de ser explícito
  (`nvenc` no Windows, `videotoolbox` no macOS; `off` na CPU).

Células por SO (4 no total): `N18-off`, `N18-<backend>`, `N23-off`,
`N23-<backend>`. O `wall_s` gravado é o tempo total do `apply.py --apply`
(encode + checagens + SSIM/PSNR full-frame; o scan é etapa à parte, igual para
todas as células). Inclui o portão AVFoundation no macOS quando o `swift` está
disponível.

### Windows (PowerShell)

```powershell
function Invoke-CalibCell {
    param([int]$N, [string]$Backend)
    $run = Join-Path $workspace ("runs\N{0}-{1}" -f $N, $Backend)
    if (Test-Path $run) { Remove-Item -Recurse -Force $run }
    $runSrc = Join-Path $run "src"
    New-Item -ItemType Directory -Path $runSrc -Force | Out-Null
    Copy-Item -Path (Join-Path $workspace "sources\*.avi") -Destination $runSrc
    $plan = Join-Path $run "plan"
    $scanLog = Join-Path $run "scan.log"
    $applyLog = Join-Path $run "apply.log"

    py -I (Join-Path $skill "scripts\scan.py") $runSrc --out $plan `
        --min-age 0 --profile compat --crf $N --hwaccel $Backend `
        --cache (Join-Path $run "cache.sqlite3") --progress off *> $scanLog
    if ($LASTEXITCODE -ne 0) { throw "scan falhou rc=$LASTEXITCODE; veja $scanLog" }

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    py -I (Join-Path $skill "scripts\apply.py") $plan --apply `
        --hwaccel $Backend --progress off --jobs 1 *> $applyLog
    $rc = $LASTEXITCODE
    $sw.Stop()
    $line = "wall_s={0:F2} rc={1}" -f $sw.Elapsed.TotalSeconds, $rc
    Set-Content -Path (Join-Path $run "timing.txt") -Value $line -Encoding ASCII
    Write-Host ("[N{0} {1}] rc={2} wall_s={3:F2}" -f $N, $Backend, $rc, $sw.Elapsed.TotalSeconds)
}

foreach ($N in 18, 23) {
    foreach ($b in @("off", "nvenc")) { Invoke-CalibCell -N $N -Backend $b }
}
```

### macOS (shell)

```sh
run_cell() {
  N="$1"; BACKEND="$2"
  RUN="$WORK/runs/N$N-$BACKEND"
  rm -rf "$RUN"
  mkdir -p "$RUN/src"
  cp "$SRC"/*.avi "$RUN/src/"
  python3 -I "$SKILL/scripts/scan.py" "$RUN/src" --out "$RUN/plan" \
    --min-age 0 --profile compat --crf "$N" --hwaccel "$BACKEND" \
    --cache "$RUN/cache.sqlite3" --progress off >"$RUN/scan.log" 2>&1
  t0=$(python3 -c 'import time; print(time.time())')
  set +e
  python3 -I "$SKILL/scripts/apply.py" "$RUN/plan" --apply --hwaccel "$BACKEND" \
    --progress off --jobs 1 >"$RUN/apply.log" 2>&1
  rc=$?
  set -e
  t1=$(python3 -c 'import time; print(time.time())')
  python3 - "$RUN/timing.txt" "$t0" "$t1" "$rc" <<'PY'
import sys
path, t0, t1, rc = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
open(path, "w", encoding="utf-8").write("wall_s=%.2f rc=%s\n" % (t1 - t0, rc))
PY
  echo "[N$N $BACKEND] rc=$rc $(cat "$RUN/timing.txt")"
}

run_cell 18 off
run_cell 18 videotoolbox
run_cell 23 off
run_cell 23 videotoolbox
```

Cada célula precisa terminar com `rc=0` e `summary: done=4`. Qualquer `rc != 0`,
item `rejected`/`kept` ou `encoder` diferente do esperado invalida a célula:
conserte e rode de novo, não registre como medida.

## 4. Registro de versões e onde preencher as tabelas

Registre **antes** de rodar (o mesmo `ffmpeg` do scan e do apply; versão
diferente faz o apply recusar plano velho) e leve as linhas para o PR:

- SO/build, arquitetura, GPU e driver (ou chip Apple), versão do `ffmpeg` +
  se é build essentials/full e tem `libvmaf`, `python`/`py`, `exiftool` e o
  commit do repo (`git rev-parse --short HEAD`).
- Resultado do `hwaccel.py` (`compat`) e do smoke do backend.
- Se houver `hwaccel_fallback`/`unavailable`, a célula não é HW: registre o
  motivo, conserte e repita.

### Comandos de captura — Windows (PowerShell)

```powershell
py -I "$skill\scripts\hwaccel.py" ffmpeg compat
ffmpeg -hide_banner -version | Select-Object -First 1
ffmpeg -hide_banner -filters | Select-String -Pattern "vmaf"
nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader
nvidia-smi | Select-String "CUDA Version"
Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, BuildNumber
py --version
exiftool -ver
git -C "$repo" rev-parse --short HEAD
```

### Comandos de captura — macOS (shell)

```sh
python3 -I "$SKILL/scripts/hwaccel.py" ffmpeg compat
ffmpeg -hide_banner -version | head -1
ffmpeg -hide_banner -filters | grep -i vmaf || true
sw_vers
system_profiler SPDisplaysDataType | grep -E "Chipset Model|Chip:|Metal" || true
sysctl -n machdep.cpu.brand_string
python3 --version
exiftool -ver
git -C "$REPO" rev-parse --short HEAD
```

### Onde preencher

1. **`plan/research/CALIB-FOLLOWUP-299.md` §2** — depois do parágrafo
   "Owner decision (2026-12-17, #333)" e antes de `## Follow-ups`, espelhando
   o estilo de "Result of the re-run (#351)" do §1, adicione uma subseção por
   célula. Modelo (troque `<...>` pelos números; uma tabela por N, CPU vs HW;
   ajuste o rótulo/flags do backend):

```markdown
### Result of the calibration — Windows x nvenc (#353)

Environment: Windows <build/version>, ffmpeg <version> (<build>), NVIDIA
<GPU> driver <version> (CUDA <version>), Python <version>, exiftool <version>,
repo <commit>; libvmaf <present|skipped>. Synthetic set: foto_easy, foto_hard,
clip_easy, clip_hard (1280x720, 6 s, mpeg4/AVI); `--profile compat`,
`--crf N`, apply `--jobs 1`, full-frame SSIM/PSNR; wall = total apply time
for 4 items.

| N | path | encoder | wall_s (4 items) | out_size total (bytes) | SSIM mean | PSNR-Y mean | quality | notes |
|---|---|---|---|---|---|---|---|---|
| 18 | CPU (`off`) | libx264 | <...> | <...> | <...> | <...> | <ok/warn> | <...> |
| 18 | `nvenc` | h264_nvenc | <...> | <...> | <...> | <...> | <ok/warn> | `-preset p4 -tune hq -rc vbr -cq 18 -b:v 0` |
| 23 | CPU (`off`) | libx264 | <...> | <...> | <...> | <...> | <ok/warn> | <...> |
| 23 | `nvenc` | h264_nvenc | <...> | <...> | <...> | <...> | <ok/warn> | `-preset p4 -tune hq -rc vbr -cq 23 -b:v 0` |

Per-item numbers: <cole as linhas do extract_calib.py, só números>.
Recommendation: <recomendação explícita de N/escala para esta célula; se
houver mudança de mapeamento, ela vai em PR próprio com o delta pareado de
quality.csv e o hwaccel_tests atualizado>.
```

Para o macOS × videotoolbox (`#354`), use o mesmo bloco com
`macOS <version> (<build>)`, `<Apple chip/GPU>`, encoders `libx264` e
`h264_videotoolbox`, e as flags `-q:v 71` (N=18) e `-q:v 63` (N=23) na coluna
`notes`. Se o `quality.csv` estiver com `vmaf = skipped (no libvmaf)`, diga
isso no Environment.

2. **`plugins/media-convert/DEVLOG.md`** — adicione uma linha na tabela do
topo (colunas `| # | Card | What | Test |`), no mesmo formato de
`CALIB-FOLLOWUP (#299)`. Modelo:

```markdown
| HW-CALIB-WIN-NVENC (#353) | mapeamento CRF->cq do nvenc PROVISIONAL sem medição no hardware do dono | calibração Windows x nvenc em N=18/23 (foto/clipe, fácil/difícil, CPU vs `h264_nvenc`): N=18 CPU <wall_s/out/SSIM/PSNR> vs HW <...>; N=23 CPU <...> vs HW <...>; recomendação e tabela completa em `plan/research/CALIB-FOLLOWUP-299.md` §2; mapeamento <mantido PROVISIONAL ou alterado no PR do delta pareado> | `hwaccel_tests` <atualizado se o mapeamento mudou> + suíte do media-convert verde |
```

Para #354, troque o rótulo/card por `HW-CALIB-MAC-VT (#354)`, `videotoolbox`
e `-q:v`. A linha do DEVLOG resume os números por N e a recomendação; a tabela
completa fica no §2. Sem mudança de mapeamento, o `quality.csv` pareado não é
necessário—só a tabela agregada; com mudança, o PR do dono leva o delta
pareado e o pin novo em `hwaccel_tests` (e a tabela de `references/hwaccel.md`).
CI continua CPU-only; nenhum encode GPU entra no CI.

## 5. Onde ler os resultados e como extrair as linhas

Arquivos por célula (`runs/N<N>-<backend>/`):

- `plan/quality.csv` — uma linha por item medido (só itens com `verdicts`);
  colunas relevantes: `id`, `src` (caminho absoluto do scratch — **não
  copiar**), `class`, `status`, `quality`, `encoder`, `frames`,
  `ssim_mean`, `ssim_min`, `ssim_p1`, `psnr_y_mean`, `psnr_y_min`,
  `psnr_y_p1`, `vmaf`, `error`, `messages`.
  - `encoder` esperado: `libx264` em `off`; `h264_nvenc` (Windows) ou
    `h264_videotoolbox` (macOS) no HW. Se vier `libx264` na célula HW, houve
    fallback/indisponibilidade — a célula não vale.
  - `quality` é o veredito do portão (`ok`/`warn`/...); o portão roda dentro
    do `apply.py` nos dois caminhos. `warn` não invalida (política `warn`
    aplica e avisa); registre.
- `plan/journal.jsonl` — registro terminal `convert` de cada item: tem
  `out_size` (bytes do MP4 final), `hwaccel`, `warnings` (é onde aparece
  `hwaccel_fallback`/`hwaccel ... unavailable`, que **não** vai para o
  `quality.csv`). `out_size` **não** existe no `quality.csv`.
- `timing.txt` — `wall_s` total e `rc` da execução (não existe tempo por item
  no journal/CSV; se quiser tempo por fonte, rode `--only <id>` separado).
- `plan/plan.json` — tamanho original de cada item (`items[].size`) e settings
  (`crf`/`hwaccel`/`profile`); contém caminhos/raízes absolutas — **não
  copiar**.

Extração rápida só do `quality.csv`:

Windows:

```powershell
$run = Join-Path $workspace "runs\N18-nvenc"
Import-Csv -Encoding UTF8 (Join-Path $run "plan\quality.csv") |
  Select-Object id, encoder, status, quality, ssim_mean, psnr_y_mean, psnr_y_p1 |
  Format-Table -AutoSize
```

macOS:

```sh
python3 -I - "$RUN/plan/quality.csv" <<'PY'
import csv, sys
for r in csv.DictReader(open(sys.argv[1], newline="", encoding="utf-8")):
    print(r["id"], r["encoder"], r["status"], r["quality"], r["ssim_mean"], r["psnr_y_mean"], r["psnr_y_p1"])
PY
```

Para juntar `quality.csv` + `journal.jsonl` (`out_size`) + `timing.txt`
(`wall_s`) + flag de fallback e gerar a tabela compacta, salve este script em
`extract_calib.py` dentro do scratch (o mesmo arquivo nos dois SOs):

```python
#!/usr/bin/env python3
"""Tabela compacta de calibração a partir de diretórios runs/N<N>-<backend>."""
import csv, json, os, re, sys

def load(run):
    plan = os.path.join(run, "plan")
    with open(os.path.join(plan, "quality.csv"), newline="", encoding="utf-8") as fh:
        qrows = list(csv.DictReader(fh))
    with open(os.path.join(plan, "plan.json"), encoding="utf-8") as fh:
        pj = json.load(fh)
    sizes = {it.get("id"): it.get("size") for it in pj.get("items", [])}
    last = {}
    with open(os.path.join(plan, "journal.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            if (r.get("op") == "convert" and r.get("id")
                    and r.get("status") in ("done", "rejected", "refused", "failed", "kept")):
                last[r["id"]] = r
    wall = ""
    tpath = os.path.join(run, "timing.txt")
    if os.path.exists(tpath):
        for tok in open(tpath, encoding="utf-8").read().split():
            if tok.startswith("wall_s="):
                wall = tok.split("=", 1)[1]
    m = re.match(r"N(\d+)-([A-Za-z0-9]+)$", os.path.basename(run.rstrip("/\\")))
    n, backend = (m.group(1), m.group(2)) if m else ("", "")
    rows = []
    for row in qrows:
        j = last.get(row["id"], {})
        warns = " ".join(j.get("warnings") or [])
        flag = "FALLBACK" if ("hwaccel_fallback" in warns or "unavailable" in warns) else ""
        rows.append({
            "n": n, "backend": backend, "id": row["id"],
            "tag": os.path.splitext(os.path.basename(row["src"]))[0],
            "encoder": row["encoder"], "status": row["status"],
            "quality": row["quality"], "ssim_mean": row["ssim_mean"],
            "psnr_y_mean": row["psnr_y_mean"], "psnr_y_p1": row["psnr_y_p1"],
            "src_bytes": sizes.get(row["id"], ""), "out_bytes": j.get("out_size", ""),
            "wall_s": wall, "flag": flag,
        })
    return rows

COLS = ["n", "backend", "id", "tag", "encoder", "status", "quality", "ssim_mean",
        "psnr_y_mean", "psnr_y_p1", "src_bytes", "out_bytes", "wall_s", "flag"]
rows = []
for arg in sys.argv[1:]:
    rows.extend(load(arg))
w = csv.DictWriter(sys.stdout, fieldnames=COLS, lineterminator="\n")
w.writeheader()
for r in rows:
    w.writerow(r)
```

Criar/rodar no Windows (PowerShell):

```powershell
# copie o bloco Python acima para dentro das aspas simples do here-string:
@'
<cole aqui o script extract_calib.py>
'@ | Set-Content -Encoding UTF8 (Join-Path $workspace "extract_calib.py")

$runs = @(Get-ChildItem (Join-Path $workspace "runs") -Directory | ForEach-Object { $_.FullName })
py -I (Join-Path $workspace "extract_calib.py") $runs |
  Tee-Object -FilePath (Join-Path $workspace "calib-table.csv")
```

Criar/rodar no macOS:

```sh
cat > "$WORK/extract_calib.py" <<'PY'
# ... mesmo conteúdo do script acima ...
PY
python3 -I "$WORK/extract_calib.py" "$WORK"/runs/N* | tee "$WORK/calib-table.csv"
```

Forma da saída (execução CPU de validação no Linux, só para mostrar as
colunas; não é medida de hardware):

```csv
n,backend,id,tag,encoder,status,quality,ssim_mean,psnr_y_mean,psnr_y_p1,src_bytes,out_bytes,wall_s,flag
18,off,000001,clip_easy,libx264,done,ok,0.996957,48.342,46.9,4906438,3795754,24.04,
18,off,000002,clip_hard,libx264,done,ok,0.993647,43.904,41.89,9960728,7590582,24.04,
18,off,000003,foto_easy,libx264,done,ok,0.999861,67.78,67.78,684172,64621,24.04,
18,off,000004,foto_hard,libx264,done,ok,0.998459,53.698,53.25,1466392,329893,24.04,
```

A tabela compacta já traz os números por N/backend/fonte; some `out_bytes` e
tire a média de SSIM/PSNR-Y por célula para a tabela do §2 do
`CALIB-FOLLOWUP-299.md` (ou cole também as linhas por item). `wall_s` é o
mesmo para as 4 linhas da célula (tempo total do apply).

## 6. O que copiar de volta (sem caminhos privados)

Pode voltar para o PR (em `CALIB-FOLLOWUP-299.md` §2 e no DEVLOG):

- a tabela agregada por N/backend/fonte: `n`, `backend`, `encoder`, `wall_s`,
  `out_bytes`, `ssim_mean`, `psnr_y_mean`, `psnr_y_p1`, veredito `quality`,
  flag de fallback (vazia ou `FALLBACK`);
- a linha de ambiente/versões (SO/build, ffmpeg + build, driver/CUDA ou chip
  Apple, Python, exiftool, commit do repo, libvmaf presente/ausente);
- a recomendação explícita de N/escala para a célula.

Não copie para o repo: `quality.csv` cru (a coluna `src` tem caminho absoluto
do scratch), `journal.jsonl` (paths/hashes/metadados), `plan.json` (raízes
absolutas), `apply.log`/stdout (a seção `quality` imprime `src` completo),
`report.html`/`report.csv`/`review.csv` e a pasta de trabalho. Se usar uma
cópia real, use nome neutro no scratch e mande só números — o repo é público:
nada de nome, data, lugar ou caminho de mídia do usuário. Rode o privacy grep
do template do PR nas linhas adicionadas antes de abrir o PR.

## 7. Cuidados (resumo dos pitfalls conferidos no código)

- **Fora da biblioteca**: nunca aponte `scan.py`/`apply.py` para a biblioteca
  real; só para o scratch. Não rode `--apply` fora das cópias.
- **Fontes recém-criadas**: `--min-age 0` (o default é 10m e marcaria os 4
  como `never/N3`); 1280x720 (SD usa CRF N−1); 6 s (> 4.5 s; clipe curto com
  still de mesmo stem vira N4b `never`).
- **O eixo "foto"**: `scan.py` só planeja vídeo (`VIDEO_EXT`); foto solta não
  gera item. Por isso os PNGs viram clipes AVI de 6 s; não coloque JPG de
  mesmo stem ao lado dos clipes.
- **Célula isolada**: cópia limpa de `src/` e `plan/` novos por célula; não
  reuse plan entre CPU e HW (`quality.csv` é reconstruído do journal por
  plano) e não reutilize a mesma cópia depois de `replace` (originais vão
  para backup).
- **Backend explícito e verificado**: `--hwaccel off` vs `nvenc` (Windows) /
  `videotoolbox` (macOS); nunca `auto`. Confira `encoder` no `quality.csv` e
  `warnings` no `journal.jsonl`; `libx264` ou `hwaccel_fallback` = célula
  inválida (driver/PATH), refaça.
- **Mesmo ferramental**: rode scan e apply com o mesmo `ffmpeg`/`ffprobe`
  (versão diferente recusa o plano como stale) e registre a versão antes.
  `--cache` em arquivo próprio da célula (no PowerShell evite `--cache ""`;
  use um caminho de cache no scratch).
- **Estável para medir**: `--jobs 1`, `--progress off`, mesma máquina e sem
  carga pesada paralela; o `wall_s` inclui o portão de qualidade full-frame
  (e o gate AVFoundation no macOS, se `swift` existir) — igual nos dois
  caminhos. Não passe `--quality-sample` (o default 0 é full-length).
- **quality.py**: não tem CLI; o portão é chamado pelo `apply.py` nos dois
  caminhos (policy `warn`), e `quality` no CSV é o veredito. `hwaccel.py` é
  diagnóstico/detecção (`python -I scripts/hwaccel.py ffmpeg compat`), não
  codifica; o smoke com `ffmpeg` é que prova o encoder.
- **`win-setup.ps1`**: `-VerifyOnly -Hwaccel` não baixa nem instala nada;
  sem `-VerifyOnly` baixa ferramentas portáteis. Ele nunca instala driver.
- **Limpeza**: tudo vive em `$workspace`/`$WORK`; apague a pasta ao terminar
  (só ela). Nada de CI com GPU: o CI segue CPU-only com mock.
- **Mudança de mapeamento**: só em PR próprio do dono, com o delta pareado de
  `quality.csv` (forma agregada), a tabela de `references/hwaccel.md` e o pin
  de `hwaccel_tests` atualizado; sem isso o mapeamento fica PROVISIONAL.

## 8. Validação deste kit

Executado no Linux (CPU, ffmpeg 7.1.5, Python 3.13) contra `origin/main`
c17a000: geração das 4 fontes sintéticas; `scan.py --out ... --min-age 0
--profile compat --crf 18 --hwaccel off` planejou `reencode 4` / `E1=4`;
`apply.py --apply --hwaccel off --progress off --jobs 1` terminou `done=4`
com `quality.csv` `encoder=libx264`; o script `extract_calib.py` gerou a
tabela acima; `python3 -I tests/check_repo.py` verde e privacy grep vazio nas
linhas adicionadas. As células de hardware (Windows nvenc, macOS
videotoolbox) não rodam neste host: são o trabalho do dono nas máquinas dele.
