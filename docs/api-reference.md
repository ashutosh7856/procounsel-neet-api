# Procounsel NEET API Reference

Base URL for local development:

```text
http://127.0.0.1:8000
```

Run locally:

```bash
pip install -r requirements.txt
uvicorn api.main:app --reload --host 127.0.0.1 --port 8000
```

Interactive docs:

```text
http://127.0.0.1:8000/docs
```

## Health

```http
GET /health
```

Returns API status and loaded data counts.

## States

```http
GET /api/v1/states
```

Returns all states that have imported college records.

## Colleges

```http
GET /api/v1/colleges?state=Maharashtra&college_type=Private&q=dhule&limit=20&offset=0
```

Query params:

- `state`: state name or `All India`
- `college_type`: `All types`, `Government`, `Private`, `Deemed`
- `q`: optional college/city search
- `limit`: 1 to 500
- `offset`: pagination offset

College response rows include cutoff year metadata:

```json
{
  "rounds": {
    "R1": 273017,
    "R2": 300369
  },
  "round_years": {
    "R1": 2025,
    "R2": 2025
  },
  "round_sources": {
    "R1": "official_state_cutoff",
    "R2": "directory_reference"
  },
  "year_wise_rounds": {
    "2025": {
      "R1": {
        "closing_rank": 38404,
        "source": "official_state_cutoff",
        "source_label": "State Common Entrance Test Cell, Maharashtra",
        "verified": true
      },
      "R2": {
        "closing_rank": 41052,
        "source": "directory_reference",
        "source_label": "Directory reference",
        "verified": false
      }
    }
  },
  "cutoff_year": 2025,
  "official_cutoffs": []
}
```

For directory rows without an explicit source year, the API marks imported cutoff ranks as `2025` because the current directory cutoff dataset is 2025-based. Official MCC/state cutoff rows use the exact normalized source year. New frontend work should prefer `year_wise_rounds`; older fields `rounds`, `round_years`, and `round_sources` remain for backward compatibility. When official state rows match a directory college, `round_sources` shows which rounds came from `official_state_cutoff` versus `directory_reference`, and `official_cutoffs` contains the parsed source rows.

## Score To Estimated AIR

```http
GET /api/v1/score-rank?score=610
```

Returns approximate AIR from imported score-rank anchors. This is an estimate, not an official NTA rank.

## Fee Benefits

```http
GET /api/v1/fee-benefits?state=Maharashtra&gender=Female&category=General&counselling=State%20quota
```

Returns state/gender fee benefit guidance and source notes where imported.

## MCC Cutoff PDF Import

The 1272-page MCC PDF should not be parsed on every frontend request. Import it once into normalized JSON, then serve it through the API.

Windows PowerShell:

```powershell
python -m api.mcc_import `
  --pdf "D:\path\to\mcc-final-result.pdf" `
  --year 2026 `
  --round R1 `
  --source-url "https://mcc.nic.in/..." `
  --out data/official/normalized/mcc-cutoffs.json
```

Mac/Linux shell:

```bash
python -m api.mcc_import \
  --pdf "/path/to/mcc-final-result.pdf" \
  --year 2026 \
  --round R1 \
  --source-url "https://mcc.nic.in/..." \
  --out data/official/normalized/mcc-cutoffs.json \
  --merge
```

Always pass `--merge` when adding a round to the shared file: it replaces only that `year` + `round` and keeps every other year and round. Without it the file is overwritten with the one PDF.

The importer reads both MCC result layouts:

- Round 1 and stray rounds: one row per allotment (`SNo, Rank[, Roll No], Quota, Institute, Course, Allotted Category, Candidate Category, Remarks`).
- Round 2 onwards: one row per candidate with every earlier round's seat followed by this round's seat. Only candidates with a seat in this round's columns (fresh allotment, upgraded, retained) count towards that round's opening/closing rank; candidates who kept an earlier seat without opting for upgradation are not counted again.

PwD seats get their own category (`OPEN PwD`, `OBC PwD`, `EWS PwD`, `SC PwD`, `ST PwD`), so they no longer inflate the `OPEN`/`OBC`/... closing ranks.

Loaded data (NEET UG 2026, MCC final allotment results from mcc.nic.in → UG Medical → Current Events):

| Round label | MCC result | Cut-off groups |
|---|---|---|
| `R1` | Final Allotment Result for Round 1 (24-08-2026) | 3363 |
| `R2` | Final Result UG Round 2 (12-09-2026) | 3164 |
| `R3` | Final Allotment result for UG Round 3 (01-10-2026) | 2953 |
| `Stray` | Final Allotment Result for the Stray Vacancy Round (20-10-2026) | 1167 |
| `Special Stray` | Special stray vacancy round for MBBS + Round 5 BDS/B.Sc Nursing (06-11-2026) | 214 |
| `R6` | Final Allotment Result for UG Round 6, BDS/B.Sc Nursing only (20-11-2026) | 62 |

Each normalized cutoff row keeps `authority`, `year`, `round`, `quota`, `category`, `course`, `collegeName`, `openingRank`, `closingRank`, `sourceUrl`, `sourceFile`, `sourcePages`, `contentHash`, and `verificationStatus`.

## MCC Metadata

```http
GET /api/v1/mcc/metadata
```

Returns whether MCC cutoffs are loaded, generated timestamp, row counts, years, rounds, quotas, categories, courses, and source file path.

## State Cutoff PDF Import

Official state allotment PDFs should be imported once into normalized JSON. Maharashtra CAP allotment PDFs are currently supported:

```powershell
python -m api.state_cutoff_import `
  --state maharashtra `
  --pdf "data\official\raw\maharashtra\2025\r1-admissions-to-health-science-courses-neet-ug-2025-2026-provisional-selection-list-only-for-mbbs-bds-courses-cap-round-1.pdf" `
  --year 2025 `
  --round R1 `
  --source-url "https://dmer.maharashtra.gov.in/english/admission/medical-admission/" `
  --out data\official\normalized\state-cutoffs.json
```

The normalized records keep authority, state, year, round, quota, college code, college name, course, category, opening rank, closing rank, source file, source pages, content hash, and verification status.

## State Cutoff Metadata

```http
GET /api/v1/state-cutoffs/metadata
```

Returns whether official state cutoffs are loaded, generated timestamp, row counts, states, years, rounds, categories, courses, and source path.

## State Cutoffs

```http
GET /api/v1/state-cutoffs?state=Maharashtra&year=2025&round=R1&category=OPEN&course=MBBS&max_closing_rank=130000&limit=20
```

Query params:

- `state`: optional state name
- `year`: optional counselling year
- `round`: optional round label such as `R1`
- `category`: optional category; `General`, `GEN`, and `UR` map to `OPEN`
- `course`: optional course, such as `MBBS` or `BDS`
- `college_name`: optional partial college name search
- `max_closing_rank`: optional rank ceiling
- `limit`: 1 to 500
- `offset`: pagination offset

## MHT-CET

MHT-CET engineering prediction endpoints are available under `/api/v1/mht-cet`.

Health:

```http
GET /api/v1/mht-cet/health
```

Predict by rank:

```http
GET /api/v1/mht-cet/predict?rank=5000&category=OPEN&branch=Computer&top_n=15
```

Predict by percentile:

```http
GET /api/v1/mht-cet/predict/by-percentile?percentile=97.5&category=OBC&branch=IT&top_n=15
```

Predict by marks:

```http
GET /api/v1/mht-cet/predict/by-marks?marks=150&category=OPEN&branch=Mechanical&top_n=15
```

Convert marks or percentile to estimated rank:

```http
GET /api/v1/mht-cet/convert?marks=150
GET /api/v1/mht-cet/convert?percentile=97.5
```

Reference lists:

```http
GET /api/v1/mht-cet/categories
GET /api/v1/mht-cet/branches?category=OPEN
GET /api/v1/mht-cet/colleges?q=pune&branch=computer&category=OPEN&limit=20
```

Prediction rows include `college`, `best_branch`, `branches`, `best_closing_rank`, `best_closing_percentile`, and `chance`.

## JEE Main

JEE Main rank and NIT college prediction under `/api/v1/jee-main`. Request and
response bodies are the same as the chatbot backend's `/jee-main/predict-rank` and
`/jee-main/predict-colleges` (the website calls this first and keeps that service
as a backup). Read-only, no auth.

```http
GET  /api/v1/jee-main/health
POST /api/v1/jee-main/predict-rank
POST /api/v1/jee-main/predict-colleges
```

`predict-rank` body: `{ "marks": 0-300, "shift_level": "easy" | "moderate" | "difficult" | "very_difficult" }`
(default `moderate`). Response: `marks`, `shift_level`, `percentile_range` `[low, high]`,
`estimated_rank`, `rank_range` `[low, high]`, `confidence` (`High` | `Medium`).
Unknown `shift_level` returns 400.

`predict-colleges` body: exactly one of `marks` (0-300) or `percentile` (0-100), plus
`shift_level` (used with marks), `category`, `quota`, `pool`. Response:
`estimated_rank` and up to 10 `colleges`, each `institute_short`, `program_name`
(list), `closing_rank`, `chance` (`High` | `Medium` | `Low`). Neither or both of
marks/percentile returns 422.

Data: `data/reference/jee-main/josaa_nit_closing_ranks.csv`, the NIT rows of the
chatbot backend's JoSAA table (2016 R6, 2019 R7, 2020 R6, 2021 R1). It has no IIIT,
GFTI or CSAB rows and nothing after 2021; replace it with JoSAA 2025 round-wise
opening/closing ranks (josaa.admissions.nic.in) before the 2027 season.

## MCC Cutoffs

```http
GET /api/v1/mcc/cutoffs?year=2026&round=R1&course=MBBS&category=OPEN&quota=AIQ&college_name=AIIMS&max_closing_rank=5000&limit=20&offset=0
```

Query params:

- `year`: optional counselling year
- `round`: optional round label: `R1`, `R2`, `R3`, `Stray`, `Special Stray`, `R6` (case-insensitive; see `/api/v1/mcc/metadata` for the loaded list)
- `quota`: optional quota, such as `AIQ`, `Open Seat Quota` (AIIMS/JIPMER), `Self-Financed Merit Seat` (deemed), `DELHI UNIVERSITY QUOTA`
- `category`: optional category: `OPEN`, `OBC`, `SC`, `ST`, `EWS`, or the PwD variants `OPEN PwD`, `OBC PwD`, `SC PwD`, `ST PwD`, `EWS PwD`
- `course`: optional course, such as `MBBS`, `BDS`
- `college_name`: optional partial college name search
- `max_closing_rank`: optional rank ceiling
- `limit`: 1 to 500
- `offset`: pagination offset

Response shape:

```json
{
  "total": 1,
  "limit": 20,
  "offset": 0,
  "items": [
    {
      "authority": "MCC",
      "year": 2026,
      "round": "R1",
      "quota": "AIQ",
      "category": "OPEN",
      "course": "MBBS",
      "collegeName": "Example Medical College",
      "openingRank": 1200,
      "closingRank": 3500,
      "allottedRows": 12,
      "sourceUrl": "https://mcc.nic.in/...",
      "sourceFile": "mcc-final-result.pdf",
      "sourcePages": [12, 13],
      "contentHash": "sha256...",
      "verificationStatus": "parsed_from_official_pdf"
    }
  ],
  "source": "data/official/normalized/mcc-cutoffs.json"
}
```

Auth: none (public). Errors: `422` for invalid query params (e.g. `limit` > 500, non-integer `year`). Unknown filter values return `200` with `total: 0`.

Real example: `GET /api/v1/mcc/cutoffs?year=2026&round=R2&course=MBBS&quota=AIQ&category=OPEN&college_name=King%20George` returns one item, `King George Medical University, Lucknow`, `openingRank` 1088, `closingRank` 1687.

## Predictor

```http
POST /api/v1/predict
Content-Type: application/json
```

Example with AIR:

```json
{
  "neet_air": 111000,
  "domicile": "Maharashtra",
  "category": "General",
  "gender": "Female",
  "budget": "60L",
  "counselling": "State quota",
  "target_type": "Private",
  "limit": 10
}
```

Example with score only:

```json
{
  "neet_score": 484,
  "domicile": "Maharashtra",
  "category": "General",
  "gender": "Female",
  "budget": "60L",
  "counselling": "State quota",
  "target_type": "All types",
  "limit": 10
}
```

Response includes:

- `rank_used`
- `rank_label`
- `budget_rupees`
- `official_state_cutoff_pool`
- `ranked_pool`
- `unranked_pool`
- `excluded_by_budget`
- `category_warning`
- `items`

## Target College Check

```http
POST /api/v1/target-college-check
Content-Type: application/json
```

Example:

```json
{
  "college_name": "ACPM Medical College",
  "target_state": "Maharashtra",
  "neet_air": 111000,
  "domicile": "Maharashtra",
  "category": "General",
  "gender": "Female",
  "budget": "60L",
  "counselling": "State quota",
  "target_type": "Private"
}
```

Returns whether the college matched and a verdict such as `High chance`, `Good chance`, `Borderline`, `Low chance`, `Verify`, or `Need score/rank`.

## Important Data Warning

The API uses imported reference data from `data/reference/*.json`. College names, cutoffs, fee tracks, source notes, and benefits must be verified with MCC, state counselling authorities, official fee orders, and college notices before final choice filling.

## MBA (CAT prep)

Base path `/api/v1/mba`. The full contract (request/response schemas, errors) is
[`docs/mba-api.md`](mba-api.md); content import is in [`docs/mba-content-format.md`](mba-content-format.md).

- Public: `GET /exams`, `GET /exams/{examId}`, `GET /papers?examId=cat`, `GET /programs?state=&q=`,
  `GET /programs/{slug}`, `POST /eligibility` (Phase D: official minimum CAT thresholds, not closing cut-offs)
- Student (`Authorization: Bearer <jwtToken>`, role `mbaStudent`): `GET|PUT /me/profile`,
  `GET /me/dashboard`, `GET /questions`, `POST /practice/answers`, `PUT|DELETE /me/bookmarks/{questionId}`,
  `GET /me/mistakes`, `PATCH /me/mistakes/{questionId}`, `GET /daily`, `GET /tests`, `POST /attempts`,
  `GET /attempts/{id}`, `PATCH /attempts/{id}/responses`, `POST /attempts/{id}/sections/{sectionId}/submit`,
  `POST /attempts/{id}/submit`, `GET /attempts/{id}/result`, `GET /me/attempts`, `POST /ai/hint`,
  `GET /me/shortlist`, `GET|PUT|DELETE /me/shortlist/{slug}`
- Admin content review (`Authorization: Bearer <jwtToken>` from the Admin panel's
  `/api/auth/adminSignin`; caller must be in `admins` with a role in `MBA_CONTENT_ADMIN_ROLES`):
  `GET /admin/papers`, `GET /admin/papers/{paperId}/questions`, `PATCH /admin/questions/{id}`,
  `PATCH /admin/sets/{id}`, `POST /admin/questions/{id}/review`, `POST /admin/papers/{paperId}/publish`,
  `POST /admin/papers/{paperId}/unpublish`

Environment: `OPENAI_API_KEY` (AI tutor; 503 without it), `OPENAI_MODEL` (default `gpt-4o-mini`),
`MBA_AI_DAILY_LIMIT` (default 30), `MBA_BANK_TTL_SECONDS` (content cache, default 300),
`MBA_CONTENT_ADMIN_ROLES` (admin roles allowed to review content, default `superAdmin,COURSE`; `*` = any admin).

## Abroad universities

Base path `/api/v1/abroad`. Data lives in the `abroadUniversities` collection (doc id = slug), seeded from the
website's university list by `scripts/abroad/seed_universities.py` with facts and openly licensed campus photos
from Wikidata / Wikipedia / Wikimedia Commons (`scripts/abroad/collect_images.py`), then edited by admins.
Countries: `usa`, `uk`, `australia`, `ireland`.

Public (edge-cached, `s-maxage=300`; only `active` universities in a known country):

```http
GET /api/v1/abroad/universities?country=uk&q=london&level=Postgraduate&route=direct&sort=featured&limit=24&cursor=
GET /api/v1/abroad/universities/{slug}?country=uk
GET /api/v1/abroad/countries
```

- List: `{items: UniversitySummary[], total, nextCursor}` (admin list items also carry `active`). `sort=featured` (default) puts ranked universities
  first (best rank first), then those with a cover photo, then by name; `sort=name` is alphabetical. `q` matches
  every word against name, city and campuses. Pass `nextCursor` back as `cursor` for the next page.
- Summary: `slug, seedSlug, name, country, countryName, city, campuses[], levels[], routeTypes[], ranking,
  coverImage, logoUrl`. Detail adds `routes[], description, descriptionSource, website, founded,
  tuitionUsdApprox, gallery[] (≤8), logo, dataSources[], updatedAt`.
- `{slug}` also accepts the website's own slug (`seedSlug`); if that slug exists in two countries the answer is
  `409` until `?country=` is given. Unknown or hidden: `404`.
- Image: `url, thumbUrl, source (wikimedia|upload|other), credit, license, licenseUrl, sourceUrl, caption,
  width, height`. **Show `credit` + `license` (linked to `sourceUrl`) under every image whose source is not
  `upload`** - that is the licence condition for Wikimedia photos. Text from Wikipedia comes with
  `descriptionSource` (CC BY-SA 4.0), which must be credited the same way.

Admin (`Authorization: Bearer <jwtToken>` from the Admin panel; caller's `admins` role must be in
`ABROAD_ADMIN_ROLES`, default `superAdmin`, `*` = any admin; responses are `no-store`):

```http
GET    /api/v1/abroad/admin/universities?active=all|active|inactive&country=&q=&sort=name&limit=50&cursor=
GET    /api/v1/abroad/admin/universities/{slug}
PUT    /api/v1/abroad/admin/universities/{slug}
DELETE /api/v1/abroad/admin/universities/{slug}?hard=false
POST   /api/v1/abroad/admin/universities/{slug}/images   (multipart)
```

- `PUT` changes only the fields sent (`null` clears an optional one); unknown stored fields are kept. Creating a
  new slug needs `name` + `country` (`201`). Editable: `name, country, campuses, levels, routes, city,
  description, descriptionSource, website, founded, ranking, tuitionUsdApprox, coverImage, gallery, logo,
  active, dataSources`. Every changed field is added to `adminEdited`, and a re-seed never overwrites those.
  Third-party images without `credit`, `license` and `sourceUrl` are refused (`422`); image URLs must be https.
- `DELETE` hides the university (`active: false`); `?hard=true` removes the document and its uploaded images.
- Image upload: form fields `file` (JPEG/PNG/WebP by content, ≤3 MB), `kind` (`cover|gallery|logo`), optional
  `source, credit, license, licenseUrl, sourceUrl, caption`, and `attach=true` to set it as the cover/logo or
  append it to the gallery (`409` when the gallery already has 8). Stored publicly in the Java media bucket at
  `abroad/universities/{slug}/{uuid}.{ext}`. Errors: `400` empty, `413` too big, `415` not an image, `503`
  storage not configured.

Environment: `ABROAD_ADMIN_ROLES`, `ABROAD_CACHE_SECONDS` (per-instance cache of the collection, default 300),
`ABROAD_MEDIA_BUCKET` (defaults to `BUCKET_NAME`).
