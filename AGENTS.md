# V3 benchmark development

Work in the independent V3 repository. Keep the V1/V2 baselines and original SWE-sweep source intact. The pipeline reference is methodological evidence. Do not execute its production defaults or copy its benchmark tasks.

For each candidate, document upstream issue or observation provenance, scope of public benchmark overlap review, and the public requirement exercised by every hidden criterion. Keep candidate workspaces independent of reference solutions, scoring rules, and past attempts. Run CPU-only controls in offline environments and use a separate verifier environment. Store trial infrastructure failures as evidence and keep normal failures.

Freeze task and runtime hashes before the matched comparisons. Use the same agent, system instruction, terminal tool, wall-clock limit, turn limit, and output-token settings for both models. Require the serving API to return deepseek-v4.1-flash-1017 for DeepSeek. Preserve normal failed attempts, model metadata, public actions and responses, artifacts, and verifier evidence. Trigger a new version and rerun if the evaluated contract changes.
