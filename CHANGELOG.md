# Changelog

Mudanças relevantes deste repositório são registradas aqui. O formato segue o
[Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e cada plugin segue
[SemVer](https://semver.org/lang/pt-BR/).

## [1.0.0] - 2026-12-18

Primeiro lançamento público do **núcleo** de skills para bibliotecas pessoais de
fotos e vídeos: `media-repair`, `media-dedup`, `media-organize` e `media-convert`,
estáveis e com testes sintéticos. `media-sensitive` (0.2.0) e `media-consolidate`
(0.1.0) continuam em **prévia** e ficam para o próximo lançamento.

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

### Skills em prévia (fora do 1.0.0)

- **media-sensitive 0.2.0** - varredura local e somente leitura que sinaliza
  possível conteúdo sexual adulto para revisão, com dois modelos em concordância
  e relatório de miniaturas borradas; fica para o 2º lançamento.
- **media-consolidate 0.1.0** - orquestra as skills irmãs em ordem fixa com
  aprovação antes de cada etapa; fica para o 2º lançamento.

### Notas

- Requisitos: Python 3.9+, ffmpeg/ffprobe e exiftool; cada skill verifica o que
  falta com `check_prereqs.sh --json` e nada é instalado sem autorização.
- Plataformas: macOS, Linux e Windows nativo (PowerShell, `py -I`); detalhes de
  instalação, atualização (`install.sh --force`, `/plugin`) e suporte no
  [README](README.md).
