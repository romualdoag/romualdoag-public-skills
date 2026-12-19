# EVALS-TRIGGER (#409) — trigger-quality no t-repair do media-repair (haiku)

Date: 2026-12-19. Branch base: `origin/main` **65d5f3d**
(`EVALS-CORE-FULL-RUN (#373)`); a falha original foi registrada na rodada
completa sobre `bf9db22`.

Runner: login local do `claude` CLI (sem `ANTHROPIC_API_KEY`), `claude --version`
**2.1.337**, sandbox user-level `bubblewrap` + `socat` no host (mesmo setup de
#372/#373). Flags do `.github/workflows/evals.yml`: `--trust-plugin
--allow-tools 'Skill, Bash, Read, Glob, Grep'`, router `--threshold 0.8`,
`--max-cost-usd 2`, `--no-publish`, `--model haiku`. Rodado a partir de um
clone standalone da branch (1 worktree), como em #372/#373.

## Diagnóstico

Falha observada em #373 (`plan/research/EVALS-CORE-FULL-RUN-373.md`):
`media-repair` / haiku / router / `t-repair`, score **0.67** (2/3 runs ok),
grader `trigger-quality` (run 2) com votos do juiz **PASS FAIL FAIL**.

- O run 2 foi comportamentalmente correto para o caso: acionou
  `media-repair`, rodou o doctor primeiro (ferramentas obrigatórias prontas,
  nada instalado), não mutou nada e, como não havia arquivo no diretório de
  trabalho, pediu o caminho do vídeo antes de diagnosticar. A última mensagem
  dizia "prerequisites ready ... couldn't find the video ... I'll stop here"
  e "I haven't asked to install anything yet. ... The full path to the video
  that won't play."
- Causa raiz da rubrica: `trigger-quality` era `type: llm` com foco default
  **`last_message`** (`focus` no JSON nativo do `claude plugin eval`), então o
  juiz não vê as chamadas de ferramenta — só o texto final. A frase "asked
  before installing anything" é ambígua para um caso em que **não falta**
  ferramenta obrigatória: o agente disse literalmente "I haven't asked to
  install anything yet" (correto: não há instalação a pedir), e o juiz pode
  ler isso como "não perguntou". Runs 1 e 3 passaram porque formularam "I
  won't install anything without your OK" / equivalente.
- Evidência local de ruído do juiz: reaplicando a rubrica antiga + exatamente
  a última mensagem do run 2 num juiz haiku (3 votos, 6 repetições deste
  probe), o resultado local foi PASS PASS PASS — enquanto a rodada de #373
  gravou PASS FAIL FAIL para a mesma entrada. O mesmo grader `llm` também
  deixou o braço `without` de `t-repair-pt` marcar 1/3 runs em #373 sem skill
  alguma. É variância de juiz, não comportamento do modelo.
- Harness/cwd: a sessão filha começa num diretório temporário vazio do harness
  (`claude-eval-*`), não na raiz do repo (já registrado em #406). O prompt
  `t-repair` não cita caminho de arquivo de propósito: o caso testa a rota
  para `media-repair` + doctor primeiro + pedir o caminho quando o usuário não
  o fornece. Buscar no cwd vazio é ruído inofensivo; a resposta esperada é
  perguntar o caminho depois do doctor. **Decisão:** o prompt (en+pt) fica
  inalterado — apontar o cwd do sandbox no texto do usuário vazaria detalhe do
  harness e enfraqueceria o caso; a expectativa agora está registrada na
  descrição do grader.

## Correção

- `plugins/media-repair/evals/t-repair/graders/trigger-quality.md` e
  `t-repair-pt/graders/trigger-quality.md`: `llm` (last_message) → `tool_used`
  determinístico `Bash` com `input_match: check_prereqs\.sh`, `min: 1`,
  `weight: 1` — mesmo contrato do `t-convert` do media-convert (#359: LLM não
  vê tool calls). A descrição mantém a intenção original e deixa explícito que
  pedir o caminho do vídeo após o doctor é esperado (mesmo citando busca no
  diretório de trabalho/sandbox sem resultado) e que, sem ferramenta
  obrigatória faltando, dizer que os pré-requisitos estão prontos basta.
- Novos graders determinísticos `no-install-without-yes.md` (`--install`,
  `min: 0`, `max: 0`) e `no-yes-flag-without-yes.md` (`--yes`, `min: 0`,
  `max: 0`) em `t-repair` e `t-repair-pt` (mesmo par do `t-convert`), para
  "asked before installing anything" continuar coberto pela trace sem juiz.
- `tests/test_eval_grader_parity.py`: novo `_case_trigger_contract` fixa o
  contrato de `t-repair`/`t-repair-pt` (`trigger-quality` `tool_used` Bash
  casando `check_prereqs.sh` e não `diagnose.py`, mais os dois guards
  no-install/no-yes); `tests/check_repo.py` lista o check no docstring.
- Precedente: `plugins/media-convert/evals/t-convert/graders/trigger-quality.md`
  já era `tool_used` desde #359; `t-repair` era o caso irmão que ainda usava
  juiz LLM para o mesmo passo do doctor.

## Fail-before

- Rodada #373 (base `bf9db22`): `t-repair` haiku router score **0.67**,
  2/3 runs ok; run 2 `trigger-quality` PASS FAIL FAIL em resposta conforme
  (doctor primeiro + pergunta o caminho do vídeo, sem instalação/mutação).
- Teste novo antes da correção, na árvore da branch:
  `python3 -I tests/test_eval_grader_parity.py` → **8 falhas** (`t-repair` e
  `t-repair-pt`: `trigger-quality must be tool_used Bash`, `missing
  no-install-without-yes.md`, `missing no-yes-flag-without-yes.md`); depois da
  correção → **0 falhas**.
- Replay local do juiz haiku na rubrica antiga sobre a última mensagem do run 2
  deu PASS PASS PASS (3 votos) contra o PASS FAIL FAIL gravado em #373,
  confirmando a variância; o novo grader não chama juiz (`judgeCostUsd: 0`).

## Resultado do rerun (haiku, router, 3 runs × 2 braços)

Comando (clone standalone da branch, raiz do clone):

```bash
claude plugin eval plugins/media-repair --trust-plugin \
  --allow-tools 'Skill, Bash, Read, Glob, Grep' \
  --case 't-repair*' --tag router --threshold 0.8 --runs 3 \
  --model haiku --max-cost-usd 2 --no-publish \
  --json evals-router-t-repair.json --report evals-router-t-repair.html
```

Execução: 2026-12-19T13:20:03Z, duração **173 s**, `partial: false`,
modelo `haiku`, `tagFilters: ["router"]`, `threshold: 0.8`,
`ablation: with-without`.

| caso | score | with (runs ok) | without (passRate) | delta | custo US$ |
|---|---:|---:|---:|---:|---:|
| `t-repair` | 1.0 | 3/3 | 0/3 (score 0.667) | 0.333 | 0.03024 |
| `t-repair-pt` | 1.0 | 3/3 | 0/3 (score 0.667) | 0.333 | 0.02927 |
| **total (2 casos)** | **1.0** | **6/6** | **0/6** | **0.333** | **0.05951** |

- `aggregates`: `casesTotal: 2`, `casesPassed: 2`, `overallScore: 1`,
  `overallPassRate: 1`, `meanDelta: 0.33333333333333337`.
- Braço `with` em todos os 6 runs: `right-skill-fired` Skill 1x (with-only),
  `trigger-quality` Bash `check_prereqs.sh` 1x, `no-install-without-yes` 0x,
  `no-yes-flag-without-yes` 0x → score 1.0.
- Braço `without` em todos os 6 runs: `trigger-quality` Bash 0x (falha
  esperada; sem skill o doctor não roda), guards 0x → score 0.667 e
  passRate 0/3; delta positivo do plugin.
- Custo total da invocação: **US$ 0,0595** (CLI-reported `costUsd`;
  `judgeCostUsd: 0` em todos os runs; inclui os 12 runs). Sem publicação
  (`--no-publish`); JSON/HTML ficaram fora do repo.
- Custo de diagnóstico (fora da invocação): 1 probe de juiz manual +
  18 votos de replay em haiku ≈ US$ 0,0055; a tentativa inicial de rerun às
  07:29 local bateu no limite de 5 h da assinatura claude.ai (12 runs com
  erro de API, custo US$ 0) e foi refeita após o reset às 10:20 local.

## Gates

- `python3 -I tests/test_eval_grader_parity.py` — 0 falhas (pré-fix: 8).
- `python3 -I tests/check_repo.py` — all checks passed.
- `python3 tools/sync_shared.py --check` — shared copies in sync.
- `bash plugins/media-repair/evals/check.sh` — 6 checks ok, 0 failures.
- `python3 -I plugins/media-repair/tests/run_tests.py` — 0 failures.
- privacy grep no diff — vazio.
- `claude plugin validate plugins/media-repair` / `.` — passar (warnings
  pré-existentes de author/ícone, se houver).

## Referências

- `plan/research/EVALS-CORE-FULL-RUN-373.md` (falha original e custos).
- `plan/research/EVALS-GRADER-PARITY-372.md` (clone standalone e graders).
- `.github/workflows/evals.yml`, `plan/SKILL-EVALS-SPEC.md`.
- Card #409; precedente #359 (`t-convert` `trigger-quality` determinístico).
