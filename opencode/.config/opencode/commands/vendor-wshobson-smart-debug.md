---
description: Investigate a failure read-only and propose a focused fix and validation.
agent: debugger
subtask: true
---

Investigate the reported failure using available, authorized evidence:

$ARGUMENTS

Establish the symptom, expected behavior, impact, and relevant recent changes.
Compare plausible causes using the smallest permitted read-only observations
or experiments that distinguish them. Keep this investigation read-only; do
not edit files or dispatch agents. Use external observability evidence only
when explicitly in scope and available through an approved integration. Do not
assume access to credentials or monitoring, or invent confidence percentages.

## Output

1. **Issue summary:** Symptom and impact.
2. **Root cause:** Evidence for a confirmed cause or remaining hypotheses.
3. **Fix proposal:** Smallest justified change and relevant risks.
4. **Validation plan:** Focused checks and what they would establish.
5. **Prevention:** Measures when justified.
