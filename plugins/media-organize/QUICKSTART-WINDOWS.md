# QUICKSTART-Windows (nativo, sem Git Bash/WSL/admin)

Só Python oficial + ferramentas portáteis (deszipar, sem instalar).

## 1. Requisitos

- Python de https://www.python.org/downloads/ (marque **Add python.exe to PATH**).
  Confere no PowerShell: `py -c "import sys; print(sys.version)"` (precisa 3.9+).
- Este plugin (pasta `skills/media-organize/scripts/` com `scan.py` e `win-setup.ps1`).

## 2. Uma vez por máquina

No PowerShell, dentro da pasta `scripts/` do skill:

```powershell
powershell -ExecutionPolicy Bypass -File .\win-setup.ps1
$env:PATH = "$env:LOCALAPPDATA\media-tools\bin;" + $env:PATH
powershell -ExecutionPolicy Bypass -File .\win-setup.ps1 -VerifyOnly
```

O script baixa exiftool + ffmpeg portáteis (só deszipa em
`%LOCALAPPDATA%\media-tools\bin`, sem admin), instala `tzdata` via pip
(global, sem `--user`: o `py -I` ignora o user site-packages) e confere que
tudo roda. Para valer depois de reiniciar, ponha essa
pasta no PATH do usuário uma vez (Configurações > variáveis de ambiente).
Se instalar por `winget`, abra um terminal novo ou rode a linha `export PATH=...`
que o `check_prereqs.sh` imprime no doctor (a sessão atual do Git Bash não
herda o PATH que o winget grava no registro).

## 3. Organizar (sempre leitura antes: planejar → revisar → aplicar)

```powershell
py -I scripts\scan.py FOTOS --dest ORGANIZADAS --out PLANO --tz America/Sao_Paulo
```

- Use `py -I` (não `python3`, que não existe no Windows).
- Caminhos com espaço vão entre aspas: `"D:\Minhas fotos"`.
- Biblioteca num drive e plano noutro (ex. `D:\Fotos`, `C:\Plano`): funciona.
- Arquivos novos (ainda sincronizando) são pulados; rode de novo depois.
- O `check_prereqs.sh`/`run.sh` do repo exigem bash — no Windows nativo pule o
  doctor e use o `-VerifyOnly` acima.
- `apply.py --mode copy` (padrão) só copia; `--mode move` move de verdade.
  Só existem esses dois modos (sem symlink: o `apply.py` recusa qualquer
  outro modo).

## Problemas comuns

| Erro | Causa e conserto |
|---|---|
| `exiftool not found` | pasta do passo 2 fora do PATH; rode o `$env:PATH = ...` de novo |
| `ZoneInfoNotFoundError` / tzdata | rode o `win-setup.ps1` sem `-VerifyOnly` (instala `tzdata`) |
| travou em `proceed?` / `bash` | você chamou um `.sh` — no Windows nativo use só `py` + o `.ps1` |

## 4. iCloud Photos (pasta `Pictures\iCloud Photos\Photos`)

```powershell
py -I scripts\scan.py "$env:USERPROFILE\Pictures\iCloud Photos\Photos" --dest D:\Organizadas --out C:\Plano --tz America/Sao_Paulo
```

A pasta é plana (originais `IMG_*`, pares Live `.MOV`, `.AAE`,
`IMG_E*`); placeholders ainda não baixados seguram a unidade inteira —
rode de novo depois que o iCloud terminar. Regras de pareamento e
re-importação: `skills/media-organize/references/icloud-windows.md`.

Mais detalhes do fluxo (revisar, aplicar, desfazer): `skills/media-organize/SKILL.md`.
