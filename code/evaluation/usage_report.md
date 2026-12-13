# Token usage and cost report

Run: final full-dataset run that produced the submitted `output.csv`
(`python3 code/main.py`, 500 scored requests from `dataset/marketing_requests.csv`).

| Provider | Model | Model calls | Input tokens | Output tokens | Total tokens | Est. cost (USD) |
| --- | --- | --- | --- | --- | --- | --- |
| none (deterministic agent) | n/a | 0 | 0 | 0 | 0 | 0.00 |
| **Overall** | | **0** | **0** | **0** | **0** | **0.00** |

- Requests in run: 500
- Average tokens per request: 0
- Estimated cost per request: USD 0.00
- Wall-clock runtime: under 1 second on a single CPU core; no network calls.

The campaign agent is a deterministic tool-using planner: every step (brief and
scope retrieval, cutoff filtering, metric calculation, A/B arm analysis, video
segment inspection, test pricing and allocation) runs as Python over the
supplied SQLite and Markdown files. No language model is called at run time,
so the run is fully reproducible and costs nothing beyond local compute.
Each case's `model_calls` field in `code/traces/output_traces.jsonl` is `0`.

The coding assistant used to *build* the solution (Claude Code) is not part of
the scored run; its sessions are exported separately in `chat_transcript.zip`.
