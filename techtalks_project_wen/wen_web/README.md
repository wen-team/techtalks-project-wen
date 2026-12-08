# wen_web: the Wen frontend

Server-rendered Django templates with HTMX, Alpine.js and Leaflet, as in the project brief.
No build step and no Node: every library is vendored under `static/wen/vendor/`.

## Libraries and versions

Everything is downloaded into `static/wen/vendor/` (and `static/wen/fonts/`), so the app needs no CDN and no build step.
To upgrade a library, replace its file and update this table.

| Library | Version | File | Used for |
| --- | --- | --- | --- |
| [HTMX](https://htmx.org) | 2.0.4 | `vendor/htmx/htmx.min.js` | Live search, creating and turning off links, driver landmark check (no page reload) |
| [Alpine.js](https://alpinejs.dev) | 3.14.9 | `vendor/alpine/alpine.esm.min.js` | Interactive components: create flow, photo picker, voice recorder, menus, dialogs |
| [Alpine Focus plugin](https://alpinejs.dev/plugins/focus) | 3.14.9 | `vendor/alpine/focus.esm.min.js` | Keyboard focus inside dialogs |
| [Leaflet](https://leafletjs.com) | 1.9.4 | `vendor/leaflet/leaflet.js`, `leaflet.css` | All maps |
| [Readex Pro](https://fonts.google.com/specimen/Readex+Pro) (via @fontsource-variable 5.3.0) | variable | `fonts/*.woff2` | Arabic and Latin typeface (OFL licence in `fonts/OFL.txt`) |
| [Lucide icons](https://lucide.dev) | 1.77.0 | `img/icons.svg` | Icon sprite (only the icons the UI uses) |

## Run it

From the repository root, with `techtalks_project_wen/.env.dev` in place:

```bash
docker compose --env-file techtalks_project_wen/.env.dev -f techtalks_project_wen/docker-compose.yml up --build -d
docker compose --env-file techtalks_project_wen/.env.dev -f techtalks_project_wen/docker-compose.yml exec web python manage.py migrate
```

Open http://localhost:8000. Create an account from **Get started**.
Password-reset emails are printed in the `web` container logs while `DEBUG=1`.

Tests (15, covering the resolver, the full create, share, drive, deliver flow, privacy and Arabic):

```bash
docker compose --env-file techtalks_project_wen/.env.dev -f techtalks_project_wen/docker-compose.yml exec web python manage.py test
```

Run `manage.py test` with no label. With the `wen_web` label, Django imports the app twice under two names.

## What is real and what is simulated

| Part | Status |
| --- | --- |
| Accounts: register, log in, log out, password reset | Real (`django.contrib.auth`, stored in PostgreSQL) |
| Pages, forms, validation, share links, expiry, driver flow | Real logic, implemented in this app |
| Landmark NER (finding landmark names in the text) | **Simulated** by default (`services/nlp.py`, same output as the NLP model). Set `WEN_NLP_BACKEND=api` to use the NLP API |
| Landmark resolution | **Simulated**: `services/mock_resolver.py` over ~20 hand-made landmarks (`services/gazetteer.py`) |
| Address storage | **Simulated**: one JSON file plus uploads in `media/wen_dev/` (git-ignored) |

The UI says so wherever it matters: a "Development data" note in the app sidebar,
and "Simulated resolver" next to every resolution result. Nothing claims to be connected to OpenStreetMap or Photon yet.

## How it fits together

```
views/ ──► services.get_resolver()    ──► MockLandmarkResolver   (lane 1 replaces)
       └─► services.get_repository()  ──► JsonFileAddressRepository (platform lane replaces)
templates/wen/   layouts, components (address card, link panel...), pages
static/wen/css/  tokens.css → base.css → components.css → layout.css → pages.css
static/wen/js/   main.js registers Alpine components; core/api.js is the only place that calls fetch()
```

Views never touch storage directly. To plug in the real backend:

1. Implement `LandmarkResolver` and/or `AddressRepository` from `services/base.py`.
   The data shapes are in `services/types.py`, and they are the contract the templates rely on.
2. Return your class from `get_resolver()` / `get_repository()` in `services/__init__.py`
   for a new `WEN_SERVICE_BACKEND` value, and set that value in `.env.dev`.

Backend pieces the UI is ready for:

- `resolve(text)`: candidates with `quality` (strong / partial / weak) and `matched_text`, plus `hints` (floor, colour). Called through `POST /ui-api/resolve/`.
- Address cards with entrance photos and an optional voice note, owner-scoped.
- Share links: unguessable token, chosen lifetime (24 h, 3, 7 or 30 days), replaced on re-issue, ended on revoke or delivery.
- Events: `created`, `link_created`, `link_opened`, `landmark_confirmed`, `landmark_rejected`, `delivered`, `link_revoked`. Insights are computed only from these.

## Landmark NER (NLP) and the primary landmark

The NLP lane's model (`wen_nlp/ner_inference.py`) returns a dictionary from
`LandmarkNERPredictor.predict(text)`. `services/nlp.py` has `MockLandmarkNERPredictor`, which returns
**exactly the same dictionary**, so everything below works before the model is served:

```python
{
    "text": "After Mar Elias church, next to Abu Ali's bakery",
    "tokens": ["After", "Mar", "Elias", "church", ",", "next", "to", "Abu", "Ali", "'", "s", "bakery"],
    "tags": ["O", "B-LANDMARK", "I-LANDMARK", "I-LANDMARK", "O", "O", "O", "B-LANDMARK", "I-LANDMARK", "I-LANDMARK", "I-LANDMARK", "I-LANDMARK"],
    "landmarks": [
        {"text": "Mar Elias church", "start_token": 1, "end_token": 4},
        {"text": "Abu Ali ' s bakery", "start_token": 7, "end_token": 12},
    ],
}
```

A resolve result is the resolver's candidates plus:

- `nlp`: the prediction above, unchanged (and `"simulated": true` while it is the mock), or `null`
  when NER was not available;
- `nlp_error`: `null`, or why there is no `nlp`: `"unavailable"` (the NLP API could not be reached),
  `"failed"` (the job failed), `"timeout"` (still running after `WEN_NLP_JOB_TIMEOUT` seconds);
- `primary_landmark`: the first landmark in the text that the resolver can place on the map
  (or the first landmark mentioned, with `"landmark_id": null`), with its character offsets.
  Its candidate is listed first. See `primary_landmark()` in `services/nlp.py`.

Without NER the person still gets the resolver's map matches and can carry on; the page says
"Landmark detection isn't available right now".

### Background jobs (how the browser gets the result)

The model can take seconds per description, and its README asks for a task or queue system, so
the browser never waits on it in one request (`services/nlp_jobs.py`, `views/public.py`):

```
POST /ui-api/resolve/jobs/          {"text": "..."}    -> 202 {"status": "queued", "job": "<token>", "poll_after_ms": 400}
POST /ui-api/resolve/jobs/status/   {"job": "<token>"} -> 202 {"status": "queued" | "running"}
                                                        -> 200 {"status": "done", "result": {...resolve result...}}
```

- `job` is signed by Django and carries the text, the start time and the NLP API's job id, so the
  server keeps no job state and any gunicorn worker can answer. It is only valid for 10 minutes.
  Polling is a POST so the description never ends up in URLs or access logs.
- `static/wen/js/core/api.js` (`resolveDescription`) starts the job and polls it, waiting a little
  longer each time (up to 2 s), tolerating two dropped polls, and giving up after 60 s.
- `POST /ui-api/resolve/` still answers in one request for API clients and tests. With the `api`
  backend it does not wait on the model: `nlp` is `null` and `nlp_error` is `"not_requested"`.

Settings (environment variables, see `wen_project/settings.py`):

| Setting | Default | What it does |
| --- | --- | --- |
| `WEN_NLP_BACKEND` | `mock` | `mock`: simulated model, no network. `api`: the NLP API below |
| `WEN_MOCK_NLP_DELAY` | `0` | Seconds a mock job takes, to try the loading state |
| `WEN_NLP_API_URL` | empty | The NLP API's base URL, e.g. `http://nlp:8001/api/nlp` |
| `WEN_NLP_API_KEY` | empty | Sent as `Authorization: Bearer <key>` when set |
| `WEN_NLP_API_TIMEOUT` | `5` | Seconds to wait for each call to the NLP API |
| `WEN_NLP_JOB_TIMEOUT` | `30` | After this, a job still running is dropped and map matches are shown |

### NLP API contract

What `HttpNerJobs` expects from the NLP API (`WEN_NLP_BACKEND=api`). This is the format proposed to
the NLP lane; if theirs differs, only `HttpNerJobs` in `services/nlp_jobs.py` has to change.

```
POST {WEN_NLP_API_URL}/jobs
     {"text": "ba3d Mar Elias church, tene share3"}
  -> 200/201/202 {"job_id": "abc123", "status": "queued"}

GET  {WEN_NLP_API_URL}/jobs/{job_id}
  -> 200 {"status": "queued" | "running", "result": null, "error": null}
  -> 200 {"status": "done", "result": <LandmarkNERPredictor.predict(text) output>, "error": null}
  -> 200 {"status": "failed", "result": null, "error": "short reason"}
  -> 404 when the job id is unknown (expired, or the API restarted)
```

- `result.tokens` must be wen_nlp's own tokenisation of the text (`tokenize()` in `ner_inference.py`).
  The browser maps token indices back to character ranges to highlight the landmarks, so any other
  tokens are rejected (`nlp_error: "failed"`).
- Any other status code, invalid JSON, or a reply over 256 KB counts as "unavailable".
- Load the model once when the API starts, not per request (wen_nlp README).

### Loading state

The request never blocks the page:

- Step 2 opens straight away with "Reading your directions" and skeletons. Its two steps follow the
  job's real status: "Waiting for the language model" (queued), then "Finding the landmarks in your
  text" (running). After 6 s a "still working" hint shows the seconds.
- The person can **cancel** (back to step 1, text kept). After 60 s it times out with **Try again**.
- The landing-page demo, link buttons, the driver's landmark check and live search all show a busy state
  and cannot be sent twice. Saving a card shows a full-screen "Saving your address card" overlay.

To see it, slow the mock down in `.env.dev`, then restart the `web` container:

```
WEN_MOCK_NLP_DELAY=3
```

## Pages

| URL | Page |
| --- | --- |
| `/` | Landing page with a live demo of the resolver |
| `/accounts/login/`, `register/`, `password-reset/`… | Authentication |
| `/app/` | Dashboard |
| `/app/addresses/` | Saved addresses (live search, filters, sort) |
| `/app/addresses/new/` | Create: describe, confirm landmark, details, then share |
| `/app/addresses/<id>/` | Card preview, private link, activity |
| `/app/insights/` | Delivery insights for businesses |
| `/c/<token>/` | The address card a driver or guest opens (no login) |
| `/c/<token>/drive/` | Driver mode |

## Privacy rules the frontend follows

- Cards are owner-only. Every owner URL returns 404 for anyone else.
- Photos and voice notes are never public files. They are streamed through views that check the owner, or an active token.
- Share pages send `noindex`, `no-store` and `Referrer-Policy: strict-origin`, so the token never leaks to Google Maps or WhatsApp.
- A delivered, expired or revoked link shows nothing about the address.
- Nothing about an address is kept in `localStorage`.

## Arabic

The interface is fully translated (`locale/ar/LC_MESSAGES/django.po`), with right-to-left layouts.
All CSS uses logical properties (`margin-inline-start`…), so it mirrors without extra rules. Maps stay left-to-right on purpose.
User text uses `dir="auto"` so Arabic, Arabizi and English all display correctly.

After changing a string, update the `.po` and recompile (needs GNU gettext, e.g. `apt-get install gettext` in the container):

```bash
python manage.py makemessages -l ar --ignore "media/*"
python manage.py compilemessages
```

The compiled `django.mo` is committed (see the `.gitignore` exception) so the app works without gettext installed.

## Design system

- Typeface: **Readex Pro** (OFL), one family for Arabic and Latin. It was designed for both scripts, and one of its designers is Lebanese. Headings use its width axis (`HEXP`).
- Colour: ink navy `#10243a` for text and primary actions, sea `#0b6e85` as the accent. Green, amber and red are used only for meaning (confirmed, uncertain, error).
- Signature element: the dashed *route* (`.route` in components.css), which draws a description as a chain from landmark to door.
- Map tiles: CARTO Voyager over OpenStreetMap data, set with `WEN_MAP_TILE_URL`. Attribution is shown on every map.
