# media-sensitive

Varredura **local e somente-leitura** que sinaliza fotos e vídeos com possível conteúdo sexual
adulto, para você revisar antes de compartilhar, exportar ou reimportar uma biblioteca.

**Estado (0.1.0):** só o scan (card S02). Aplicar uma ação (renomear com marcador `.nsfw`,
pasta `_sensivel/`, quarentena) e desfazer virão na próxima etapa (S03).

## O que faz
- Detector de nudez (NudeNet 320n, ONNX) + segunda opinião (ViT int8, ONNX). `sensivel` só quando
  os dois concordam; um modelo sozinho ou qualquer dúvida vai para `revisar`.
- Vídeos: quadros em mudanças de cena + 20 pontos igualmente espaçados; `sensivel` exige >= 2
  quadros (>= 1 s de distância) ou um quadro muito forte.
- Live Photos, sidecars e HEIC tratados em conjunto; ignora placeholders de nuvem, arquivos
  recentes (< 10 min) e `*.photoslibrary`.
- Saídas em pasta separada: `plan.json`, `report.csv`, `report.html` (miniaturas **borradas**),
  `summary.txt`, `review.csv`.
- Nenhuma rede durante o scan; pesos baixados uma vez, com SHA-256 fixado, no cache do usuário.

## Uso
```bash
bash plugins/media-sensitive/skills/media-sensitive/scripts/check_prereqs.sh
python3 plugins/media-sensitive/skills/media-sensitive/scripts/fetch_models.py     # pergunta antes
python3 plugins/media-sensitive/skills/media-sensitive/scripts/scan.py FOTOS --out ~/relatorio
python3 -I plugins/media-sensitive/tests/run_tests.py
```

## Limites
Ferramenta de triagem, não veredito: falsos positivos (praia, bebês, arte, médico) e falsos
negativos (desenhos, vídeos longos). Limiares provisórios até a calibração (S04). Leia
`skills/media-sensitive/references/ethics-limits.md` (inclui o que fazer se suspeitar de conteúdo
sexual envolvendo criança: parar e denunciar às autoridades) e `privacy.md` (licença AGPL-3.0 do NudeNet).
