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
| [media-repair](plugins/media-repair) | Diagnostica e repara vídeos, fotos e áudios que "parecem corrompidos" - localmente, com ffmpeg, untrunc, exiftool, PhotoRec e ddrescue | 2.0.18 - núcleo estável |
| [media-dedup](plugins/media-dedup) | Encontra fotos/vídeos duplicados por conteúdo (bytes idênticos ou a mesma imagem reencodada/redimensionada), mantém uma cópia por regra explícita e move as demais para `_duplicados/` - nunca apaga, `related` só listado, com `undo` | 2.0.18 - núcleo estável |
| [media-organize](plugins/media-organize) | Renomeia e organiza fotos/vídeos pela data local de captura (`AAAA/AAAA-MM-DD_HHMMSS`, `_0001` só em colisão), mantém sidecars e Live Photos juntos, valida e recupera datas erradas | 2.0.18 - núcleo estável |
| [media-convert](plugins/media-convert) | Planeja a padronização de vídeos (H.264/AAC em MP4; HEVC para HDR) sem perda visível nem de metadados - plano somente leitura com regra e motivo por arquivo, depois `apply` (cópia verificada, nunca sobrescreve) e `undo` | 2.0.18 - núcleo estável |
| [media-sensitive](plugins/media-sensitive) | Varredura local e somente-leitura que sinaliza fotos/vídeos com possível conteúdo sexual adulto para você revisar antes de compartilhar (dois modelos concordam para `sensivel`; relatório com miniaturas borradas; sem rede) | 2.0.18 - estável |
| [media-consolidate](plugins/media-consolidate) | Junta várias pastas de fotos/vídeos (Takeout, exportações do Fotos, backups) numa biblioteca só, rodando reparo, dedup, organização, triagem sensível e conversão em ordem (sensitive -> declutter opcional -> convert, `--with-declutter`), com sua aprovação antes de cada etapa | 2.0.18 - estável |
| [media-declutter](plugins/media-declutter) | Varredura local (scan somente leitura) que lista candidatos a conteúdo de baixo valor (prints, gravações de tela e, em camadas futuras, conversas, cards/memes, anúncios e vídeos encaminhados) usando metadados, com passes opt-in locais de OCR (só ids de categoria, sem texto), de detecção de screenshot por píxels (somente `review`), de vídeos (`--video`, linhas só `review`/`forwarded video`, nunca `junk-candidate`) e de re-rank local keep/junk (`declutter_learn.py`/`--learn-model`, só ordenação); revisão agrupada, quarentena em `_declutter/` com undo e delete explícito só com token (nunca pré-selecionado); avaliação local opt-in (`declutter_eval.py`) e bakeoff opt-in de embeddings/texto (`declutter_bakeoff.py`, sem pesos no repo/CI); Live Photos nunca são analisadas nem listadas; relatórios só com contagens | 2.0.18 - estável |

**Status do lançamento:** o **2.0.18** adiciona ao **media-dedup** a classe de evidência **same-capture** (#675): stills com mesmo `ContentIdentifier` da Apple (MakerNotes/Keys), mesmo `DateTimeOriginal`(+offset) e mesmo modelo de câmera são candidatos confirmados pelo check perceptual existente (permitindo resize/rotação/formato; par same-ID visualmente diferente fica `related` e nunca acionável; órfão JPEG-em-`.heic` nunca é sinalizado); o keeper prefere maior resolução/formato original (HEIC real sobre cópia JPEG-em-`.heic`), a unidade Live do perdedor leva seu vídeo de movimento, findings no perdedor reportam extensão trocada (JPEG em `.heic`) com `googlePhotosOrigin` e motion byte-idêntico ao do keeper; hints/report sempre, `--merge-metadata` opt-in seguindo o #590; o decode HEIF seleciona o item primário/Tile Grid (HEIC multi-grupo iPhone 17), monta os tiles e aplica `irot`/orientação Exif; `summary.txt` ganha `same-capture low-res copies: N groups (M files, X GB)` e, se o ffprobe não expõe os itens HEIF, o decode falha fechado com `HEIC not decodable: N`; bibliotecas sem colisão de CID mantêm o plano/relatório byte-idênticos, com os sete plugins em 2.0.18. O **2.0.17** corrige o **media-convert** (#674) e o **media-organize** (#676): o convert passa a reutilizar a classificação de stderr do media-repair (helper compartilhado em `shared/medialib.py`, #571) no gate de full-decode do scan e no gate pós-encode do apply; ruído benigno do muxer `null` (dts não monotônico, entre outras classes #571) vira `decode_warnings` + flag informativa no item (visível em `report.html`/`review.csv`) e nunca R1, enquanto erros reais do decodificador continuam `repair-first`; planos de bibliotecas sem essas linhas ficam byte-idênticos, e um teste cross-skill prova convert e repair dando a mesma resposta broken/benign no mesmo fixture. No organize, `Keys:CreationDate` (com offset) vence `QuickTime:CreateDate`/Track quando a diferença passa de 2 min e não é offset inteiro/quarter-hour (conflito resolvido registrado no plano e em `summary.txt` como `date conflicts resolved: N (keys vs quicktime)`, nunca mais escolhendo o horário de re-encode por consenso), e fotos com o mesmo `title` do Takeout e datas EXIF diferentes ficam em unidades separadas, cada uma com sua própria data EXIF+JSON e flag de colisão (`title collisions split: N`). O **2.0.16** corrigiu o portão de paridade do **media-convert** (#671): a allowlist aceita somente o nome exato `XMP-x:XMPToolkit` (carimbo de versão do ExifTool que reserializou o pacote XMP, sem conteúdo do usuário; condição `always`), registra o valor antigo/novo no journal (`tags_allowed`) e o item converte com `done`; qualquer outro XMP (datas como `XMP-exif:DateTimeOriginal`/`XMP-xmp:CreateDate`, descrição, título) continua comparado e uma mudança rejeita o item, com guard test que só admite esse nome exato (nunca `XMP*`), com os sete plugins em 2.0.16. O **2.0.15** corrigiu o forecast de crescimento do **media-convert** (#670): os fatores passam a ser indexados por (codec de origem, perfil de destino), `--profile hevc` de fontes VP9/AV1 mostra um forecast HEVC próprio (calibrado em amostras sintéticas de 5 s, com metodologia e faixas em `references/quality.md`), e `summary.txt`/`report.html`/dry-run sugerem `--profile hevc` (linha `tip: --profile hevc (Apple-native) forecasts ~X.Xx, ~N rejections`, com o trade-off de menor universalidade fora de Apple/dispositivos antigos) quando o risco de rejeição do perfil `compat` é alto (>20%) e o HEVC reduz; o default continua `compat`; `media-consolidate`/`space_plan.py` usam o forecast por perfil e exibem o tip, com os sete plugins em 2.0.15. O **2.0.14** adicionou a nova ordem do **media-consolidate** (#667: `organize -> sensitive -> declutter (opcional) -> convert`, convert por último para não codificar nem copiar em backup o que sensitive/declutter tiraram, marcador `.nsfw` preservado no alvo e no backup, undo reverso `convert -> declutter -> sensitive -> organize -> dedup -> repair` e estado antigo recusado) e a detecção/recuperação de datas padrão de reset de **GoPro** no **media-organize** (#668: dias default e os 7 dias seguintes para GoPro vão para `_revisar/`, clusters de sessão, `recover_dates.py` com janela de viagem/fotos de referência propondo dia e offset por cluster com confiança separada e overrides persistentes em XMP sem reverter no rescan), com os sete plugins em 2.0.14. O **2.0.13** adicionou ao **media-declutter** o passe opt-in de vídeos (`--video`, #641: uma passada local de ffmpeg por vídeo candidato, OCR local opcional só em clipes não resolvidos, duas famílias independentes, só linhas `review`/`forwarded video`, nunca `junk-candidate`) e o re-rank local keep/junk (`declutter_learn.py`/`--learn-model`, #643: modelo logístico stdlib privado, labels locais keep/junk, só ordenação, nunca limpa nem propaga rótulo), com `shared/learn_core.py` extraído do media-sensitive (saída byte-idêntica, P9), com os sete plugins em 2.0.13. O **2.0.12** adiciona revisão agrupada e apply/undo no **media-declutter** (#638: quarentena padrão em `_declutter/`, delete explícito com token, listas de skip irmãs) e o estágio **declutter opcional** no media-consolidate (#642: `--with-declutter`, depois de sensitive, desligado por padrão), com os sete plugins em 2.0.12. O **2.0.11** adicionou a lista compartilhada de pastas de sistema/lixeira/snapshot (`#recycle`, `@Recycle`, `#snapshot`, `@Recently-Snapshot`, `$RECYCLE.BIN`, `System Volume Information`, `lost+found`), aplicada por todos os scans e pelo consolidate e recusada como keeper no apply do dedup (#646), e fez o social-stamp pedir `Android*`/`Encoder`/`MajorBrand` só no `social_scan.py` com `AndroidMake`/`AndroidModel` em `no_camera_tags` (#634). O **2.0.10** adicionou ao `media-declutter` os passes opt-in locais de OCR (#637, Tesseract local, categorias em memória e só ids persistidos) e de sonda de píxels para prints sem marcador (#639, ffmpeg 160x320, linhas `review` apenas, tamanhos de tela aprendidos de marcadores). O **2.0.9** adicionou ao **media-declutter** a avaliação local opt-in (`declutter_eval.py`: amostragem com seed uniforme/targeted, rótulos keep/junk via review_ui, taxa de falso positivo em keepers recebidos de mensageiro, intervalos de Wilson, split treino/teste por near-duplicate, resumo só com contagens) e o bakeoff opt-in de embeddings/texto (`declutter_bakeoff.py`: CLIP ViT-B/32 int8, SigLIP2 base int8 e PP-OCRv5 mobile det pinados, vetores de texto pré-computados, pad-to-square, comparação cues/zero-shot/zero-shot+texto, download só com consentimento, sem pesos no repo/CI, decisão atual no-go), mantendo o scan v1 somente leitura por metadados. O **2.0.8** adicionou os classificadores graduados Freepik (MIT) e LukeJacob2023 (Apache-2.0) como passes extras opt-in no `review` do media-sensitive (#626), com export ONNX local reproduzível e consentido a partir dos safetensors pinados (`export_graded_models.py`, hashes do fonte e do ONNX fixados e verificados), decisão registrada em `references/model-bakeoff.md` (qualidade/encolhimento do `unsure` pendente de rótulos do dono). O **2.0.7** corrige o cache compartilhado no Windows (`st_ctime_ns` é horário de criação; a identidade passa a usar o NTFS ChangeTime e um banco SQLite travado degrada para sem-cache em vez de abortar a varredura, #649) e o `undo` offline de media-organize/media-repair (alvo ou raiz ausente mantém o registro armado e sai não-zero; registros pendentes guardam SHA-256 e arquivo estranho no alvo fica intocado, #654). O **2.0.6** adiciona o plugin **media-declutter** (varredura somente leitura por metadados) e mantém os modelos OwenElliott s/xs/m e Falconsai int8/fp32 como passes extras opt-in no `review` do media-sensitive (#624/#625), com mapeamento NSFL/NSFW→sensitive, correção da normalização embutida do ONNX, concordância cross-tab entre passes, licença da conversão Falconsai documentada (experimental) e recusa honesta de int8 em GPU (fp32 obrigatório), mais as correções de segurança de caminho/rename no `medialib` compartilhado (#647/#648): `no_replace_rename` preserva `dst` se `unlink(src)` remove e lança, sem fallback `os.rename` simples no POSIX (ENOTSUP fail-closed), erros Windows 1/50 no fallback de dedup/sensitive/repair, e `path_inside` compara identidade de diretório (UNC/hostname/IP vs local, fail-closed) mantendo `--reference` protegido contra alias, mantendo o portão de bump de versão sobre o lançamento **2.0.0** (tag `v2.0.0`), com as sete skills na mesma versão. O histórico está no [CHANGELOG.md](CHANGELOG.md).

## Plataformas suportadas

As skills do núcleo (`media-repair`, `media-dedup`, `media-organize`,
`media-convert`) rodam em **macOS**, **Linux** e **Windows nativo** (PowerShell,
sem Git Bash/WSL para os scripts Python):

| Plugin | macOS | Linux | Windows nativo |
|---|---|---|---|
| media-repair | sim | sim | sim (`py -I`; ferramentas via `winget` ou site oficial) |
| media-dedup | sim | sim | sim (`py -I`; Python, ffmpeg/ffprobe e exiftool no PATH) |
| media-organize | sim | sim | sim (`QUICKSTART-WINDOWS.md` + `win-setup.ps1`, sem admin) |
| media-convert | sim | sim | sim (`win-setup.ps1`; GPU é opcional) |
| media-sensitive | sim | sim | sim (`QUICKSTART-WINDOWS.md` + `win-setup.ps1`) |
| media-consolidate | sim | sim | WSL (os estágios Python rodam nativos, mas o doctor combinado precisa de bash) |
| media-declutter | sim | sim | sim (`py -I`; Python e exiftool no PATH; `--pixels` opcional precisa de ffmpeg) |

- No Windows nativo use o Python oficial (`py`) e `py -I` (não `python3`); caminhos
  com espaço vão entre aspas e os separadores são `\`.
- `install.sh` e `check_prereqs.sh` são scripts bash: no Windows nativo copie
  `plugins/<plugin>/skills/<skill>/` manualmente ou rode o instalador no WSL/Git
  Bash. Os guias `QUICKSTART-WINDOWS.md` (media-organize, media-sensitive) e o
  `win-setup.ps1` (media-organize, media-convert, media-sensitive) baixam
  ferramentas portáteis com SHA-256 conferido, sem administrador.
- No media-repair, opcionais como `untrunc`, `jpeginfo`, `pngcheck` e `ddrescue`
  podem exigir WSL ou compilação manual no Windows; o fluxo principal roda nativo.
- Recursos exclusivos de macOS (`media-repair --apple`, portão AVFoundation do
  `media-convert`) aparecem como pulados (`skipped`) nas outras plataformas.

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
./install.sh --dir ~/caminho/skills   # qualquer outro cliente; --dir é o ÚNICO destino (Muse: unverified - ask user)
./install.sh --agent claude --dry-run # mostra tudo com prefixo [dry-run], sem escrever nada
./install.sh --agent opencode --link  # symlink: `git pull` já atualiza
```
Não baixa nem executa nada: só copia (ou cria symlink de) pastas. Nunca
sobrescreve sem `--force`, e mesmo assim guarda a versão anterior em
`~/.local/share/romualdoag-public-skills/backups/` (fora da pasta de skills,
para o cliente não carregar duplicada). `--project` instala no projeto atual,
`--uninstall` **move** a cópia instalada para a mesma pasta de backup (nada é
apagado; para descartar de vez, apague você mesmo essa pasta de backup).
`--dry-run` mostra o que faria, com prefixo `[dry-run]`, sem escrever nada.
`--agent X --dir D` instala **só** em `D` (o agente só é validado). Skill
inexistente em `--skill` termina com erro (código 2). Pastas `--dir` são
normalizadas (`/x`, `/x/` e `/x/./` são a mesma). Cada backup vai para uma
pasta própria (data, hora e PID, com sufixo numérico se preciso), então nunca
se sobrescrevem.

### Onde cada cliente procura

Verificado em 2026-12-09, exceto Cursor e VS Code Copilot (a conferir na
documentação do cliente): as demais linhas foram conferidas na documentação oficial
(links na coluna "Fonte") e com `install.sh` (dry-run + instalação real em pasta
temporária, com `HOME` apontando para uma pasta temporária). Nada disso foi
instalado na sua pasta real.

| Cliente | `--agent` | Pasta do usuário (instalador) | Fonte oficial | Comando de verificação | Resultado |
|---|---|---|---|---|---|
| Claude Code | `claude` | `~/.claude/skills/` | [code.claude.com/docs/en/skills](https://code.claude.com/docs/en/skills) | `T=$(mktemp -d) && HOME=$T ./install.sh --agent claude && find $T -name SKILL.md` | verificado: 6 SKILL.md |
| OpenAI Codex | `codex` | `~/.agents/skills/` | [learn.chatgpt.com/docs/build-skills](https://learn.chatgpt.com/docs/build-skills) | `T=$(mktemp -d) && HOME=$T ./install.sh --agent codex && find $T -name SKILL.md` | verificado: 6 SKILL.md |
| opencode | `opencode` | `~/.config/opencode/skills/` | [opencode.ai/docs/skills](https://opencode.ai/docs/skills) | `T=$(mktemp -d) && env -u XDG_CONFIG_HOME HOME=$T ./install.sh --agent opencode && find $T -name SKILL.md` | verificado: 6 SKILL.md |
| Hermes Agent | `hermes` | `~/.hermes/skills/` | [hermesagent.com/docs/user-guide/features/skills](https://hermesagent.com/docs/user-guide/features/skills) | `T=$(mktemp -d) && env -u HERMES_HOME HOME=$T ./install.sh --agent hermes && find $T -name SKILL.md` | verificado: 6 SKILL.md; `$HERMES_HOME` unverified |
| Gemini CLI (cópia verificada; carga pelo cliente unverified até X02) | `gemini` | `~/.gemini/skills/` | [geminicli.com/docs/cli/skills](https://geminicli.com/docs/cli/skills/) | `T=$(mktemp -d) && HOME=$T ./install.sh --agent gemini && find $T -name SKILL.md` | verificado: 6 SKILL.md |
| Alias `.agents` (Codex, opencode, outros) | `agents` | `~/.agents/skills/` | [Codex](https://learn.chatgpt.com/docs/build-skills) e [opencode](https://opencode.ai/docs/skills) | `T=$(mktemp -d) && HOME=$T ./install.sh --agent agents && find $T -name SKILL.md` | verificado: 6 SKILL.md |
| Muse | `--dir PATH` | desconhecido | nenhuma fonte oficial encontrada | - | unverified - ask user |
| Cursor | `--dir PATH` | `~/.cursor/skills/` (projeto: `.cursor/skills/`) | a conferir na documentação do cliente | `./install.sh --dir ~/.cursor/skills --dry-run` | só `--dir`; carga pelo cliente não testada |
| VS Code Copilot | `--dir PATH` | `~/.copilot/skills/` (projeto: `.github/skills/`) | a conferir na documentação do cliente | `./install.sh --dir ~/.copilot/skills --dry-run` | só `--dir`; carga pelo cliente não testada |
| Qualquer outro cliente | `--dir PATH` | a pasta de skills do cliente | - | `./install.sh --dir "$(mktemp -d)"` | instalador copia; cliente não testado |

Pastas de projeto (`--project`) só valem onde a fonte oficial confirma:
Claude Code `.claude/skills/`, Codex `.agents/skills/`, opencode `.opencode/skills/`,
Gemini `.gemini/skills/`, Hermes `.hermes/skills/` (o Hermes só a lê depois de
`hermes skills trust`; o instalador não faz isso por você).

Codex e `agents` usam a **mesma** pasta (`~/.agents/skills/`), então
`--agent all` instala uma vez só; o caminho legado `~/.codex/skills/` não é usado.

Reinicie o cliente depois de instalar.

Não verificado: o caminho legado `~/.codex/skills/` (a documentação do Codex não o
cita) e a variável `$HERMES_HOME` (a página consultada não a menciona).

### Claude Code como plugin

```
/plugin marketplace add romualdoag/romualdoag-public-skills
/plugin install media-repair --marketplace romualdoag/romualdoag-public-skills
```

### Outras opções

- **Manual:** `cp -R plugins/<plugin>/skills/<skill> <pasta-de-skills-do-cliente>/`. Atenção: se a pasta
  da skill já existir, o `cp -R` mescla/aninha em silêncio e mistura versões; prefira `./install.sh --force`
  (guarda a cópia antiga em backup).
- **[`npx skills`](https://github.com/vercel-labs/skills)** (instalador da
  comunidade para dezenas de clientes): `npx skills add romualdoag/romualdoag-public-skills`.
  *unverified: não executado nem testado com este repositório (continua assim até um teste funcional, card X02)*; executa código de terceiros do npm.

## Como atualizar

Atualize o repositório e rode o instalador com `--force`: a versão anterior vai
para `~/.local/share/romualdoag-public-skills/backups/` antes da troca (nada é
apagado; para descartar de vez, apague essa pasta você mesmo).

```bash
git pull
./install.sh --agent <cliente> --skill <skill> --force   # uma skill
./install.sh --agent all --force                         # todas, nos clientes detectados
```

Se instalou com `--link` (symlink), o `git pull` já atualiza a cópia — não é
preciso rodar `--force`.

No **Claude Code** (plugins), abra `/plugin` e atualize o marketplace e o plugin
(ou use a CLI: `claude plugin marketplace update romualdoag-public-skills`
e `claude plugin update <plugin>@romualdoag-public-skills`). Reinicie o cliente
depois de atualizar. O Claude Code só troca os arquivos instalados quando o
número da versão do plugin muda.

## Versionamento e cache de plugins

Arquivos **instalados** de um plugin (`plugins/<nome>/skills/**`,
`plugins/<nome>/.claude-plugin/**`, `README.md`, `LICENSE`,
`QUICKSTART-WINDOWS.md`) só chegam a quem já tem o plugin instalado quando a
versão muda: no Claude Code, `installed_plugins.json` e o cache
`cache/<marketplace>/<plugin>/<versão>/` são atualizados pelo número da versão.
Por isso, todo PR que altera um arquivo instalado precisa aumentar a versão dos
seis plugins (eles compartilham uma versão de lançamento) em
`plugin.json`, `marketplace.json`, `SKILL.md` (`metadata.version`), constantes
`VERSION` dos scripts quando existirem, linha de status do README e
`CHANGELOG.md`. Arquivos internos (`DEVLOG.md`, `SPEC.md`, `tests/**`,
`evals/**`, `fixture/**`) não exigem bump.

`python3 -I tests/check_repo.py` compara o PR com a base git (merge-base com
`REPO_VERSION_BASE`, `GITHUB_BASE_REF` ou `origin/main`/`main`) e falha se um
arquivo instalado mudou sem bump; sem git ou sem base resolvível ele imprime
`SKIP: version bump check: ...` (use `REPO_VERSION_BASE=<ref> python3 -I
tests/check_repo.py` para forçar uma base local/CI). A 2.0.0 é a linha de base
do lançamento anterior; a 2.0.1 é o primeiro bump verificado por essa regra.
Para atualizar um plugin já instalado depois do merge, use os comandos de
["Como atualizar"](#como-atualizar) acima (no Claude Code, `claude plugin
marketplace update ...` + `claude plugin update ...` e reinicie o cliente).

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
Depois adicione uma entrada em `.claude-plugin/marketplace.json` (com a mesma
`version` do `plugin.json` e do `metadata.version` do `SKILL.md`) e uma linha
na tabela acima, e valide com `claude plugin validate plugins/<nome>`. O
`plugin.json` precisa de `author` (handle público do GitHub, sem e-mail); se o
plugin for submetido ao diretório, inclua um PNG quadrado 512–2048 px em
`.claude-plugin/icon.png` (sintético, sem dados pessoais). O `install.sh`
encontra a nova skill sozinho. Para continuar portável, o `SKILL.md` deve seguir
só o padrão aberto (`name` = nome da pasta, `description` até 1024 caracteres) e
não depender de recursos de um cliente específico.

## Licença

MIT - ver [LICENSE](LICENSE).
