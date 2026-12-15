# iCloud Photos no Windows nativo

O app **iCloud para Windows** baixa os originais para uma pasta plana:

```
C:\Users\<nome>\Pictures\iCloud Photos\Photos\
```

Uma Live Photo chega como dois arquivos de mesmo stem (`IMG_1234.HEIC` +
`IMG_1234.MOV`), edições como `IMG_E1234.*`, ajustes como `IMG_O1234.AAE` —
os mesmos nomes de um export do Fotos. Não há `.json` de Takeout nem XMP
lateral: a data vem do EXIF / chaves Apple dentro dos próprios arquivos.

## Como organizar

Aponte o scan para a pasta `Photos` (ou para `iCloud Photos` inteira):

```powershell
py -I scripts\scan.py "C:\Users\<nome>\Pictures\iCloud Photos\Photos" --dest "D:\Organizadas" --out "C:\Plano" --tz America/Sao_Paulo
```

Vale a mesma regra de fonte do [apple-photos.md](apple-photos.md): sem XMP
lateral, a data ajustada no app Fotos não viaja — o scan usa o EXIF
original. Ajustes feitos no iPhone aparecem na pasta como arquivos novos
(`IMG_E*`, `.AAE`), nunca como reescrita silenciosa.

## O que o scan faz com essa pasta

- **Live Photo** (still + `.MOV` de mesmo stem, mesmo
  `ContentIdentifier`): uma unidade, um nome
  (`2022/2022-04-05_060708.jpg` + `.mov`). Sem Live ID dos dois lados, vale
  a regra E1c de [grouping.md](grouping.md) (vídeo curto, tempos conhecidos
  sem contradição).
- **`.AAE`** viaja com a unidade do seu stem; **`IMG_E1234.*`** junta-se ao
  original `IMG_1234.*` (sufixo `_edit`).
- **Mesmo stem, capturas distantes** (ex. `IMG_4200.JPG` de 2021 +
  `IMG_4200.MP4` de 2018, cada um com seu tempo de captura): duas unidades,
  cada uma com a própria data. Stem igual nunca agrupa sozinho.

## Placeholders e sincronização em curso

O iCloud para Windows usa arquivos de placeholder (Cloud Files): o conteúdo
ainda não baixado carrega os atributos `RECALL_ON_DATA_ACCESS`/`OFFLINE`.
O scan detecta esses atributos (`is_placeholder` em `scan.py`, sem leitura
— ler um placeholder dispararia o download) e a **unidade inteira espera**:
o still datado não é planejado sozinho enquanto o `.MOV` não baixar.
O mesmo vale para arquivos alterados nos últimos `--min-age` minutos
(padrão 10). Rode de novo depois; o resultado é incremental.

Sem os atributos (cópia já hidratada), o scan comporta-se como em qualquer
pasta local. Re-importar a árvore organizada para o Fotos cria itens novos
— importe pouco, confira, continue (detalhes em
[apple-photos.md](apple-photos.md), seção de re-importação).
