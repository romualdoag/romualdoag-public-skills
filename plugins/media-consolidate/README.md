# media-consolidate - juntar várias pastas de fotos/vídeos numa biblioteca só

Skill portável (Agent Skills / `SKILL.md`) que consolida várias pastas
(Google Takeout, exportações do Fotos da Apple, backups antigos, celular) numa
única biblioteca `DESTINO/AAAA/AAAA-MM-DD_HHMMSS.ext`, rodando as skills irmãs
numa ordem fixa com uma parada para você aprovar antes de cada etapa.

> English: one entry point that consolidates photo/video dumps into a single
> deduplicated, correctly dated library. Repair -> dedup -> organize ->
> sensitive -> convert, with a user checkpoint before every stage.
> Plan -> dry-run token -> apply; full reverse undo; never deletes.

## Exemplo

```
takeout-parte1.zip + takeout-parte2.zip + exportacao-fotos/   (fontes intactas)
        |
  intake (cópias verificadas por SHA-256 em AREA-DE-TRABALHO/)
  repair (diagnóstico: 1 vídeo truncado listado, nada alterado)
  dedup (2 grupos exact -> quarentena _duplicados/, desfazer disponível)
  organize (AREA -> DESTINO/2023/2023-05-01_103000.jpg + _revisar/)
  sensitive (renomeia .nsfw com sua aprovação; Live/HEIC nunca analisados)
  convert (AVI antigo -> MP4 H.264; original em media-convert-backup/)
        |
  DESTINO/2023/2023-05-01_103000.jpg ...  (pronto; nada foi apagado)
```

## Como funciona

```
init -> doctor -> scan -> resumo -> dry-run (TOKEN) -> "pode aplicar?" ->
apply --confirm TOKEN -> ... -> report
```

- **Padrão: trabalha direto nas pastas que você der** (elas já são uma cópia;
  confirme isso uma vez). Com `--work-mode copy`, tudo é copiado antes com
  verificação SHA-256 e as fontes nunca mais são tocadas.
- **Cada etapa precisa de um sim explícito seu.** O `dry-run` imprime um
  TOKEN; sem ele (ou com um TOKEN velho, de outro plano ou de outra etapa)
  nada é aplicado. No dedup, o `dry-run` também imprime a lista de vídeos
  `confirmed` do selo social que iriam para `_social_stamp/`: mostre essa
  lista antes de pedir o sim (um sim antes de ver a lista não vale).
- **Datas e duplicatas são decididas pelas skills irmãs**, nunca por esta:
  ela só chama os scripts delas e confere os planos (versão e esquema).
- **Datas duvidosas vão para `_revisar/`** com o nome original, e a conversão
  só as toca depois que você aprovar as datas.
- **Conteúdo sensível**: a etapa pergunta antes de baixar os modelos (um tem
  licença AGPL), nunca analisa Live Photos nem HEIC, e nunca apaga nada
  (purga é proibida aqui; só na skill media-sensitive, com dupla confirmação).
- **Desfazer é na ordem inversa** (convert -> sensitive -> organize -> dedup)
  e para na primeira etapa que recusar uma unidade.
- **Espaço livre** é conferido antes de cada aplicação (com 1 GiB de margem);
  sem espaço, recusa antes de mudar qualquer coisa.

## Instalação

```
/plugin install media-consolidate --marketplace romualdoag/romualdoag-public-skills
```

Ou `./install.sh --agent <cliente> --skill media-consolidate` na raiz do
repositório.
