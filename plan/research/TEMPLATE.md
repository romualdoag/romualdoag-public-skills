# S0X - <title> | Status: research only, no code/weights/installs | Date: YYYY-MM-DD | Tier: M (requires L review)
Labels: [V] verified (fetch/hash local) / [R] reported upstream / [E] estimate / [?] not found

## 1. Constraints (from AGENTS.md + HANDOFF/DECISIONS)
## 2. Candidates (table: output, licence code/weights, size, ONNX, input, maintenance) + notes
## 3. Recommendation (primary + 2nd opinion + fallback + rejected + licence disclosure)
## 4. Thresholds/combination (rules + values marked "provisional for S04-style calibration")
## 5. Sampling/aggregation + cost[E] + declared blind spots
## 6. Footprint (per-Python versions, wheel sizes, extra deps)
## 7. Pinning table (URL + bytes + SHA-256 + licence; moving ref? commit SHA? locally verified?)
## 8. Risks (incl. ethics/CSAM stop-and-report, bias, supply chain)
## 9. Next-step proposal (numbered tasks for implementer)
## 10. Sources (direct URLs)

Rules: weights never in repo (temp outside tree); no NSFW dataset downloads (synthetic + audit lane with consent); no CSAM payload in text; int8/fp32 drift measured before pinning; L review before download.
