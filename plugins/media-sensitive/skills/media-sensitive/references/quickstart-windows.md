# QUICKSTART-Windows (nativo, sem Git Bash/WSL/admin)

Só Python oficial + pip + downloads verificados por SHA-256. Nada de bash.

## 1. Requisitos

- Python de https://www.python.org/downloads/ (marque **Add python.exe to PATH**).
  Confere no PowerShell: `py -c "import sys; print(sys.version)"` (precisa 3.9–3.14;
  3.15+ não tem wheel de onnxruntime).
- ffmpeg + exiftool no PATH (o scan decodifica e lê metadados com eles):
  rode o `win-setup.ps1` do media-organize, ou
  `winget install -e --id Gyan.FFmpeg` + `winget install -e --id OliverBetz.ExifTool`.
  Depois de `winget install`, abra um terminal novo ou rode a linha `export PATH=...`
  que o `check_prereqs.sh` imprime no doctor (o Git Bash da sessão atual não
  herda o PATH que o winget grava no registro).
- Este skill (pasta `../scripts/` com `win-setup.ps1`, `fetch_models.py`, `scan.py`).

## 2. Uma vez por máquina (pacotes Python, ~1 min)

No PowerShell, dentro da pasta `../scripts/` do skill:

> **Pergunte antes de provisionar:** rode primeiro `win-setup.ps1 -VerifyOnly`
> (só confere, não instala nada). Só rode a forma provisionadora
> `win-setup.ps1` (sem `-VerifyOnly`) depois de perguntar ao usuário e obter
> um sim explícito: ela baixa ferramentas portáteis e instala globalmente os
> pacotes Python com pin (`numpy` e `onnxruntime` por Python, `tzdata`).

```powershell
powershell -ExecutionPolicy Bypass -File .\win-setup.ps1 -VerifyOnly
# somente depois da pergunta explícita e de um sim do usuário (provisiona; baixa ferramentas portáteis + pacotes Python globais):
powershell -ExecutionPolicy Bypass -File .\win-setup.ps1
```

O script provisiona **todo** interpretador utilizável: `python` primeiro e o
alvo do lançador `py` quando for outro binário. Atenção: `py` escolhe o Python
**mais novo** da máquina — se `py --version` mostrar 3.15+, troque `py` pelo
3.9–3.14 nos comandos abaixo (`py -3.12`, `python`...), pois 3.15+ não tem
wheel de onnxruntime.

Instala globalmente (sem `--user`: o skill roda como `py -I`, e o modo
isolado ignora site-packages de usuário) os pins por Python: `numpy`
(3.9: 2.0.2; 3.10: 2.2.6; 3.11: 2.4.6; 3.12–3.14: 2.5.5), `onnxruntime`
(3.9: 1.19.2; 3.10: 1.23.2; 3.11–3.14: 1.32.0) e `tzdata` 2026.6 (o Windows
não tem banco de fusos do sistema e o scan resolve `--tz` por ele)
e confere que `ffmpeg`/`exiftool` rodam. Sem bash, sem WSL, sem admin.

## 3. Modelos (seção sensitive: download único, ~100 MB, com consentimento)

Os pesos **nunca** vêm no repo: `fetch_models.py` (só stdlib, roda no `py`
puro) baixa o detector NudeNet 320n (12 MB, licença AGPL-3.0 / upstream
incerto) + o second-opinion AdamCodd ViT int8 (88 MB, Apache-2.0) e verifica
o SHA-256 de cada arquivo — divergência apaga e recusa. É o ÚNICO passo com
rede. Primeiro ele mostra tamanhos e licenças e pergunta; `--yes` só depois
que você concordou:

```powershell
py -I scripts\fetch_models.py --list
py -I scripts\fetch_models.py --yes
py -I scripts\fetch_models.py --verify
```

Atalho (equivale aos dois comandos acima; passar `-WithModels` É o
consentimento — tamanhos e licenças aparecem no log):

```powershell
powershell -ExecutionPolicy Bypass -File .\win-setup.ps1 -WithModels
```

Detalhes do fluxo (consentimento, verificação, `--offline`): `../SKILL.md`
passos 1–2 e `../scripts/models.json`. Destino padrão:
`%LOCALAPPDATA%\media-sensitive\models` (ou `$XDG_CACHE_HOME` se definido).

## 4. Scan real com os modelos (prova de fumaça)

```powershell
py -I scripts\scan.py FOTOS --out PLANO --min-age 0
```

- Use `py -I` (não `python3`, que não existe no Windows).
- Caminhos com espaço vão entre aspas: `"D:\Minhas fotos"`.
- Biblioteca num drive e plano noutro (ex. `D:\Fotos`, `C:\Plano`): funciona.
- Sem os modelos o scan para e imprime o conserto (nunca chuta).
- O scan nunca usa a rede (não há flag `--offline` no `scan.py`; `--offline` e
  `--verify` são do `fetch_models.py`, passo 3).
- Live Photos e HEIC nunca são analisados (regra do usuário, automática).

## 5. Depois: revisar → aplicar → desfazer

Igual às outras plataformas (`../SKILL.md` passos 4–9): abra `report.html`
miniaturas borradas), edite `review.csv` se precisar, rode
`apply.py --disposition ...` primeiro sem `--apply` (dry run), depois com
`--apply`; `undo.py` desfaz. Purge só com `--yes --confirm TOKEN`.

## Problemas comuns

| Erro | Causa e conserto |
|---|---|
| `numpy/onnxruntime missing` | rode o passo 2 sem `-VerifyOnly` (instala global, não `--user`) |
| `NOT READY` / `SHA-256 mismatch` | rode o passo 3; mismatch apaga o arquivo e tenta de novo |
| `exiftool/ffmpeg not on PATH` | passo 1: pasta das ferramentas fora do PATH |
| `proceed?` / `bash` | você chamou um `.sh` — no Windows nativo use só `py` + o `.ps1` |
| Python 3.15+ | sem wheel de onnxruntime; instale o Python 3.12/3.13 |

Limites (falsos positivos em arte/praia/bebês, misses em desenhos e eventos
curtos em vídeos longos): `ethics-limits.md` antes do primeiro scan.
