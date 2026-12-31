# SCF rolling summaries (experimental)

SCF rolling summaries are an opt-in way to carry a compact account of a long coding session forward without ending or replacing the saved session. They are intended for the local llama.cpp setup. The saved transcript can grow beyond the model's physical context window; the model still sees only the tokens selected for each request.

Add this to the shared Codex-SCF `config.toml` used by the relevant WSL distro(s):

```toml
[scf_rolling_summary]
enabled = true
trigger_delta_tokens = 8192
summary_max_tokens = 2048
tail_budget_tokens = 13000
request_cap_tokens = 377000
```

The table's values are defaults; omitting the section or leaving `enabled = false` preserves ordinary compaction. Enabling this feature requires a model provider whose base URL has a loopback host (`localhost`, `127.0.0.1`, or another loopback address). Enabling it with a cloud provider is rejected during configuration loading; leave it disabled in cloud profiles to use ordinary compaction.

| Setting | Meaning |
| --- | --- |
| `trigger_delta_tokens` | Approximate new-history interval between rolling summary checkpoints (8,192 by default). |
| `summary_max_tokens` | Requested summary length (2,048 by default); an overlong answer is truncated using Codex's token estimate. This is not a hard model-generation limit. |
| `tail_budget_tokens` | Budget for the latest summary, recent history and incoming prompt near the end of a request (13,000 by default). |
| `request_cap_tokens` | Approximate cap for projected history items before old complete turns are excluded from the model request (377,000 by default). It does not count every tool schema or protocol token. The saved transcript is not deleted. |

The defaults reserve approximately 2K tokens for a summary, 8K for changes since that summary, and at least 1K for the next prompt, with further margin inside the 13K tail budget. A new checkpoint summarizes the previous tagged summary together with later conversation and is appended to the canonical transcript. Earlier checkpoints and turns remain in the saved session, but may be omitted from later model requests under the request cap.

The llama.cpp server's `-c 36864` is the **physical** context limit for one inference. The 377K request cap is a **logical/request-side** limit, not a 377K model context or a promise of 377K-token recall. With the local patched server's `--keep 8192`, prompt intake and context shift retain a prefix and recent tail, discarding middle tokens when necessary. The 13K budget is designed to keep a fresh checkpoint in that tail; it is **not a hard guarantee**. Codex token estimates and the server's tokenizer can differ, and a single unusually large prompt, tool result, or metadata block can exceed the planned tail. Keep exact facts in files, diffs and tests so the agent can reread them instead of relying solely on lossy summaries.

Before relying on this for a long task, verify that the intended local provider is selected, the server reports `-c 36864` and `--keep 8192`, and a checkpoint appears after roughly 8K new tokens. Then continue past one more checkpoint and ask the agent to recall a decision from the first interval and cite the current file or test that confirms it. Check the server logs for prompt truncation and the retained-tail size, and compare output quality and latency with the feature disabled. Do not copy these settings to cloud profiles expecting the same server-side behavior.

If configuration validation fails, use positive integer limits with `summary_max_tokens + trigger_delta_tokens + 1024 <= tail_budget_tokens < request_cap_tokens`.
