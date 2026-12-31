<div align="center">

# Holkar

**An AI career workspace that tracks your job applications, reads your résumés and JDs, and answers questions about your own search.**

[![Live Demo](https://img.shields.io/badge/Live_Demo-Render-46E3B7?style=for-the-badge&logo=render&logoColor=white)](https://chatbot-b94m.onrender.com/)
[![License](https://img.shields.io/badge/Status-Active-success?style=for-the-badge)](#)

![Python](https://img.shields.io/badge/Python-3.14+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-61DAFB?logo=react&logoColor=black)
![LangGraph](https://img.shields.io/badge/LangGraph-1C3C3C?logo=langchain&logoColor=white)
![Gemini](https://img.shields.io/badge/Gemini_2.5_Flash-4285F4?logo=googlegemini&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL_+_pgvector-4169E1?logo=postgresql&logoColor=white)

[Live Demo](https://chatbot-b94m.onrender.com/) · [API Docs](#-api-reference) · [Getting Started](#-getting-started) · [Roadmap](#-roadmap)

</div>

<!-- Add a screenshot or demo GIF here, e.g. ![Holkar demo](docs/demo.gif) -->

---

## Table of Contents

- [Overview](#-overview)
- [Highlights](#-highlights)
- [Features](#-features)
- [Architecture](#-architecture)
- [Getting Started](#-getting-started)
- [API Reference](#-api-reference)
- [Project Structure](#-project-structure)
- [Deployment](#-deployment)
- [Roadmap](#-roadmap)
- [Tech Stack](#-tech-stack)

---

## Overview

Holkar is a full-stack job application tracker and AI career assistant built with **FastAPI, React, PostgreSQL and LangGraph**. Named after Queen Ahilyabai Holkar of Indore — a Holkar queen of India remembered for wise, people-first leadership. Users can:

- Chat with a stateful agent (**Gemini 2.5 Flash**, with an optional local Ollama fallback) that remembers them across conversations, streamed live over SSE (thinking deltas, tool status, charts, web sources)
- Upload résumés and job descriptions and ask questions grounded in those documents
- Track applications in a built-in tracker UI (search, status filter/edit, CSV export) and generate charts from them
- Connect Gmail just-in-time (read-only OAuth) when the agent needs to search your mail — no background sync, no stored mail beyond the refresh token
- Research companies on the web (Tavily) for interview prep
- Use the same agent tools from any MCP client (Claude Desktop, Cursor, etc.) through the authenticated streamable-http MCP endpoint at `/mcp`

Everything lives in a single PostgreSQL database (users, threads, memories, applications, vectors and agent checkpoints). There is no separate vector DB.

---

## Highlights

| Area | What was built | Result |
|---|---|---|
| **Performance** | Moved UI chat history into a `chat_threads.messages` JSONB column, instead of deserializing LangGraph `PostgresSaver` checkpoints on every thread switch. Legacy threads are backfilled lazily on first open. | Thread load **~3.5s → ~0.7s** (text threads) |
| **Google Sign-In** | ID-token verification with audience checking and JWT cookie merge against existing local accounts. | One-click sign-in on login / sign up |
| **Embeddings** | Throttled `gemini-embedding-001` (768-dim) ingestion in batches of 80 chunks via `embed_documents`. | Stays inside Gemini's 100 RPM free-tier limit (no 429s) |
| **Analytics** | Chart tool built on PostgreSQL, Pandas, Matplotlib and Seaborn that renders PNGs and serves them through FastAPI `StaticFiles`. | Charts appear inline in chat |
| **Just-in-time Gmail** | `search_gmail_emails` tool returns a sentinel when no refresh token is stored; the stream handler converts it to a `connect_gmail` SSE event and the UI renders an inline permission card linking to the OAuth flow. | Gmail is connected only when needed, read-only |

**Thread load times** (measured on localhost against Neon, so they include the India-to-DB round trip):

| Thread type | Load time |
|---|---|
| Text only | ~0.7s best, ~1s worst |
| With image | ~1.5s |
| 70+ page PDF | 4s on first open (lazy backfill), then ~1.8s |

---

## Features

<details>
<summary><b>Authentication and account management</b></summary>

- Email signup with a 4-digit OTP sent through Brevo, plus Google Sign-In (`POST /auth/google`, ID-token verification merged against existing local accounts)
- JWT auth in HTTP-only cookies (`SameSite=Lax`, `Secure` in production)
- Login, logout and full account deletion

</details>

<details>
<summary><b>Multi-thread chat workspace</b></summary>

- Persistent, independent conversation threads backed by LangGraph checkpoints
- Sidebar thread switching, message retry and file attachments
- Markdown rendering with inline chart previews
- Live SSE streaming (`POST /chat/stream`): `thinking` deltas, `tool_status`, `tool_start`/`tool_end` (web sources), `chart`, `connect_gmail`, then a final `complete` event
- Inline **Connect Gmail** permission card on the assistant message when the agent needs mail access; success toast via `?gmail=connected` (param cleaned with `history.replaceState`)

</details>

<details>
<summary><b>Application tracker</b></summary>

- In-app table (`/api/applications`): search, status filter, inline status edits, delete, CSV export
- Agent tools log, update (bulk), delete and summarize applications; dedupe/merge logic in `job_application_merge.py`

</details>

<details>
<summary><b>Document library and RAG</b></summary>

- Upload, list and delete PDF and TXT documents
- Chunking, batch embedding and semantic retrieval with `pgvector`
- User-scoped indexing and retrieval
- Automatic summarization of uploads into long-term memory

</details>

<details>
<summary><b>Long-term user memory</b></summary>

- Stores explicit preferences and document summaries in `user_memories`
- Injects relevant memories into the agent's system prompt
- Save and delete memories through agent tools

</details>

<details>
<summary><b>Remote MCP server</b></summary>

- Streamable-http MCP server mounted at `/mcp` (`src/mcp_server.py`), registered in the FastAPI lifespan and path-rewritten so clients can use `/mcp` directly (no 307 redirect)
- Same HS256 JWT as the REST routes: `Authorization: Bearer <token>` or the `access_token` cookie; missing/invalid auth returns `401`
- Exposes the 12 agent tools (including `search_gmail_emails`); the internal `config` argument is hidden from MCP schemas and `user_id` is injected from the authenticated request
- Stateless, per-request authentication, no default-user fallback
- DNS-rebinding protection with explicit allowed hosts (`holkar.srijangupta.site`, `chatbot-b94m.onrender.com`, localhost); unknown hosts get `421`, bad origins get `403`

</details>

### Agent tools

| Tool | What it does |
|---|---|
| `search_career_documents` | Semantic search across résumés, cover letters and JDs, with optional filename filter |
| `analyze_jd_match` | Compares an indexed résumé with a job description and surfaces skill gaps |
| `generate_interview_questions` | Role-specific and stack-specific interview questions |
| `log_job_application` | Creates or updates a tracked application |
| `get_job_application` | Lists applications with status filter, days elapsed and suggested next step |
| `plotly` | Charts for status, companies, sources and timelines (rendered with Matplotlib and Seaborn) |
| `tavily_web_search` | Web research with source citations (rendered as source chips in chat) |
| `search_gmail_emails` | Read-only Gmail search (interviews, offers, recruiter replies); emits a `connect_gmail` SSE event via the UI card when Gmail is not yet connected |
| `delete_job_applications` / `bulk_update_applications` | Filtered deletion and bulk status/field updates of tracked applications |
| `save_user_memories` | Saves relevant facts and preferences |
| `delete_user_memories_tool` | Deletes stored memories on request |

---

## Architecture

```mermaid
flowchart TD
    UI["React + Vite frontend"] -->|"HTTP + auth cookie"| API["FastAPI<br/>src/chatbot/api.py"]

    API --> DB[("PostgreSQL (Neon)<br/>users, chat_threads (JSONB cache)<br/>user_memories, job_applications<br/>processed_emails, document_chunks")]
    API --> Static["StaticFiles /charts<br/>generated PNGs"]
    API --> Agent["LangGraph agent<br/>llmchatbot ⇄ tools"]
    API --> RAG["RAG pipeline"]
    API --> Gmail["Gmail OAuth (read-only)<br/>/auth/gmail/connect → callback<br/>refresh token on User row"]
    MCPClient["MCP client<br/>(Bearer JWT / auth cookie)"] -->|"streamable-http /mcp"| MCP["MCP server<br/>src/mcp_server.py"]
    MCP --> Tools

    Agent --> LLM["Gemini 2.5 Flash<br/>(optional Ollama fallback)"]
    Agent --> CP[("PostgresSaver<br/>checkpoints")]
    Agent --> Tools["Tools: RAG, tracker, memory, charts,<br/>Tavily web search, Gmail search"]
    Agent -.->|"SSE events: thinking, tool_status,<br/>tool_start/end, chart, connect_gmail, complete"| UI

    Tools -->|"no token? sentinel"| Gmail
    RAG --> Emb["gemini-embedding-001<br/>768 dims, batched"]
    Emb --> DB
```

The agent is a small state graph, `llmchatbot → tools → llmchatbot`, with a conditional edge that only routes through tools when the model asks for one. Every operation (threads, memories, vectors, applications) is scoped to the authenticated user.

**Streaming:** `POST /chat/stream` runs the graph in a worker thread with a `_ToolEventHandler` callback that pushes events onto an asyncio queue; the endpoint forwards them as SSE and, on the `complete` event, persists the assistant message (including `chart_urls`, `sources`, `gmail_connect_url`) to the `chat_threads.messages` JSONB cache. The non-streaming `POST /chat` returns the same reply in one JSON response.

**Gmail (just-in-time):** `search_gmail_emails` (`src/chatbot/gmail_tool.py`) uses the user's stored refresh token. With no token it returns a `CONNECT_GMAIL:/auth/gmail/connect` sentinel; the tool-end handler turns that into a `connect_gmail` SSE event and the frontend renders a Connect Gmail card that redirects to the OAuth flow. The callback stores the refresh token and redirects back to `FRONTEND_URL?gmail=connected`.

---

## Getting Started

### Prerequisites

- Python 3.14+ and [uv](https://docs.astral.sh/uv/)
- Node.js 18+
- Google AI Studio API key
- PostgreSQL with the `pgvector` extension (Neon's free tier works)
- Brevo API key and a verified sender email for OTP delivery
- *Optional:* [Ollama](https://ollama.com/) with `qwen2.5:7b` for a local LLM fallback

### 1. Install dependencies

```bash
uv sync
```

### 2. Prepare PostgreSQL

Enable the extension once (Neon SQL editor or your own database):

```sql
CREATE EXTENSION IF NOT EXISTS vector;
```

Or run it locally with Docker:

```bash
docker run --name holkar-pg \
  -e POSTGRES_PASSWORD=postgres \
  -p 5432:5432 \
  -d pgvector/pgvector:pg17

docker exec holkar-pg \
  psql -U postgres \
  -c "CREATE EXTENSION IF NOT EXISTS vector;"
```

### 3. Configure environment variables

Copy `.env.example` to `.env`:

```bash
GOOGLE_API_KEY=your-gemini-api-key
JWT_SECRET_KEY=replace-with-a-long-random-string
DATABASE_URL=postgresql://user:password@host/db?sslmode=require

BREVO_API_KEY=your-brevo-api-key
SMTP_EMAIL=verified-sender@example.com

ENV=production

# Google Sign-In (OAuth 2.0 Web client ID; served to the frontend via GET /config)
GOOGLE_CLIENT_ID=your-google-oauth-client-id.apps.googleusercontent.com

# Gmail read-only OAuth (just-in-time connect; same Google Cloud OAuth client)
GOOGLE_CLIENT_SECRET=your-google-oauth-client-secret
GOOGLE_REDIRECT_URI=http://localhost:8000/auth/gmail/callback
FRONTEND_URL=http://localhost:5173

# Web search tool
TAVILY_API_KEY=your-tavily-api-key

# Optional: Google Sheets import
GOOGLE_APPLICATION_CREDENTIALS=credentials/google-sheets-service-account.json
```

> **Notes**
> - `DATABASE_URL` accepts `postgres://` and `postgresql://` and is normalized to the psycopg driver.
> - Legacy `GEMINI_API_KEY` and `SECRET_KEY` still work as fallbacks.
> - Set `ENV=production` on HTTPS hosts to enable `Secure` cookies.
> - Gmail credentials (`GOOGLE_CLIENT_SECRET` etc.) are only needed for the just-in-time Gmail connect flow; Sheets credentials only for the importer.

### 4. Import existing applications from Google Sheets *(optional)*

`scripts/import_tracker.py` reads the `Applications` tab (headers on row 4: Company, Role, Status, Role Track, Source, Date Applied, Contact / Referral, Follow-up Date, Job Link, Notes) and upserts on `(user_id, company, role)`, so re-running is safe.

```bash
uv run python scripts/import_tracker.py --user-id <username>
```

### 5. Build the frontend and start the server

```bash
cd frontend && npm install && npm run build && cd ..

uv run uvicorn src.chatbot.api:app --host 0.0.0.0 --port 8000 --reload
```

| | URL |
|---|---|
| App | http://127.0.0.1:8000 |
| API docs | http://127.0.0.1:8000/docs |

For frontend hot reload, run `npm run dev` inside `frontend/`. Vite serves on `http://localhost:5173` and proxies API calls to FastAPI.

---

## API Reference

| Method | Endpoint | Auth | Description |
|---|---|:---:|---|
| `GET` | `/` | — | Serves the built React app |
| `GET` | `/health` | — | Health check |
| `GET` | `/charts/{chart_id}` | — | Serves generated chart PNGs |
| `POST` | `/signup` | — | Creates an account and sends an OTP email |
| `POST` | `/verify-otp` | — | Verifies the OTP and sets the auth cookie |
| `POST` | `/login` | — | Logs in and sets the JWT cookie |
| `GET` | `/config` | — | Public runtime config (Google OAuth client ID) |
| `POST` | `/auth/google` | — | Verifies a Google ID token and sets the JWT cookie |
| `POST` | `/logout` | — | Clears the auth cookie |
| `GET` | `/me` | 🍪 | Current user |
| `POST` | `/chat` | 🍪 | Sends a message (optional attachment); returns the agent reply and chart URL |
| `POST` | `/chat/stream` | 🍪 | Streaming chat (SSE): `thinking`, `tool_status`, `tool_start`/`tool_end`, `chart`, `connect_gmail`, `complete` |
| `GET` | `/api/applications` | 🍪 | Lists tracked applications |
| `PATCH` | `/api/applications/{app_id}` | 🍪 | Updates an application (e.g. status) inline |
| `DELETE` | `/api/applications/{app_id}` | 🍪 | Deletes a tracked application |
| `POST` | `/mcp` | 🔑/🍪 | Streamable-http MCP endpoint; exposes the agent tools as MCP tools |
| `GET` | `/auth/gmail/connect` | 🍪 | Starts read-only Gmail OAuth (user id passed as `state`) |
| `GET` | `/auth/gmail/callback` | — | Exchanges the code, stores the refresh token, redirects to `FRONTEND_URL?gmail=connected` |
| `POST` | `/library/upload` | 🍪 | Uploads, chunks, embeds and indexes a PDF or TXT file |
| `GET` | `/library` | 🍪 | Lists the user's indexed documents |
| `DELETE` | `/library/{filename}` | 🍪 | Removes a document and its vector chunks |
| `POST` | `/threads` | 🍪 | Creates a conversation thread |
| `GET` | `/threads` | 🍪 | Lists the user's threads |
| `DELETE` | `/threads/{thread_id}` | 🍪 | Deletes a conversation thread |
| `GET` | `/history/{thread_id}` | 🍪 | Conversation history, including chart URLs |
| `POST` | `/charts` | 🍪 | Stores a client-generated chart image |
| `DELETE` | `/charts/{chart_filename}` | 🍪 | Deletes a generated chart image |
| `DELETE` | `/user/{user_id}` | 🍪 | Deletes the account and all associated records |

🍪 = requires the `access_token` cookie. 🔑 = requires an `Authorization: Bearer <token>` header (the auth cookie is also accepted).

---

## Project Structure

```text
.
├── app.py                        # Deployment entrypoint
├── Dockerfile                    # Multi-stage Node + Python build
├── pyproject.toml / uv.lock      # Python dependencies
├── requirements.txt              # Hugging Face Spaces dependencies
├── .env.example                  # Environment template
├── generated_charts/             # Runtime chart images (gitignored)
│
├── scripts/
│   └── import_tracker.py         # Google Sheets → PostgreSQL importer
│
├── frontend/
│   ├── vite.config.js            # Vite config and API proxy
│   └── src/
│       ├── App.jsx               # Session restore and routing
│       ├── api.js                # API wrappers
│       ├── components/           # AuthScreen, OtpScreen, ChatScreen (chat, tracker, profile), Landing, demo
│       └── utils/                # Markdown renderer, text/chart normalization, analytics
│
├── src/
    ├── mcp_server.py             # Authenticated streamable-http MCP server at /mcp
    └── chatbot/
        ├── api.py                # Routes, auth, Google Sign-In
        ├── config.py             # Environment configuration
        ├── database.py           # SQLAlchemy engine and sessions
        ├── date_utils.py         # Application date normalization
        ├── job_application_merge.py  # Dedupe and merge logic
        ├── model.py              # SQLAlchemy models
        ├── llm_model.py          # LangGraph agent, SSE event handler, LLM fallback
        ├── gmail_tool.py         # Read-only Gmail search tool (JIT connect sentinel)
        ├── memory.py             # Long-term user memory
        ├── chat_errors.py        # Chat error payload mapping
        ├── checkpoint_pruning.py # LangGraph checkpoint cleanup
        └── llm/
            ├── rag.py            # Chunking, embeddings, pgvector retrieval
            └── tools.py          # RAG, JD match, tracker, memory, chart, web-search tools

└── tests/                        # pytest: chat errors, checkpoint pruning, job-application merge
```

---

## Deployment

Runs anywhere that can reach your Postgres database: [Render](https://render.com/), [Railway](https://railway.com/), [Fly.io](https://fly.io/) or a [Hugging Face Space](https://huggingface.co/spaces) (Gradio Blank SDK, `app.py` entrypoint on port `7860`). Docker is supported.

**Start command**

```bash
uvicorn src.chatbot.api:app --host 0.0.0.0 --port $PORT
```

**Environment variables**

| Variable | Purpose |
|---|---|
| `GOOGLE_API_KEY` | Gemini 2.5 Flash and embeddings |
| `DATABASE_URL` | PostgreSQL connection string (pgvector enabled) |
| `JWT_SECRET_KEY` | Signs JWT auth cookies |
| `BREVO_API_KEY` | OTP email delivery |
| `SMTP_EMAIL` | Verified sender address |
| `GOOGLE_CLIENT_ID` | Google Sign-In *and* Gmail OAuth client ID (served to the frontend at runtime via `GET /config`) *(optional)* |
| `GOOGLE_CLIENT_SECRET` / `GOOGLE_REDIRECT_URI` / `FRONTEND_URL` | Gmail read-only OAuth flow *(optional)* |
| `TAVILY_API_KEY` | Web search tool *(optional)* |
| `MCP_ALLOWED_HOSTS` | Extra comma-separated hosts allowed on the `/mcp` transport (`:*` suffix allowed), in addition to the built-in production and localhost hosts *(optional)* |
| `ENV` | `production` enables `Secure` cookies on HTTPS |
| `LANGSMITH_TRACING` / `LANGSMITH_API_KEY` | LangSmith tracing *(optional)* |

---

## Roadmap

- [ ] **Chart polish:** month/week grouping in the chart tool
- [ ] **Token-aware chunking** instead of fixed-word splitting
- [ ] **Auth throttling:** rate limiting on `/signup` and `/verify-otp`
- [ ] **CI:** run the existing `tests/` suite on every push

---

## Tech Stack

| Category | Technologies |
|---|---|
| Backend | Python, FastAPI, SQLAlchemy |
| MCP | MCP Python SDK (streamable-http, Bearer JWT auth) |
| Frontend | React, Vite |
| Agent framework | LangGraph, LangChain, LangSmith |
| LLM | Gemini 2.5 Flash, Ollama (optional) |
| Embeddings and vectors | `gemini-embedding-001`, PostgreSQL, pgvector |
| Data and charts | Pandas, NumPy, Matplotlib, Seaborn |
| Auth | JWT cookies, Brevo OTP |
| Integrations | Google Sign-In, Gmail (read-only, just-in-time), Google Sheets, Tavily web search |
| Deployment | Docker, Render, Railway, Fly.io, Hugging Face Spaces |
