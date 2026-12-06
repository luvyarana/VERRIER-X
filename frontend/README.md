# VERRIER-X frontend

Next.js page with the search form and the blink viewer.

Start the backend first (from `backend/`): `uv run uvicorn app.main:app --port 8000`

Then, from this folder: `npm install` and `npm run dev`, and open http://localhost:3000.

The backend address is set with `NEXT_PUBLIC_API_URL`. In development it defaults to `http://localhost:8000`. In production it defaults to the site itself: `next.config.ts` forwards every `/api/...` request to the backend on Render (override the target with `BACKEND_URL`), so the page and the API share one address. If `NEXT_PUBLIC_API_URL` is set to the Render address, the browser calls Render directly and the forwarding is not used.

A position can be opened straight from a link: `/?ra=269.4486&dec=4.7685&fov=10&band=2`.
