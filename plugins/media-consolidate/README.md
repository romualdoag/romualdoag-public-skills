# media-consolidate - juntar várias pastas de fotos/vídeos numa biblioteca só

Skill portável (Agent Skills / `SKILL.md`) que consolida várias pastas
(Google Takeout, exportações do Fotos da Apple, backups antigos, celular) numa
única biblioteca `DESTINO/AAAA/AAAA-MM-DD_HHMMSS.ext`, rodando as skills irmãs
numa ordem fixa com uma parada para você aprovar antes de cada etapa.

**Estado (2.0.16):** pipeline completo (init, doctor, scan, dry-run com token, apply,
report e undo global), com estágio opcional de declutter (`--with-declutter`,
depois de sensitive e antes de convert; desligado por padrão), forecast de convert por
perfil de destino (o `--profile hevc` chega ao scan irmão e o tip de HEVC do plano aparece no
dry-run) e testes sintéticos.

> English: one entry point that consolidates photo/video dumps into a single
> deduplicated, correctly dated library. Repair -> dedup -> organize ->
> sensitive -> declutter (optional) -> convert, with a user checkpoint before
> every stage; convert runs last so files quarantined/moved by sensitive or
> declutter are never encoded or backed up (`--with-declutter` is opt-in;
> default flow unchanged).
> Plan -> dry-run token -> apply; full reverse undo; deletes exact copies or
> confirmed supported-network stamps only after an explicit user choice + token
> (quarantine is reversible).

## Exemplo

```
takeout-parte1.zip + takeout-parte2.zip + exportacao-fotos/   (fontes intactas)
        |
  intake (cópias verificadas por SHA-256 em AREA-DE-TRABALHO/)
  repair (diagnóstico: 1 vídeo truncado listado, nada alterado)
  dedup (2 grupos exact -> quarentena _duplicados/, desfazer disponível)
  organize (AREA -> DESTINO/2023/2023-05-01_103000.jpg + _revisar/)
  sensitive (renomeia .nsfw com sua aprovação; Live/HEIC nunca analisados)
  declutter opcional (lixo aprovado -> _declutter/)
  convert (AVI antigo -> MP4 H.264; original em media-convert-backup/; .nsfw mantido no nome e no backup)
        |
  DESTINO/2023/2023-05-01_103000.jpg ...  (pronto; nada foi apagado)
```

## Como funciona

```
init -> doctor -> scan -> resumo -> dry-run (TOKEN) -> "pode aplicar?" ->
apply --confirm TOKEN -> ... -> report
```

- **Padrão: trabalha direto nas pastas que você der (mover)** (elas já são uma
  cópia; confirme isso uma vez; `--work-mode move` é alias de `in-place`, e as
  pastas informadas são alteradas diretamente). Com `--work-mode copy` (copiar),
  tudo é copiado antes com verificação SHA-256 e as fontes nunca mais são tocadas;
  zips são extraídos um arquivo por vez e você pode apagar cada arquivo após a
  conferência (a skill nunca apaga fontes). O intake só existe no modo copiar.
- **Cada etapa precisa de um sim explícito seu.** O `dry-run` imprime um
  TOKEN; sem ele (ou com um TOKEN velho, de outro plano ou de outra etapa)
  nada é aplicado. No dedup, o `dry-run` também imprime a lista completa de
  vídeos `confirmed` do selo social e, quando você escolhe apagar, a lista de
  exclusão permanente: mostre tudo antes de pedir o sim (um sim antes de ver a
  lista não vale). `--dedup-exact-action` e `--social-action` aceitam
  `delete|quarantine|skip`: apagar é definitivo e só com escolha explícita sua
  + token próprio do dry-run; sem escolha explícita, exact vai para
  `_duplicados/` e selos são pulados; quarentena é sempre reversível (`undo`).
- **Datas e duplicatas são decididas pelas skills irmãs**, nunca por esta:
  ela só chama os scripts delas e confere os planos (versão e esquema).
- **Datas duvidosas vão para `_revisar/`** com o nome original, e a conversão
  só as toca depois que você aprovar as datas.
- **Conteúdo sensível**: a etapa pergunta antes de baixar os modelos (um tem
  licença AGPL), nunca analisa Live Photos nem HEIC, e nunca apaga nada
  (purga é proibida aqui; só na skill media-sensitive, com dupla confirmação).
- **Desfazer é na ordem inversa** (convert -> declutter -> sensitive -> organize ->
  dedup) e para na primeira etapa que recusar uma unidade; itens já liberados
  ficam como estão (convertido ou apagado) e não bloqueiam as etapas anteriores;
  não se desfaz sensitive com convert aplicado (desfaça convert primeiro).
- **Espaço livre**: o `init` e cada `scan` mostram, por volume, o livre agora,
  o pico extra e o que fica usado no fim (estimativa no init, exato após o scan);
  sem espaço, recusa antes de mudar qualquer coisa (1 GiB de margem). Convert pode
  rodar em lotes por orçamento (`dry-run/apply convert --max-new-bytes SIZE`); o
  backup do convert e os duplicados de `_duplicados/` são liberados só por ação
  explícita `release --what convert-backup` / `release --what duplicates` (dry-run
  e token próprios; o keeper é achado pelos journals, SHA-256 conferido; o aviso
  de tamanho em MiB/GiB é real) e a liberação não é automática. O `report` mostra o
  espaço usado por `_duplicados/`, backup e área de trabalho e como liberar cada um,
  além dos totais liberados permanentemente (arquivos/bytes, por etapa) para auditoria.
  Depois de liberar o backup, o undo devolve sidecars renomeados e restaura o
  convertido com a extensão nova (`<orig>.mp4`), sem deixar sobras no `DEST`.

## Dependências (skills irmãs)

O `media-consolidate` só orquestra: as 5 skills irmãs precisam estar
instaladas, cada uma como plugin/skill própria (sem elas o `init` recusa com
código 4):

- `media-repair` (etapa repair)
- `media-dedup` (etapa dedup, inclui o selo social)
- `media-organize` (etapa organize, inclui `recover_dates.py`)
- `media-sensitive` (etapa sensitive)
- `media-convert` (etapa convert)

## Instalação

No Claude Code, instale a `media-consolidate` e as 5 irmãs:

```
/plugin marketplace add romualdoag/romualdoag-public-skills
/plugin install media-consolidate --marketplace romualdoag/romualdoag-public-skills
/plugin install media-repair --marketplace romualdoag/romualdoag-public-skills
/plugin install media-dedup --marketplace romualdoag/romualdoag-public-skills
/plugin install media-organize --marketplace romualdoag/romualdoag-public-skills
/plugin install media-sensitive --marketplace romualdoag/romualdoag-public-skills
/plugin install media-convert --marketplace romualdoag/romualdoag-public-skills
```

Ou `./install.sh --agent <cliente>` na raiz do repositório (instala todas as
skills; `--skill` aceita uma por chamada, então rode-o para cada irmã se não
quiser todas).

Na etapa `sensitive`, o download dos modelos e a instalação do venv pedem
consentimento próprio (licença AGPL-3.0 do detector divulgada); o
`fetch_models.py` nunca roda sozinho.

## Plataformas e Windows nativo

Roda em macOS, Linux e Windows nativo. No Windows nativo, o fluxo Python roda
direto com `py -I` (separadores `\`, caminhos com espaço entre aspas), sem
Git Bash/WSL; siga `skills/media-consolidate/references/quickstart-windows.md`
(checagem manual `py --version`/`ffmpeg -version`/`exiftool -ver`). A limitação
é o **doctor combinado** (`consolidate.py doctor`), que chama o
`check_prereqs.sh` de cada irmã via bash: sem bash ele falha fechado
(`doctor_ran: false`, `required_ok: false`, exit 1), nunca um relatório verde
vazio. `install.sh` e `check_prereqs.sh` também são scripts bash — no Windows
nativo copie as pastas das skills manualmente ou rode o instalador no WSL/Git
Bash.