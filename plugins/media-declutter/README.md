# media-declutter - triagem de conteúdo de baixo valor (somente leitura)

Skill portável (Agent Skills / `SKILL.md`) que lista candidatos a conteúdo de
baixo valor numa biblioteca de fotos/vídeos - capturas de tela, gravações de
tela e, em camadas futuras, conversas, cards/memes, anúncios e vídeos
encaminhados - **sem mover, colocar em quarentena ou apagar nada**.

**Estado (2.0.5):** varredura somente leitura baseada em metadados
(scan core); revisão/apply e quarentena em cartões próprios.

> English: read-only scan that lists low-value photo/video candidates using
> metadata signals only. Never moves or deletes; Live Photos are never
> analysed or listed (fail-closed); HEIC not part of a Live Photo gets
> metadata only; reports carry counts only.

## Por que existe

A biblioteca acumula capturas de conversa, prints sem sentido, cards/memes,
anúncios e vídeos encaminhados que não têm valor pessoal. Nenhuma skill
`media-*` detectava isso. O scan v1 usa apenas metadados (sem pixels, sem
rede, sem ffmpeg decodificando) e produz uma lista de revisão conservadora.

## Como funciona

```bash
cd plugins/media-declutter/skills/media-declutter
bash scripts/check_prereqs.sh --json
python3 -I scripts/declutter_scan.py CAMINHO --out PLANO --min-age 10 --cache ""
```

Saídas em `PLANO/` (fora de toda raiz varrida):
- `plan.json` - candidatos por unidade de captura, contagens e opções;
- `review.csv` - `path,class,subclass,reasons,origin,capture_date,size_bytes`,
  sem coluna `label` (nada pré-selecionado);
- `report.html` e `summary.txt` - **somente contagens**, sem caminhos ou nomes.

Classes: `keep` (não listado), `review` e `junk-candidate` (revisão do dono).
Subclasses: `chat`, `screenshot`, `card/meme`, `ad`, `forwarded video`,
`screen recording`.

## Segurança e limites

- **Somente leitura**: o scan só escreve na pasta do plano, que precisa ficar
  fora de todas as raízes.
- **Live Photos nunca são analisadas nem listadas** (nem a foto, nem o vídeo
  pareado); na dúvida, pula a unidade inteira (fail-closed).
- **HEIC/HEIF fora de Live Photo**: só metadados, sem pixels.
- **Vetos de keep**: make/model da câmera ou dados de exposição, GPS,
  favoritos; tag de pessoas **não** é veto limpo.
- **Sinais proibidos sozinhos**: EXIF ausente, make ausente, data ausente,
  origem WhatsApp, duração curta e baixa resolução nunca classificam sozinhos.
- **Prints úteis** (reservas, recibos, extratos, print de foto antiga, chamada
  de vídeo) caem em `review`/`keep`.
- **media-sensitive vence**: unidades em `_sensivel/` ou com marcador `.nsfw`
  nunca aparecem nas galerias.
- Placeholders de nuvem nunca são lidos; unidade inteira espera.
- Limiares **não calibrados** até o cartão de avaliação próprio.

## Instalação

```
/plugin install media-declutter --marketplace romualdoag/romualdoag-public-skills
```

Ou `./install.sh --agent <cliente> --skill media-declutter` na raiz do
repositório. Requer Python 3.9+ e exiftool no PATH (ffmpeg é opcional no v1,
pois o scan não decodifica pixels).

## Arquivos

- `skills/media-declutter/SKILL.md` - contrato do agente;
- `skills/media-declutter/scripts/declutter_scan.py` - scan;
- `skills/media-declutter/references/taxonomy.md` - resumo de taxonomia;
- `SPEC.md` - especificação completa (taxonomia, vetos, contrato de segurança);
- `tests/run_tests.py` - testes sintéticos;
- `DEVLOG.md` - ciclos de melhoria.
