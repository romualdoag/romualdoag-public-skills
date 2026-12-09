# Prova de funcionamento / Proof of work

Caso real usado para validar a skill (2026-12-09, macOS, FFmpeg 9.1).

**O vídeo em si não está publicado** - é mídia pessoal. Aqui ficam só o hash,
os metadados técnicos e o log completo da execução ([proof-log.txt](proof-log.txt)).

## O arquivo

- Vídeo curto de celular (2020) guardado no iCloud Drive, renomeado aqui para
  `sample.mp4`. O nome original tinha espaços e `?` - a skill pede caminhos
  sempre entre aspas.
- 481 715 bytes, SHA-256 `932dbe42113e08472229e34a1435cbdbe3e17027e7ea79296663f08b835e0e08`
- Sintoma: "parece corrompido" - QuickTime/Fotos/Quick Look não reproduzem.

## O que a skill encontrou

```
VERDICT: INCOMPATIBLE_CODEC - the file is NOT corrupted - it decodes cleanly,
but common players (QuickTime, Photos, iOS, many TVs) do not support video codec 'vp9'
```

- Estrutura MP4 íntegra (`ftyp`, `moov`, `mdat`), 0 erros de decodificação
  em 210 quadros de vídeo e 309 de áudio.
- O vídeo é **VP9 dentro de MP4** (típico de downloads do Chrome/WhatsApp
  Web/apps Android). O AVFoundation, motor do QuickTime/Fotos/iOS, retorna
  `isPlayable=false` para a faixa `vp09` e `true` para o áudio `aac`.

## Reparo aplicado (playbook `video.md#incompatible-codec`)

```bash
ffmpeg -nostdin -i sample.mp4 -map 0 -c:v libx264 -crf 18 -preset medium \
       -pix_fmt yuv420p -c:a copy -movflags +faststart -map_metadata 0 sample_fixed.mp4
```

## Resultado

| | Antes | Depois |
|---|---|---|
| Vídeo | VP9 352x640, 210 quadros, 7,00 s | H.264 352x640, 210 quadros, 7,00 s |
| Áudio | AAC 44,1 kHz, 7,17 s | AAC (copiado, idêntico) |
| Tamanho | 481 715 B | 851 617 B |
| AVFoundation (QuickTime/Fotos) | `isPlayable=false` | `isPlayable=true` |
| Veredito | `INCOMPATIBLE_CODEC` | `OK` |
| SHA-256 do original | `932dbe42…0e08` | `932dbe42…0e08` (intocado) |

Nenhum quadro ou amostra perdida. O aumento de tamanho é esperado: H.264 é
menos eficiente que VP9 com qualidade visual equivalente (CRF 18).

## Testes sintéticos

Além do caso real, `tests/run_tests.py` gera 11 amostras danificadas de
propósito (MP4 sem `moov`, MP4 truncado, bit rot, arquivo zerado, JPEG
truncado, PNG com CRC errado, WAV com cabeçalho errado, MP3 danificado,
extensão trocada, VP9 em MP4, arquivo saudável) e verifica diagnóstico +
reparo. Última execução (2026-12-09, FFmpeg 9.1, untrunc `80844ce` compilado
do código-fonte): **11/11 PASS**.

O caso `MISSING_INDEX` (gravação interrompida, MP4 sem `moov`) recuperou 2,9 s
de um arquivo cortado em 70 %: o untrunc reconstruiu o índice (433 bytes não
reconhecidos, 0,33 %), o arquivo resultante já era reproduzível pelo
AVFoundation, mas tinha timestamps fora de ordem nos últimos quadros; o
re-encode do passo 5 do playbook deixou o veredito `OK` (87 de 88 quadros - o
último estava incompleto).
