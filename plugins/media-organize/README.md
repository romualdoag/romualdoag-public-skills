# media-organize - renomear e organizar fotos/vídeos por data

Skill portável (Agent Skills / `SKILL.md`) que organiza bibliotecas em
`DESTINO/AAAA/AAAA-MM-DD_HHMMSS.ext` pela **hora local da captura**, mantendo
juntos `.xmp`/`.aae`/`.json` do Takeout, Live Photos e RAW+JPEG - e que
**desconfia de datas** em vez de copiá-las cegamente.

> English: organises photo/video libraries by local capture time with collision-safe
> `_0001` suffixes, sidecar-aware, with date validation/recovery. Plan -> apply -> undo.

**Estado (2.0.17):** `Keys:CreationDate` (com offset) vence `QuickTime:CreateDate` quando a diferença não é offset inteiro/quarter-hour (conflito resolvido registrado; `date conflicts resolved: N (keys vs quicktime)`), e colisões de `title` do Takeout com datas EXIF diferentes ficam em unidades separadas com flag (`title collisions split: N`). Datas padrão de reset de GoPro (Make/handler/firmware ou nome `GOPR*`/`GH*`/`GX*`/`GS*`, incluindo re-encodes Takeout) vão para `_revisar/` por até 7 dias após o dia default, agrupadas em clusters de sessão (`clusters.csv`); `recover_dates.py` aceita janela de viagem ou fotos de referência, monta contact sheets, propõe dia e offset por cluster com confiança separada dia/hora e emite `--overrides` para aprovação; overrides aplicados persistem em XMP ao lado do arquivo organizado e rescan não reverte a data corrigida.

## Exemplo

```
Fotos/Lisboa, 3 de junho de 2015/IMG_1456.JPG   ->  2015/2015-06-03_093032.jpg
                                IMG_1456.xmp   ->  2015/2015-06-03_093032.xmp
cam/A.jpg (10:00:00.20)                                      ->  2020/2020-01-02_100000_0001.jpg
cam/B.jpg (10:00:00.50)                                      ->  2020/2020-01-02_100000_0002.jpg
VID_20140612_101530.mp4 (XMP 3 h errado)                     ->  2014/2014-06-12_101530.mp4  (corrigido por consenso)
0000-uuid.mp4 (vídeo vertical "de 1972")                       ->  _revisar/0000-uuid.mp4
```

## Como funciona

```
scan.py (só leitura) -> summary.txt / review.csv -> recover_dates.py -> overrides.csv
        -> apply.py (dry-run padrão; --apply executa, journal + mapping.csv) -> undo.py
```

### Opções (flags)

- **recover_dates.py:** `--search`, `--tz`, `--no-ocr`, `--sheets`, `--jobs`, `--trip-window START:END`, `--reference-photos DIR`, `--cluster-day ID=AAAA-MM-DD`, `--cluster-time ID=HH:MM[:SS]`, `--overrides ARQUIVO` (proposta para aprovação).
- **scan.py:** `--dest` e `--out` (obrigatórios), `--tz` (padrão: o do computador),
  `--layout year|keep` (padrão `year`), `--min-age N` (padrão 10 min),
  `--accept-date-only`, `--video-local`, `--overrides`, `--include-sensitive`,
  `--cache FILE` (`--cache ""` desliga), `--exclude-list ARQUIVO`,
  `--no-resume` (ignora `units.jsonl` e re-resolve tudo; sem a flag, repetir o
  mesmo comando retoma do ponto parado), `--incremental` (só arquivos
  novos/modificados custam trabalho cheio; o resto reusa o diário + cache;
  saídas completas + apontador `--out/scan-state.json`), `--since
  7d|2026-11-01|1700000000` (com `--incremental`: re-resolve o que mudou
  depois do corte), `--state-file ARQUIVO` (apontador alternativo).
- **recover_dates.py:** `--search ...` (pastas ou `plan.json` do media-dedup),
  `--tz`, `--sheets`, `--no-ocr` (pula o OCR de datas impressas),
  `--jobs N` (linhas em paralelo; padrão: CPUs, 1 = serial; `--jobs 0` recusado).
- **apply.py:** `--mode copy|move` (padrão `copy`; só existem esses dois),
  `--apply` (sem a flag é dry-run, não escreve nada), `--dry-run`,
  `--set-file-date`, `--limit N` (no máximo N grupos; apoio a depuração/testes),
  `--jobs N` (grupos em paralelo; padrão: CPUs, 1 = serial).
- **undo.py:** `--dry-run`, `--jobs N` (registros em paralelo; padrão: CPUs), `--kept-map FILE` (usado pelo consolidate para devolver à pasta original o arquivo convertido que ficou após release, com a extensão do alvo — `<orig>.mp4`, nunca MP4 com nome `.mov` — e os sidecars renomeados de volta ao nome original).
  Resultados idênticos para qualquer N (só carimbos `time` variam); fases
  longas emitem heartbeat `[fase still working Ns]` no stderr
  (`MEDIA_ORGANIZE_HEARTBEAT_S` troca os 30 s).
- Fluxo completo e semântica de cada flag: [SKILL.md](skills/media-organize/SKILL.md).

- **Datas:** XMP do Fotos > JSON do Takeout > EXIF > chaves Apple > QuickTime
  (UTC->local, ou local quando bate com o nome) > nome do arquivo (fuso por
  padrão) > GPS > pasta. Fontes UTC usam o fuso do próprio arquivo
  (`OffsetTimeOriginal`/chaves Apple), depois o derivado do GPS, e só então `--tz`;
  o Takeout de foto com EXIF sem fuso é o relógio local gravado como UTC. Tags do
  mesmo relógio (EXIF DateTimeOriginal + CreateDate + XMP interno) contam como um
  único voto no consenso. Tabela em [date-sources.md](skills/media-organize/references/date-sources.md).
- **Datas rejeitadas:** sentinelas (1970, 1904…), futuro, relógio resetado,
  impossíveis para o formato. **Conflitos** (>1 dia ou horas exatas de fuso)
  e datas "sem corroboração" vão para revisão.
- **Recuperação:** cópias do mesmo conteúdo em outras bibliotecas, OCR de data
  impressa, nome, vizinhos, folha de miniaturas. Nada é aplicado sem aprovação.
- **WhatsApp (hora inventada):** `IMG-AAAAMMDD-WAnnnn`/`VID-...` costumam trazer um
  EXIF cuja hora:minuto é o próprio contador (WA0012 -> 00:12, segundos 00): só o dia
  é real. Esses arquivos viram `AAAA-MM-DD_000000_NNNN` (NNNN pelo contador WA), ficam
  na pasta do ano (não em `_revisar`) e recebem o aviso `wa_invented_time` (coluna
  `invented_time` no `plan.csv` e contagem no `summary.txt`). `000000` é só um
  marcador, não uma hora de captura. Uma hora real (XMP, Takeout, QuickTime, EXIF fora
  do padrão) tem prioridade e dispensa o aviso. Só vale a leitura HHMM do contador
  (WA0075 às 01:15 é hora real). O dia do nome é a âncora: XMP/Takeout que é a hora do
  arquivo deslocada em horas inteiras é cópia (descartada se a hora era inventada; com
  1 h no mesmo dia, sem conflito); uma data fora do dia do nome vai sempre para revisão,
  com sugestão no dia do nome.
- **Sequência** `_0001…` só quando há mais de um arquivo no mesmo segundo,
  ordenada por fração de segundo, rajada, contador do nome.
- **Material sensível (media-sensitive):** arquivo `<nome>.nsfw.<ext>` mantém o
  marcador (`2021-05-01_120000_0001.nsfw.jpg`); se qualquer membro da unidade
  (sidecar, JSON do Takeout, parceiro Live Photo) tiver o marcador, a unidade
  inteira recebe. O marcador não altera data, sequência nem colisões. Pastas
  `_sensivel/` são **ignoradas por padrão** (contadas no resumo); com
  `--include-sensitive` vão para `DEST/_sensivel/AAAA/`. `_quarentena/` nunca é tocada.
- **Lista de exclusão:** com `--exclude-list ARQUIVO` (um caminho por linha) o scan
  segura a UNIDADE inteira de cada arquivo listado - por exemplo, os que o media-repair
  marcou como `repair-first` (parceiro Live Photo e sidecars XMP/AAE viajam junto).
  Aceita CSV com coluna `path` (o `repair-list.csv` do consolidate) e compara sem
  diferenciar acentos/maiúsculas (NFC + case-insensitive). Eles aparecem em `ignored`
  no `plan.json` com o motivo e na contagem do `summary.txt`; entradas sem
  correspondência são reportadas (`exclude_list_unmatched`).
- **Bibliotecas vivas:** pula arquivos (e grupos) alterados nos últimos 10 min
  e placeholders do iCloud (no Windows nativo, pelos atributos Cloud Files);
  rodadas incrementais.
- **iCloud Photos no Windows:** aponte o scan para
  `Pictures\iCloud Photos\Photos` — Live pareia por `ContentIdentifier`, `.AAE`
  viaja junto, `IMG_E*` volta ao original; guia em
  [references/icloud-windows.md](skills/media-organize/references/icloud-windows.md).
- **Takeout em partes:** passe todas as partes (`Takeout`, `Takeout (1)`…): o
`.json`, o parceiro Live ou a cópia `-edited/-editado/-editada` é procurado
na parte irmã do mesmo export pelo caminho do álbum; sem JSON, o resumo avisa com contagens
(sem nomes de arquivo). `metadados.json` do álbum não é sidecar órfão; XMP
sem mídia recebe aviso com contagens.
- **Cache persistente:** a segunda passada reaproveita o cache de conteúdo
  (`--cache FILE`; padrão no cache do usuário, `medialib.default_cache_path()`).
  Ele guarda caminhos com tamanhos e linhas exiftool (datas, GPS quando houver)
  - nenhum byte de mídia. `--cache ""` desliga; apagar
  `media-tools/shared-cache.sqlite3*` limpa.

## Pré-requisitos

`bash skills/media-organize/scripts/check_prereqs.sh` - python3 3.9+ e exiftool
(obrigatórios), ffmpeg/ffprobe (recuperação), ffmpeg com OCR opcional
(`brew install ffmpeg-full`). Nunca instala nada sozinho.

## Instalação

Pelo instalador do repositório: `./install.sh --agent all --skill media-organize`
ou, no Claude Code, `/plugin marketplace add romualdoag/romualdoag-public-skills`
e `/plugin install media-organize --marketplace romualdoag/romualdoag-public-skills`.

## Testes

```bash
python3 -I plugins/media-organize/tests/run_tests.py
```
Biblioteca sintética (ffmpeg + exiftool) com casos de nomeação, overrides,
recusa da fototeca, apply/undo (copy e move), plano desatualizado e os ciclos
de melhoria ([DEVLOG.md](DEVLOG.md)) confrontados com GooglePhotosTakeoutHelper,
ExifTool, sortphotos, wa-date-restore, osxphotos, Phockup, photo-archive-kit e
outros. Nenhuma mídia pessoal é usada ou versionada.

## Segurança

Sem hooks, sem MCP, sem rede. Scripts em Python stdlib; `scan.py` e
`recover_dates.py` só leem; `apply.py` só executa com `--apply` (sem a flag é dry-run), nunca sobrescreve, verifica cópias por
SHA-256 e registra tudo para `undo.py`.
