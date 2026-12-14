# media-repair - skill para reparar mídia "corrompida"

Uma [Agent Skill](https://docs.claude.com/en/docs/agents-and-tools/agent-skills/overview)
para Claude Code (e outros agentes compatíveis com `SKILL.md`) que **diagnostica
antes de reparar** vídeos, fotos e áudios que parecem corrompidos - tudo local,
com ferramentas open source consagradas, sem nunca alterar o original.

> English: a local-only, audit-friendly skill that triages "corrupted" media with
> ffprobe/ffmpeg (+ untrunc, exiftool, PhotoRec, ddrescue), picks a playbook by
> verdict, writes repairs to new files and verifies the result. See `skills/media-repair/SKILL.md`.

## Por que existe

Uma [pesquisa](#contexto) em dez/2026 não encontrou nenhuma skill ou servidor MCP
de reparo de mídia que fosse ao mesmo tempo popular, mantido e auditável. E
muitos arquivos "corrompidos" não estão corrompidos: o
[caso de prova](proof/README.md) deste repositório era um VP9 dentro de MP4 que
o QuickTime/Fotos não abre - convertido sem perder nenhum quadro.

## O que faz

```
check_prereqs.sh  ->  cópia segura + hash  ->  diagnose.py  ->  VERDICT  ->  playbook  ->  diagnose.py (OK?)  ->  relatório  ->  [opcional] substituir o original
```

**Entrega:** por padrão a correção é um arquivo novo (`*_fixed.*`) e o original
fica intacto. Se você pedir, a skill **sobrescreve o arquivo problemático**
com `replace_original.py`, que só age se a correção passar de novo no
diagnóstico (`VERDICT: OK`) e o original ainda tiver o mesmo hash. Antes de
trocar, guarda um backup verificado em `media-repair-backup/`, ao lado do
original (dispensável com `--no-backup`), e faz a troca de forma atômica,
mantendo o mesmo nome (e a data, com `--keep-mtime`).

**Lote:** `scripts/scan.py PASTA/ --out plano/` diagnostica a pasta inteira de
uma vez (`diagnose.jsonl` resumível + `summary.txt` + `repair-list.csv`), com
`--fast`, progresso/ETA, cache e pulo de placeholders do iCloud - ver a
seção 2b do `SKILL.md`.

| Veredito | Causa | Reparo |
|---|---|---|
| `OK` | arquivo sadio | extensão errada, app sem suporte, placeholder do iCloud |
| `INCOMPATIBLE_CODEC` | VP9/AV1/HEVC/Opus/MKV num player que não suporta | converter só o stream incompatível |
| `MISSING_INDEX` | gravação interrompida (MP4/MOV sem `moov`) | `untrunc` + vídeo de referência do mesmo aparelho |
| `TRUNCATED` | download/cópia incompleta | remux do que existe |
| `DECODE_ERRORS` | bit rot, setores ruins | remux tolerante -> re-encode |
| `BAD_HEADER` | cabeçalho WAV / CRC PNG errados | reescrever cabeçalho / recalcular CRC |
| `ZEROED` | arquivo só com zeros | recuperar do cartão/disco (ddrescue + PhotoRec) |
| `NOT_MEDIA` | assinatura desconhecida | inspeção manual / carving |

## Pré-requisitos

`bash plugins/media-repair/skills/media-repair/scripts/check_prereqs.sh` verifica tudo, mostra a
versão instalada e, para o que faltar, o comando de instalação da sua
plataforma (Homebrew, apt, dnf, pacman, winget). **Ele nunca instala nada**; a
skill instrui o agente a mostrar o comando e pedir sua autorização.

| Ferramenta | Nível | macOS |
|---|---|---|
| python3, ffmpeg/ffprobe | obrigatório | `brew install python ffmpeg` |
| libx264 (encoder H.264 do ffmpeg) | obrigatório | `brew install ffmpeg` |
| exiftool | recomendado | `brew install exiftool` |
| mediainfo, jpeginfo, pngcheck | opcional | `brew install media-info jpeginfo pngcheck` |
| heic-decode (capacidade do ffmpeg) | opcional | `brew install ffmpeg` |
| untrunc | opcional (MP4 sem índice) | compilar do código-fonte - ver [prerequisites.md](skills/media-repair/references/prerequisites.md) |
| photorec/testdisk, ddrescue | opcional (cartões/discos) | `brew install testdisk ddrescue` |
| swift | opcional (`--apple`) | `xcode-select --install` |

Tabela completa (Linux/Windows, fontes oficiais, para que serve cada um):
[references/prerequisites.md](skills/media-repair/references/prerequisites.md).

## Instalação

Funciona em qualquer cliente compatível com Agent Skills (Claude Code, Codex,
opencode, Hermes, Gemini CLI...). Use o instalador na raiz do repositório:

```bash
git clone https://github.com/romualdoag/romualdoag-public-skills
cd romualdoag-public-skills && ./install.sh --agent all --skill media-repair
```
ou, no Claude Code, como plugin:
```
/plugin marketplace add romualdoag/romualdoag-public-skills
/plugin install media-repair --marketplace romualdoag/romualdoag-public-skills
```
Detalhes por cliente: [README principal](../../README.md#instalação).

Depois é só pedir: *"esse vídeo não abre no meu Mac, consegue consertar?"*

## Segurança

Skills de terceiros rodam com as suas permissões - estudos de 2026 encontraram
centenas de skills maliciosas em marketplaces. Este repositório foi feito para
ser auditado em minutos:

- **Sem hooks, sem servidor MCP, sem dependências de rede.** Só Markdown e
  scripts pequenos (`diagnose.py`, `scan.py`, `png_fix_crc.py`,
  `replace_original.py`, `medialib.py` - Python stdlib; `check_prereqs.sh`;
  `apple_playable.swift`; `requirements.tsv`).
- Scripts são **somente leitura** sobre a entrada. `png_fix_crc.py` só cria
  arquivo novo. `replace_original.py` é o único que sobrescreve, e só com
  pedido explícito, verificação, hash conferido e backup.
- Nada é enviado para a internet; a skill proíbe usar serviços de "reparo online".
- Nada é instalado sem pedir. Fontes de instalação: gerenciador de pacotes do
  sistema ou site oficial do projeto.
- Leia antes de instalar: `skills/media-repair/SKILL.md` e `scripts/`.
  Prefira fixar um commit (`git checkout <sha>`).

## Testes

```bash
python3 -I plugins/media-repair/tests/run_tests.py
```
Gera 11 amostras danificadas sinteticamente com ffmpeg, confere o veredito e
aplica o reparo do playbook, esperando `OK` no final. Também testa as travas
da substituição (hash errado, correção não verificada, simulação, backup,
`--no-backup`, arquivos temporários). Também cobre o lote (`scan.py`: resumo,
retomada após kill/Ctrl+C, troca de flags, cache compartilhado, pulos de
placeholder/`min-age`), a paridade do `--fast`, a rejeição de opções
desconhecidas (`diagnose.py`, `check_prereqs.sh`), a triagem de áudios
(`mp3`/`wav`/`flac`/`m4a`/`ogg`) no lote, a normalização de endereços do
journal, as travas da Photos library e o console Windows nativo.
`UNTRUNC=/caminho/untrunc` habilita o caso de gravação interrompida. Nenhuma mídia pessoal
é usada nem versionada (`.gitignore` bloqueia arquivos de mídia).

## Limitações

- Bytes que não existem não voltam: truncamento e zeros só se resolvem com
  outra cópia ou recuperação do dispositivo original.
- `MISSING_INDEX` depende do untrunc e de um vídeo de referência compatível.
- PhotoRec é interativo; a skill orienta o usuário a executá-lo.
- `--apple` só funciona no macOS com as Command Line Tools.

## Contexto

Criado a partir de uma pesquisa sobre skills/MCPs de reparo de mídia
(dez/2026): a única skill dedicada encontrada tinha 8 instalações; as skills
de ffmpeg populares não cobrem índice ausente, cartões ou imagens; e não
havia nenhum MCP que reparasse mídia de fato.

## Licença

MIT - ver [LICENSE](LICENSE). As ferramentas externas têm licenças próprias
(FFmpeg LGPL/GPL, untrunc GPL-2.0, TestDisk/PhotoRec GPL, ddrescue GPL, ExifTool Perl/Artistic).
