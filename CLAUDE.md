# CLAUDE.md — IDM AI Template Builder

Guidance for AI assistants (and humans) working in this repo. Keep it accurate: when you change how the app is built, run, or structured, update this file in the same commit.

> **Note:** `README.md` is partially out of date (it mentions Flask, port 5000, `python main.py`, Axios). This file reflects the **actual** code. Trust CLAUDE.md over README.md where they disagree.

---

## 1. What this application does

A web tool for **filling Infor M3 IDM Word templates from M3 structure XML**, with an AI assistant to edit field values in natural language.

The core workflow:

1. **Upload two files:**
   - A **structure XML** — an Infor M3 `M3OutDocument` XML that holds the data/field values (root element **must** be `M3OutDocument`).
   - A **Word template** — either a real `.docx` (zip/OPC) or a **Word Flat OPC** `.xml` export. The template contains **content controls** (`w:sdt`) and/or legacy **MERGEFIELD/DOCVARIABLE** field codes that bind to XML data via IDM XPath metadata.
2. The backend **parses** the XML into a labeled field tree (with stable XPaths) and **extracts** the template's content controls.
3. It **maps** each content control to a field in the XML (by explicit IDM XPath binding, then by relaxed/name-based fallback).
4. The user **edits field values** — manually (field tree) or via the **AI chat** ("set Consignee to ACME France").
5. The app **renders live previews as PDF** (raw template vs. filled preview) and **exports** the updated structure XML or the merged, filled DOCX.

There is **no database** and **no persistent storage** — a single in-memory session holds the currently loaded document (see §5). One document at a time, server-wide.

**Sample files** live in `samples/` (`MMS485PF_StructureXml.xml` + `MMS485PF Transport Label_Template.xml`) and drive the "Load samples" button.

---

## 2. Tech stack

| Layer | Tech |
|---|---|
| Backend | Python 3.8+, **FastAPI**, Uvicorn, **lxml**, Pydantic v2, **OpenAI** SDK, python-dotenv, **docx2pdf** |
| Frontend | **React 18**, **Vite 5**, **Tailwind CSS 3**, lucide-react icons. Native `fetch` (no Axios). |
| AI | **OpenAI** Chat Completions (default model `gpt-4o-mini`), JSON-object response format. |
| PDF preview | `docx2pdf` → requires **Microsoft Word installed** (Windows/Mac). This is the main platform constraint. |

> ⚠️ The AI is **OpenAI**, not Anthropic. Do not swap providers without being asked.

---

## 3. Repository layout

```
IDM-AI-TEMPLATE-BUILDER/
├── CLAUDE.md                 # this file
├── README.md                 # user-facing (partly stale)
├── samples/                  # sample structure XML + Word template
├── backend/
│   ├── main.py               # FastAPI app + all HTTP routes
│   ├── requirements.txt
│   ├── .env.example          # OPENAI_API_KEY, OPENAI_MODEL, FRONTEND_URL
│   └── app/
│       ├── models.py         # Pydantic models (API contracts)
│       ├── rules/
│       │   ├── system_prompts.py  # get_system_prompt(mode, use_rules)
│       │   └── AI_RULES.md        # human-readable rule reference
│       └── services/
│           ├── session_store.py     # in-memory single-document session
│           ├── structure_parser.py  # M3OutDocument XML → FieldNode tree; apply_value/xpath
│           ├── template_parser.py   # .docx / Flat OPC → content controls + legacy fields
│           ├── mapper.py             # match content controls ↔ XML fields
│           ├── merger.py             # fill template sdt/MERGEFIELD with XML values → DOCX
│           └── ai_editor.py          # OpenAI call → field patches
└── frontend/
    ├── vite.config.js        # dev server :5173, proxies /api → :8000; custom virtual-src plugin
    ├── src/
    │   ├── main.jsx, App.jsx        # App.jsx = orchestrator + all state
    │   ├── api.js                   # fetch wrappers for every endpoint
    │   └── components/
    │       ├── UploadPanel.jsx      # initial upload / load samples
    │       ├── FieldTree.jsx        # left: editable field hierarchy
    │       ├── TemplatePanel.jsx    # center: PDF preview (template vs filled)
    │       ├── MappingPanel.jsx     # right: control↔field mapping table
    │       ├── RulesPanel.jsx       # right: toggle AI rules on/off
    │       └── AiChat.jsx           # right: chat, 4 modes (ask/agent/plan/debug)
```

---

## 4. Running the app (local dev)

**Backend** (port **8000**, ASGI — there is **no `__main__` block** in `main.py`, so run with uvicorn):

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate            # Windows (PowerShell: .venv\Scripts\Activate.ps1)
pip install -r requirements.txt
copy .env.example .env            # then set OPENAI_API_KEY
uvicorn main:app --reload --port 8000
```

- API docs at `http://localhost:8000/docs`.
- Without `OPENAI_API_KEY`, AI edits fall back to a **local regex heuristic** that only understands `set <field> to <value>` (see `ai_editor._heuristic_patches`).

**Frontend** (port **5173**):

```bash
cd frontend
npm install
npm run dev
```

- Vite **proxies `/api` → `http://127.0.0.1:8000`**, so run the backend too. All `api.js` calls use relative `/api/...` paths.
- CORS on the backend allows `FRONTEND_URL` (default `http://localhost:5173`).

---

## 5. Backend architecture & key concepts

### Single in-memory session (`session_store.py`)
- Global `session_store` (module-level singleton) holds **one** `SessionData` = structure XML bytes + template DOCX bytes + filenames + a single `previous_xml` for **one-level undo**.
- No DB, no multi-user, no concurrency handling. Restarting the server clears everything.
- `document_state()` re-parses the XML and re-runs mapping **on every call** — state is derived, not cached.

### Field tree & XPath (`structure_parser.py`)
- Parses `M3OutDocument` into a `FieldNode` tree. **Rejects any root that isn't `M3OutDocument`.**
- Generates **stable XPaths** with smart predicates: prefers `[@Type=...]`, then `[@KFLD=...]`, then `[@Label=...]`, then positional `[n]` — only when sibling names collide.
- `apply_value(root, xpath, value)` sets element text (or `@attribute` when the xpath tail is an attribute). Requires the XPath to match **exactly one** node.
- Leaf-only values; setting text prunes empty placeholder children.

### Template parsing (`template_parser.py`)
- Accepts **`.docx`** (zip) or **Word Flat OPC XML** (`pkg:package`) and normalizes to DOCX zip bytes.
- Extracts two kinds of bindings:
  - **Content controls** (`w:sdt`) — IDM metadata (xpath/script) stored as **JSON in the `alias`/`tag`** attribute, or a raw `/xpath` string. Parsed by `parse_idm_binding`.
  - **Legacy fields** — `MERGEFIELD` / `DOCVARIABLE` field codes reconstructed from `fldChar begin/instrText/end` run sequences.

### Mapping (`mapper.py`)
- For each control, finds the best XML field: exact xpath → predicate-stripped → name tail → alias/tag name fallback. Each field is used once.
- Produces `ContentControlInfo` with `resolved`/`mapped_*` used by the UI mapping panel.

### Merge / fill (`merger.py`)
- Rewrites the DOCX zip, filling each `w:sdt` text and legacy field with the resolved XML value (looked up by control id, `xpath:<xpath>`, alias/field name, or positional `part:index`).
- Returns new DOCX bytes; original template is never mutated on disk.

### AI editing (`ai_editor.py` + `rules/system_prompts.py`)
- Builds a **field inventory** (max ~180 leaves, de-prioritizing Media/Printer/Formatting/AddressFormatRules paths) + binding fields, sends it with the instruction to OpenAI, expects **strict JSON** `{summary, patches[], notes}`.
- **Only patches whose xpath is in the inventory are applied** (allow-list); unknown xpaths are dropped. `main.py` then applies each patch and reports skips.
- `get_system_prompt(mode, use_rules)` composes a base prompt (rules ON or OFF) + mode-specific block.

### Chat modes (`AiEditRequest.mode`)
| Mode | Behavior |
|---|---|
| `ask` | Answers questions; **no patches**. |
| `agent` | **Applies** field changes (default). |
| `plan` | Returns a step-by-step plan in `notes`; **no patches**. |
| `debug` | Diagnoses validation/structure issues; **no patches** unless fixing. |

`useRules` (bool) toggles the formatting/design/implementation rule set in the system prompt.

---

## 6. API endpoints (all under `/api`, defined in `backend/main.py`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | API-info JSON (name, UI URL, links to `/api/health` and `/docs`) — **not** under `/api` |
| GET | `/api/health` | Status + `document_loaded` + OpenAI config status |
| POST | `/api/upload` | Multipart: `structure_xml` + `template` → `DocumentState` |
| POST | `/api/load-samples` | Load bundled sample files |
| GET | `/api/document` | Current `DocumentState` |
| PATCH | `/api/fields` | `{xpath, value}` → set one field (undo snapshot kept) |
| POST | `/api/ai-edit` | `{instruction, mode, useRules}` → AI patches + new state |
| POST | `/api/undo` | Revert last XML change (one level) |
| GET | `/api/export/xml` | Download updated structure XML |
| GET | `/api/export/docx` | Download merged/filled DOCX |
| GET | `/api/preview/docx` / `/api/preview/pdf` | Filled template preview (PDF via docx2pdf) |
| GET | `/api/template/docx` / `/api/template/pdf` | Raw template preview |

`DocumentState` (see `models.py`) carries the field `tree`, `controls`, and counts the UI displays.

`/api/ai-edit` returns an **`AiEditResponse`** = `{summary, patches[], document}` (not a bare `DocumentState`): only the patches actually applied are echoed in `patches`, and `summary` appends a note about any XPaths skipped because they weren't in the XML/inventory. Load-samples resolves files by glob (`*Structure*.xml` / `*Template*.xml`) in `samples/` first, then the project root.

---

## 7. Frontend architecture

- **`App.jsx`** owns all state (health, files, `document`, chat `messages`, busy/error, panel toggles, `useRules`, `previewRevision`). Panels are presentational.
- Any mutation returns a fresh `DocumentState`; `applyDocument()` stores it and bumps `previewRevision`, which triggers `TemplatePanel` to re-fetch the PDF preview.
- `api.js` = thin `fetch` wrappers returning JSON or a `Response` (for blobs). Errors surface `detail`/`message` from FastAPI.
- Layout: header (toggles + export) → left `FieldTree` · center `TemplatePanel` (PDF `<embed>`) · right stack (`MappingPanel` / `RulesPanel` / `AiChat`).
- **`vite.config.js` has a custom `virtual-src` plugin** (`VIRTUAL_PREFIX`) that resolves/transforms `/src` and relative JSX imports through esbuild — quirky but intentional (works around an apostrophe-in-path issue). Don't remove it casually.
- Styling: Tailwind + Infor-brand classes (`infor-navy`, `btn-primary`, `btn-secondary`, `panel` — defined in `index.css` / `tailwind.config.js`).

---

## 8. Conventions & gotchas

- **Root element gate:** structure XML must be `M3OutDocument` or parsing throws 400.
- **AI safety rails:** patches are allow-listed against the field inventory; the model cannot touch xpaths it wasn't shown. Preserve this when editing `ai_editor.py`.
- **PDF preview needs MS Word** (docx2pdf). On a headless/Word-less machine, `/api/preview/pdf` & `/api/template/pdf` will 500 — expected. DOCX/XML export still works.
- **Single global session** = not safe for concurrent users; fine for the intended single-user desktop use.
- **Undo is one level only** (`previous_xml`).
- **Env:** `backend/.env` holds `OPENAI_API_KEY`, `OPENAI_MODEL` (default `gpt-4o-mini`), `FRONTEND_URL`. Never commit real keys.
- **XML/DOCX are edited in memory**, never written back to `samples/` or the uploaded originals.
- **No test suite exists yet** despite README mentioning pytest/`npm run test`. There is no `test` script in `package.json`.

---

## 9. Branching

- `main` — stable.
- `develop` — active development (this file was created here). Branch features off `develop`; open PRs into it.
