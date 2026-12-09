# romualdoag-public-skills

[![tests](https://github.com/romualdoag/romualdoag-public-skills/actions/workflows/tests.yml/badge.svg)](https://github.com/romualdoag/romualdoag-public-skills/actions/workflows/tests.yml)

Skills públicas e portáveis para Claude Code, Codex, opencode, Hermes, Gemini
CLI e qualquer cliente compatível com
[Agent Skills](https://docs.claude.com/en/docs/agents-and-tools/agent-skills/overview)
(`SKILL.md`). Cada skill é um plugin independente: instale só o que precisar.

> English: a small, audit-friendly collection of portable Agent Skills (open `SKILL.md` format)
> for Claude Code, Codex, opencode, Hermes, Gemini CLI and any client with a skills folder.
> `./install.sh --agent <client>` or `--dir <path>`. One plugin per skill; no hooks or MCP servers.

## Skills

| Plugin | O que faz | Status |
|---|---|---|
| [media-repair](plugins/media-repair) | Diagnostica e repara vídeos, fotos e áudios que "parecem corrompidos" - localmente, com ffmpeg, untrunc, exiftool, PhotoRec e ddrescue | 0.1.0 - testes 17/17 |
| [media-organize](plugins/media-organize) | Renomeia e organiza fotos/vídeos pela data local de captura (`AAAA/AAAA-MM-DD_HHMMSS`, `_0001` só em colisão), mantém sidecars e Live Photos juntos, valida e recupera datas erradas | 0.1.0 - testes 46/46 |
| [media-convert](plugins/media-convert) | Planeja a padronização de vídeos (H.264/AAC em MP4; HEVC para HDR) sem perda visível nem de metadados - nesta versão só o plano somente leitura, com regra e motivo por arquivo | 0.1.0 - scan (C02) |
| [media-sensitive](plugins/media-sensitive) | Varredura local e somente-leitura que sinaliza fotos/vídeos com possível conteúdo sexual adulto para você revisar antes de compartilhar (dois modelos concordam para `sensivel`; relatório com miniaturas borradas; sem rede) | 0.1.0 (scan; apply/undo na S03) |

## Instalação

As skills seguem o formato aberto **Agent Skills** (`SKILL.md` +
`scripts/` + `references/`, ver [agentskills.io](https://agentskills.io)).
Cada skill é uma pasta autocontida; instalar = colocar essa pasta onde o
cliente procura skills. Os scripts só precisam de um shell, `python3` e as
ferramentas que a própria skill verifica.

### Instalador universal (recomendado)

```bash
git clone https://github.com/romualdoag/romualdoag-public-skills
cd romualdoag-public-skills
./install.sh                          # lista skills e clientes detectados
./install.sh --agent all              # instala em todos os clientes detectados
./install.sh --agent codex --skill media-repair
./install.sh --dir ~/caminho/skills   # qualquer outro cliente (ex.: Muse)
./install.sh --agent opencode --link  # symlink: `git pull` já atualiza
```
Não baixa nem executa nada: só copia (ou cria symlink de) pastas. Nunca
sobrescreve sem `--force`, e mesmo assim guarda a versão anterior em
`~/.local/share/romualdoag-public-skills/backups/` (fora da pasta de skills,
para o cliente não carregar duplicada). `--project` instala no projeto atual,
`--uninstall` remove, `--dry-run` mostra o que faria.

### Onde cada cliente procura

| Cliente | `--agent` | Pasta do usuário | Pasta do projeto |
|---|---|---|---|
| Claude Code | `claude` | `~/.claude/skills/` (ou via plugin, abaixo) | `.claude/skills/` |
| OpenAI Codex | `codex` | `~/.agents/skills/` (versões antigas: `~/.codex/skills/`) | `.agents/skills/` |
| opencode | `opencode` | `~/.config/opencode/skills/` (também lê `.claude/skills` e `.agents/skills`) | `.opencode/skills/` |
| Hermes Agent | `hermes` | `~/.hermes/skills/` (`$HERMES_HOME/skills`) | - |
| Gemini CLI | `gemini` | `~/.gemini/skills/` | `.gemini/skills/` |
| Outros que seguem `.agents` | `agents` | `~/.agents/skills/` | `.agents/skills/` |
| Qualquer outro (Muse, etc.) | `--dir PATH` | a pasta de skills do cliente | |

Reinicie o cliente depois de instalar. No Hermes, também dá para revisar antes
com `/skills inspect`.

### Claude Code como plugin

```
/plugin marketplace add romualdoag/romualdoag-public-skills
/plugin install media-repair@romualdoag-public-skills
```

### Outras opções

- **Manual:** `cp -R plugins/<plugin>/skills/<skill> <pasta-de-skills-do-cliente>/`
- **[`npx skills`](https://github.com/vercel-labs/skills)** (instalador da
  comunidade para dezenas de clientes): `npx skills add romualdoag/romualdoag-public-skills`.
  *Ainda não testado com este repositório*; executa código de terceiros do npm.

## Princípios de todas as skills deste repositório

- **Auditáveis em minutos:** Markdown + scripts pequenos, sem dependências ocultas.
- **Sem hooks e sem servidor MCP**, salvo indicação explícita no README da skill.
- **Nada instalado sem pedir:** cada skill verifica seus pré-requisitos e
  sugere o comando oficial de instalação, mas o agente pede autorização.
- **Local por padrão:** nenhum dado do usuário é enviado para serviços externos.
- **Não destrutivas por padrão:** qualquer ação que sobrescreva ou apague é
  opt-in, verificada e com backup.
- **Testadas:** cada plugin tem `tests/` executáveis e, quando possível, `proof/`
  com um caso real.

Skills de terceiros rodam com as suas permissões. Leia o `SKILL.md` e `scripts/`
antes de instalar e, se quiser, fixe um commit (`git checkout <sha>`).

## Adicionando uma nova skill

```
plugins/<nome>/
├── .claude-plugin/plugin.json
├── README.md
├── skills/<nome>/SKILL.md (+ scripts/, references/)
├── tests/
└── proof/            (opcional)
```
Depois adicione uma entrada em `.claude-plugin/marketplace.json` e uma linha
na tabela acima, e valide com `claude plugin validate plugins/<nome>`.
O `install.sh` encontra a nova skill sozinho. Para continuar portável, o
`SKILL.md` deve seguir só o padrão aberto (`name` = nome da pasta, `description`
até 1024 caracteres) e não depender de recursos de um cliente específico.

## Licença

MIT - ver [LICENSE](LICENSE).
