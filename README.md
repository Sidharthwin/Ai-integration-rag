# Drive RAG

Ask questions about the documents in a Google Drive folder. The service syncs PDFs, Google Docs, Word files and text files, indexes them, and answers with the file names it used.

```
POST /ask  {"query": "What is the hotel limit for grade G7 in a Tier 2 city?"}

{"answer": "Grade and city tier: G7, Tier 2; Hotel (INR): 6400; Meals (INR): 1450; Local travel (INR): 1020",
 "sources": ["Travel_Expense_Policy.pdf"], ...}
```

More examples are in [docs/sample_outputs.md](docs/sample_outputs.md).

## Demo Video Link -:
Link -> https://drive.google.com/file/d/1Xlqb9Vs4u8OJ4TN29W58uoLm_9XM84yO/view?usp=sharing

## Try it without Google (2 minutes)

You need Python 3.11 or newer. Tesseract is needed only for scanned PDFs (`apt install tesseract-ocr`, `brew install tesseract`, or the [Windows installer](https://github.com/UB-Mannheim/tesseract/wiki)).

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # Windows: copy .env.example .env
```

Set `DRIVE_SOURCE=local` in `.env`, then:

```bash
uvicorn app.api.main:app
```

Open http://127.0.0.1:8000, select **Sync Drive**, then ask a question. The API can be tried at http://127.0.0.1:8000/docs. This uses the fictional company in `sample_data/`.

## Connect Google Drive

Set `DRIVE_SOURCE=gdrive` and `DRIVE_FOLDER_ID` (paste the folder's URL). Then pick one way to sign in. Both ask for read-only access.

**Service account (recommended)**

1. In [Google Cloud Console](https://console.cloud.google.com), create a project and enable the **Google Drive API**.
2. Go to IAM & Admin > Service Accounts and create one. It needs no project roles.
3. Under its Keys tab, add a JSON key and save the file as `secrets/service_account.json`.
4. Copy the account's email address and share the Drive folder with it as **Viewer**.

**OAuth (sign in as yourself)**

1. Create the project and enable the Drive API as above.
2. Set up the OAuth consent screen and add yourself as a test user.
3. Create an OAuth client of type **Desktop app** and save its JSON as `secrets/oauth_client.json`.
4. Set `GOOGLE_AUTH_MODE=oauth` and run `python -m scripts.authorize_drive`.

While the consent screen is in testing mode, Google expires this sign-in after 7 days and you have to run step 4 again.

## Add an LLM

With no LLM set, the service quotes the best matching passage. That is reliable for direct questions, but it can't rephrase, combine documents, or handle questions worded very differently from the text ("Can I get my money back?").

Any OpenAI-compatible API works. Set `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL`; `.env.example` lists addresses for Gemini, OpenAI, Groq and Ollama. Retrieved text is sent to that provider, so use Ollama if documents must stay on your machine.

## Web page

The server also serves a page at `/` (plain HTML, CSS and JavaScript in `app/web/`, nothing to build):

- Each answer shows the passages it came from. Lines whose wording matches the answer are highlighted.
- Select a folder or file on the left to search only that.
- Files that couldn't be indexed are listed with the reason.
- If `ADMIN_API_KEY` is set, the page asks for it when you sync (unless `SYNC_NEEDS_KEY=false`). It is kept only for that browser tab.

Each question is answered on its own; earlier questions aren't used as context.

## API

| Endpoint | What it does |
|---|---|
| `POST /sync-drive` | Sync the folder and return a report. `?background=true` returns at once, `?force=true` processes every file again |
| `GET /sync-drive/status` | State and report of the last sync |
| `POST /ask` | Answer a question |
| `GET /documents` | Every file, with its status and the reason if it was skipped |
| `GET /health` | Whether the index is ready |

`/ask` takes optional filters:

```json
{"query": "refund window", "top_k": 5,
 "filters": {"folders": ["Policies"], "file_names": [], "doc_ids": [], "include_superseded": false}}
```

The response has `answer` and `sources`, plus `found`, `mode` (`llm` or `quote`), `citations` with page and snippet, `warnings` and `cached`.

When `ADMIN_API_KEY` is set, syncing needs it in the `X-API-Key` header. The same key unlocks restricted folders. Set `SYNC_NEEDS_KEY=false` to sync without it while restricted folders stay locked. If `ADMIN_API_KEY` isn't set, anyone who can reach the server can sync, and nobody can read restricted folders.

## Architecture

```
Google Drive
    |  connectors/   list folders recursively, download, export Google Docs as DOCX
    v
processing/          parse (+ OCR), clean, chunk, read version and effective date
    v
embedding/           batch embed; chunks that haven't changed reuse their vectors
    v
search/              SQLite (documents, chunks, vectors) -> FAISS + BM25 in memory
    v
llm/                 answer from the retrieved chunks, or quote them
    ^
api/  services/      FastAPI endpoints; sync and ask logic
    ^
web/                 the page served at /
```

**Chunking.** Chunks follow headings. Short neighbouring sections are merged and long ones are split between sentences. Each table row is stored with its column names, so a number keeps its meaning even when the table continues on the next page.

**Search.** FAISS finds text with a similar meaning and BM25 finds exact words such as `SOP-SEC-014`. The two rankings are combined. Permission and metadata filters run before ranking.

**Incremental sync.** Files are compared by Drive's checksum (Google Docs by modified time). A rename or move updates the details without a download. If listing the folder fails partway, the sync stops and nothing is deleted.

**Caching.** Embeddings are reused by chunk text. Answers are cached per question, filters and access level, and any change to the index clears them.

**Why FAISS and not OpenSearch.** One process with a few thousand documents doesn't need a search cluster. SQLite keeps the data and FAISS is rebuilt from it in memory. `search/` is the only package that would change to move to OpenSearch.

## Edge cases

| Case | What happens |
|---|---|
| Two versions of a policy | The newest version already in effect is used. Ask about "2024", or set `include_superseded`, for old ones |
| Version with a future date | Ignored until that date |
| Identical copies | One is used, preferring files outside `Archive` and without "copy" in the name |
| Text in a document that gives orders to an AI | Removed at sync and reported. The LLM prompt also treats documents as data |
| Files under a restricted folder | Never searched, listed or sent to the LLM without the admin key |
| Answer isn't in the documents | Says so and returns no sources |
| A code, grade or year that doesn't exist ("grade G15") | Says so, and doesn't return the nearest row (without an LLM) |
| Scanned PDF | Read with OCR. If Tesseract is missing, it is reported and retried next sync |
| Locked, corrupt, empty, too large or unsupported file | Skipped with a reason. The rest of the sync continues |
| Text files that aren't UTF-8 | UTF-16, UTF-32 and Windows-1252/Latin-1 are detected |
| File replaced by a broken one | The old text is removed, since it no longer matches Drive |
| Download fails | The previous version stays searchable and the download is retried next sync |
| Rate limits and Google server errors | Retried with increasing delays |
| Two syncs at once | The second gets HTTP 409 |
| LLM is down | The answer is quoted from the documents, with a warning |
| LLM states a number that isn't in the documents | The answer carries a warning |

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The Drive tests run Google's client library against a simulated Drive API, so they need no account. They cover every sample question and the edit, rename and delete steps in `sample_data/sync_changes/INSTRUCTIONS.txt`.

To record answers from your own running server:

```bash
python -m scripts.ask_samples > docs/sample_outputs.md
```

## Docker

```bash
docker compose up --build
```

Inside Docker, `localhost` is the container. To use Ollama on your machine, set `LLM_BASE_URL=http://host.docker.internal:11434/v1`.

## Limits

- Restricted folders follow `RESTRICTED_FOLDERS`, not each person's Drive permissions. There are two levels: with the admin key and without.
- Run one server process. The sync lock and the caches are held in memory.
- The default embedding model is small and English-focused. For better matching, install `requirements-minilm.txt` and set `EMBEDDING_BACKEND=sentence-transformers`, then sync again.
- Google Sheets, Slides, images and Drive shortcuts are listed as skipped.
- Pattern matching can't catch every prompt injection, so review who can add files to the folder.
