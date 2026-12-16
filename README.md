# MedCatalog AI — Healthcare Product Photo Extraction Web App

Automates healthcare facility inventory onboarding by extracting structured product catalog data from product photos using Gemini Vision (`gemini-3.8-flash` / `gemini-4-argon`), with a side-by-side staff review queue and CSV/Excel export.

## Extracted & Staff Fields

- **Product Name** — Exact product name seen on the item/packaging
- **Reference Photo (Photo ID)** — Custom or auto-generated ID linked to the uploaded photo
- **Packaging Type** — Outer container (`Box`, `Bottle`, `Tube`, `Vial`, `Blister Pack`, etc.)
- **Purchase Unit** — Automatically synced to **Packaging Type** (same as the outer package)
- **Conversion Setup** — Individual unit inside the package (`Tablet`, `Capsule`, `Bottle`, `Tube`, `mL`, `Pair`, etc.)
- **Product Manufacturer** — Manufacturer company name written on the item, with explicit **Confident / Not Confident** indicator and explanation note
- **Product Quantity** — Quantity printed on the item in the image
- **DATA FILL BY STAFF** — Editable staff field for internal facility SKU, notes, or overrides

## Quick Start

1. **Configure your Gemini API key** (either in `.env` or directly in the web UI **Settings** modal):
   ```powershell
   Copy-Item .env.example .env
   ```
   Edit `.env` and set `GEMINI_API_KEY=your_key_here`.

2. **Start the Web App** (serves both the UI and API on `http://127.0.0.1:8000`):
   ```powershell
   .venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
   ```

3. Open `http://127.0.0.1:8000` in your browser.

## Development Mode (Hot Reload)

Run backend and frontend dev servers in two terminals:

```powershell
# Terminal 1: FastAPI backend
.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --port 8000

# Terminal 2: Vite frontend
npm.cmd --prefix frontend run dev
```

## Running Tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```

## Permanent 24/7 Cloud Hosting (Shareable Public Link)

This repo includes `Dockerfile`, `render.yaml`, and `railway.toml` so you can host a permanent `https://...` link for your team without needing your PC turned on.

### Option A: Render (Easiest Free/Starter Hosting)
1. Upload this project folder (excluding `.venv/`, `data/`, `.env`, and `frontend/node_modules/`) to a GitHub repository.
2. Sign in to [Render](https://dashboard.render.com), click **New → Blueprint**, and select your GitHub repository (`render.yaml` is detected automatically).
3. When prompted for `GEMINI_API_KEY`, paste your Gemini API key and click **Apply**.
4. Render builds the Docker container and gives you a permanent public link (e.g. `https://medcatalog-ai.onrender.com`).
   - *Storage note:* Render's free tier resets local disk when the container sleeps/redeploys. To keep uploaded photos and SQLite data permanently across restarts, switch `plan: free` to `starter` in `render.yaml` and uncomment the `disk:` section (mounted at `/app/data`).

### Option B: Railway (Docker + Persistent Volume)
1. Push this project to GitHub, then in [Railway](https://railway.app) click **New Project → Deploy from GitHub repo** (`railway.toml` + `Dockerfile` are used automatically).
2. Under **Variables**, add:
   - `GEMINI_API_KEY` = your Gemini API key
   - `GEMINI_MODEL` = `gemini-3.8-flash`
   - `APP_DATA_DIR` = `/app/data`
3. Under **Volumes**, attach a persistent volume mounted at `/app/data` so uploaded photos and the SQLite database persist across deployments.
4. Click **Settings → Networking → Generate Domain** to get your public team link.

### Option C: Google Cloud Run
```bash
gcloud run deploy medcatalog-ai --source . --allow-unauthenticated --set-env-vars GEMINI_API_KEY=your_key_here,GEMINI_MODEL=gemini-3.8-flash
```
> **Note on public access:** Without a login password, anyone who has your public URL can upload photos (using your `GEMINI_API_KEY` quota) and edit/export records. Share the link only with trusted staff and set a budget/quota alert in Google AI Studio.

