# PaperRAG local API

Default base URL: `http://127.0.0.1:8765`

- `GET /health`: readiness plus paper and chunk counts.
- `GET /papers`: list indexed paper metadata; optional query parameter `library_id`.
- `GET /pdf/{paper_id}`: stream an indexed PDF inline; arbitrary filesystem paths are not accepted.
- `POST /search`: body `{"query":"...","top_k":8,"library_id":"optional","source_paths":["optional exact paths"]}`; does not call the LLM.
- `GET /v1/models`: OpenAI-compatible model list.
- `POST /v1/chat/completions`: OpenAI-compatible grounded answer; supports SSE streaming.
- `GET /api/setup/state`: configuration and indexing progress.
- `GET /workbench`: integrated library tree, PDF reader, and grounded chat.
- `POST /api/workbench/chat`: same grounded streaming response with optional `paper_ids` for a strict one- or multi-paper scope.

`GET /v1/models` returns `paper-rag-all` plus one `paper-rag-lib-<id>` entry per named library. The configured Chatbox provider supplies the local bearer token automatically. Never request, display, or copy the encrypted upstream API key from the PaperRAG configuration directory.

The chat endpoint always retrieves within the model-selected library scope before calling the configured OpenAI-compatible upstream model. Treat its appended `Sources` section as the auditable evidence list.

Chat directives `#列出论文`, `#论文 "..."`, and `#对比 "..." | "..."` are processed locally. Single-paper and comparison directives resolve exact or unique partial filename/title matches and pass exact `source_path` filters into both dense and lexical retrieval. Ambiguous or missing selectors return a local diagnostic without calling the upstream model.
