# Files for "Could a bolt-on indexer make Qwen3.8-27B's long context cheaper?"

Scripts as run on 2026-12-04/05 (BF16 Qwen/Qwen3.8-27B, transformers, one NVIDIA DGX Spark).

- `probe_attn.py` — step 1: for sampled queries, the share of each head's attention that a shared top-K block pick keeps
  (oracle pick, and a pick taken from the previous full-attention layer).
  `python3 probe_attn.py MODEL_DIR 64 prose.txt:131072:prose-128k.json`
- `sparse_loss.py` — step 2: next-token loss with the pick applied on all 16 full-attention layers.
  `python3 sparse_loss.py MODEL_DIR out prose.txt:131072:dense,oracle128,oracle256,prev128`
  At 262,144 tokens use chunked prefill and the `full` baseline (not `dense`, see the post):
  `CH=4096 QC=128 python3 sparse_loss.py MODEL_DIR out prose.txt:262144:full,oracle256,oracle128,prev128`
- `s2_table.py` — the step 2 table, including the long-range (copyable only from far back) tokens.

Texts are not included: prose = many research papers concatenated, code = transformers modeling_*.py files concatenated.
