# Changelog

Mudanças relevantes deste repositório são registradas aqui. O formato segue o
[Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e cada plugin segue
[SemVer](https://semver.org/lang/pt-BR/).

## [1.0.0] - 2026-12-19

Primeiro lançamento público das skills para bibliotecas pessoais de fotos e
vídeos: o **núcleo** (`media-repair`, `media-dedup`, `media-organize` e
`media-convert`) no primeiro lançamento e `media-sensitive` e
`media-consolidate` no segundo lançamento (R02), todos na 1.0.0, estáveis e com
testes sintéticos.

### Adicionado

- **media-repair 1.0.0** - diagnostica e repara vídeos, fotos e áudios que
  "parecem corrompidos", localmente, com ffprobe/ffmpeg e, quando necessário,
  untrunc, exiftool, PhotoRec e ddrescue. Copia e confere o hash antes de qualquer
  reparo, escolhe o playbook pelo veredito, verifica o resultado e só substitui o
  original com pedido explícito e backup. Inclui lote retomável (`scan.py`),
  triagem de áudios, `--apple` (AVFoundation, macOS) e doctor que só instala depois
  da aprovação do usuário.
- **media-dedup 1.0.0** - encontra duplicados por conteúdo (bytes idênticos, ou a
  mesma imagem/vídeo reencodada, redimensionada, HEIC vs JPEG, girada ou baixada
  com selo de rede social), escolhe uma cópia a manter por regra explícita e move
  as demais para `_duplicados/`. Itens `related` (rajadas, cortes, filtros) são só
  listados; sidecars e parceiros Live Photo viajam junto. Plano, revisão
  (`report.html`), `apply` e `undo` com diário e SHA-256; nunca apaga nem toca
  pastas de referência. Inclui UI local de revisão e mescla de metadados opt-in.
- **media-organize 1.0.0** - renomeia e organiza pela hora local de captura
  (`AAAA/AAAA-MM-DD_HHMMSS.ext`, sufixo `_0001` só em colisão), mantendo sidecars
  XMP/AAE/Takeout JSON, Live Photos e pares RAW+JPEG juntos. Valida e recupera
  datas (relógio da câmera reiniciado, UTC/local, datas inventadas por
  Google/iCloud), aceita lista de exclusão por unidade inteira e traz guia de
  iCloud Photos no Windows. Plano, `apply` e `undo`; nunca sobrescreve nem apaga.
- **media-convert 1.0.0** - planeja (somente leitura) a padronização de vídeos
  para H.264/AAC em MP4 ou HEVC Main 10 para HDR/10 bits, com id de regra e
  motivo por arquivo; `apply` converte com portão de paridade de metadados,
  verificações estruturais e relatório de qualidade (SSIM/PSNR/VMAF), guarda os
  originais em `media-convert-backup/` e `undo` restaura. Nunca toca Live Photo
  motion, Dolby Vision, vídeo espacial, câmera lenta, `*.photoslibrary` nem
  placeholders de nuvem.

### Segurança

- **Leitura de metadados (núcleo)** - os caminhos passam direto na linha de comando
  no POSIX e o arquivo de argumentos do Windows recusa quebras de linha e ancora
  caminhos relativos iniciados por `-`; um nome de arquivo malicioso não consegue
  mais injetar opções do exiftool durante varreduras somente leitura.
- **media-organize** - `apply` cria temporários com criação exclusiva e nome único:
  um link simbólico plantado no destino não é seguido nem movido para o arquivo
  final, e um arquivo do usuário com o sufixo antigo não é sobrescrito; o `undo` só
  limpa temporários registrados no diário.
- **media-convert** - `undo` verifica o SHA-256 dos sidecars de legenda antes de
  remover e deduplica os caminhos; um sidecar editado pelo usuário é recusado e
  mantido. `scan` recusa `*.photoslibrary` em raiz (inclusive via link simbólico),
  `--out`, `--cache` e pasta de backup antes de qualquer escrita.
- **media-repair** - `png_fix_crc.py` recusa `*.photoslibrary` na entrada e na saída.
- **media-organize / media-dedup** - `scan`, `social_scan` e `cross_root_report`
  recusam `--out`/`--cache`/saída dentro de `*.photoslibrary`.
- **Política única de links** - raízes com link simbólico ou junction do Windows são
  recusadas e diretórios ligados/loops (junction, bind mount) não são percorridos;
  placeholders de nuvem continuam preservados.
- **media-dedup** - o mesmo arquivo físico visto por caminho alternativo (junction,
  compartilhamento administrativo local, `subst`, bind mount ou hard link) conta
  como uma única unidade e aparece como alias; `apply` recusa grupos em que keeper e
  perdedor têm a mesma identidade física, evitando colocar a única cópia em
  `_duplicados/`.
- **Setup no Windows nativo** - a documentação do `win-setup.ps1` pede confirmação
  antes de provisionar e indica `-VerifyOnly` (e `-Hwaccel` no media-convert) para
  checagem sem download.

### Compatibilidade e correções

- **Checkout em LF** - `.gitattributes` normaliza os arquivos de texto para LF
  (fixtures de mídia preservadas como binárias; `.bat`/`.cmd` continuam CRLF), e o
  doctor ignora o CR de `requirements.tsv`; evita scripts quebrados em checkouts
  Windows com `core.autocrlf=true`.
- **Doctor de ffmpeg** - testa a capacidade do filtro `scale` (`force_divisible_by`)
  em vez de exigir versão `N.N`; builds git/snapshot compatíveis (ffmpeg >= 4.3) são
  aceitos e o número de versão fica só na mensagem.
- **Windows nativo sem `tzdata`** - o doctor mostra um passo manual acionável em vez
  de beco sem saída; `tzdata` passa a recomendado em media-organize e media-convert
  (organize funciona sem ele no fuso local padrão).
- **Fusos fixos negativos** - `--tz -03:00` passa a ser aceito em Python 3.9-3.13 em
  media-convert, media-sensitive e media-consolidate, com validação no parse.
- **media-dedup** - volta à regra D01 de escolha do keeper (a regra de orientação do
  #367 foi revertida) e acelera a comparação de vídeos e o agrupamento sem mudar
  veredictos nem thresholds (plano, relatório e miniaturas byte-idênticos no perfil
  sintético).

### Segundo lançamento (R02) - media-sensitive e media-consolidate

- **media-sensitive 1.0.0** - varredura local e somente leitura que sinaliza
  possível conteúdo sexual adulto para revisão, com dois modelos em concordância
  e relatório de miniaturas borradas; inclui revisão local em escala, exclusão
  obrigatória de Live Photos e HEIC e apply/undo com diário e SHA-256.
- **media-consolidate 1.0.0** - orquestra as skills irmãs em ordem fixa com
  aprovação antes de cada etapa; plano, dry-run com token, apply e undo completo,
  sem apagar arquivos.

### Notas

- Seção atualizada em 2026-12-19 no gate R01 (#60/#420) para incluir as correções
  de segurança e compatibilidade mergeadas após 2026-12-18; a subseção do R02 foi
  adicionada pelo empacotamento #427 (versão 1.0.0 para as duas skills; tag/Release
  do R02 é decisão do dono no fechamento do #378, ver `plan/RELEASE-R02.md`).
  Atualize a data se a tag/Release for criada em outro dia.
- Requisitos: Python 3.9+, ffmpeg/ffprobe e exiftool; cada skill verifica o que
  falta com `check_prereqs.sh --json` e nada é instalado sem autorização.
- Plataformas: macOS, Linux e Windows nativo (PowerShell, `py -I`); detalhes de
  instalação, atualização (`install.sh --force`, `/plugin`) e suporte no
  [README](README.md).
