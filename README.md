# CEAGESP Price Data Warehouse

**An automated, cloud-hosted data engineering pipeline for collecting and storing historical wholesale flower prices from CEAGESP.**

[![Python](https://img.shields.io/badge/Python-3.11-blue)](https://www.python.org/)
[![Selenium](https://img.shields.io/badge/Selenium-4-green)](https://www.selenium.dev/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Supabase-336791)](https://supabase.com/)
[![GitHub Actions](https://img.shields.io/badge/Orchestration-GitHub_Actions-2088FF)](https://github.com/features/actions)

## Overview

This project implements an **Extract, Transform, Load (ETL)** pipeline that retrieves wholesale price quotations from the [CEAGESP quotation portal](https://ceagesp.gov.br/cotacoes), transforms the scraped data into a structured format, and persists it in a cloud-hosted PostgreSQL database provided by Supabase.

The pipeline is written in Python, uses Selenium to interact with the website's dynamic forms, and runs unattended on GitHub-hosted Linux runners through GitHub Actions. The current implementation focuses **exclusively on the `FLORES` (flowers) group**.

The project demonstrates an end-to-end, low-cost data engineering workflow: source exploration, browser automation, data type normalization, database modeling, secure configuration, cloud deployment, scheduling, logging, and troubleshooting.

> **Project status:** The `FLORES` scraping and Supabase insertion have been successfully tested. This is a portfolio ETL, not a production-grade data platform. See [Known limitations](#known-limitations-and-trade-offs).

## Business problem and motivation

CEAGESP publishes wholesale product quotations that can be useful for understanding market prices and their changes over time. Collecting these quotations manually is repetitive and makes historical analysis difficult.

This pipeline aims to:

- Automate collection of flower price quotations.
- Preserve successive collection snapshots in a queryable relational database.
- Normalize Brazilian-formatted prices into PostgreSQL numeric columns.
- Make the process reproducible and remotely executable without a continuously running personal computer.
- Provide a foundation for later analytics, dashboards, price trends, and data quality monitoring.

**Scope:** The current data source is CEAGESP; the current category is `FLORES`; the destination is `public.raw_prices` in Supabase. No dashboard or analytical data mart is implemented in this repository.

## Architecture

```mermaid
flowchart LR
    A[GitHub Actions<br/>Scheduled or manual trigger] --> B[GitHub-hosted Ubuntu runner]
    B --> C[Python ETL]
    C --> D[Selenium + headless Chrome]
    D --> E[CEAGESP quotations website]
    E -->|HTML table data| C
    C -->|Normalize and batch| F[Supabase Python client]
    F -->|PostgREST API over HTTPS| G[(Supabase PostgreSQL<br/>public.raw_prices)]
    C --> H[GitHub Actions logs]
    I[GitHub Secrets and Variables] --> B
```

### Technology stack

| Layer | Technology | Responsibility |
|---|---|---|
| Source | CEAGESP quotation portal | Publishes wholesale price quotations |
| Extraction | Python 3.11, Selenium, Chrome | Navigates dynamic forms and reads HTML table rows |
| Transformation | Python standard library, `decimal.Decimal` | Parses price strings and maps source fields to destination columns |
| Load | `supabase-py` | Inserts batches through the Supabase REST interface |
| Storage | Supabase PostgreSQL | Persists raw quotation snapshots |
| Orchestration | GitHub Actions | Schedules and runs the ETL in a hosted runner |
| Configuration | GitHub Actions Variables and Secrets | Supplies endpoints, table name, and credentials |
| Observability | Python `logging`, Actions execution history | Records row counts and failures |
| Version control | Git and GitHub | Tracks code and workflow changes |

**Why these choices?** Selenium is appropriate because the existing CEAGESP workflow involves selecting a group, editing a date input, and triggering a dynamic table update. Supabase provides managed PostgreSQL without running a database server locally. GitHub Actions offers a lightweight scheduler and ephemeral compute environment, avoiding the operational overhead of deploying Apache Airflow for one small pipeline.

## Repository structure

```text
ceagesp-data-warehouse/
├── main.py
├── requirements.txt
├── README.md
└── .github/
    └── workflows/
        └── ceagesp.yml
```

| File | Purpose |
|---|---|
| `main.py` | Browser automation, extraction, parsing, batching, and loading |
| `requirements.txt` | Python package dependencies |
| `.github/workflows/ceagesp.yml` | Automated/manual execution on GitHub Actions |
| `README.md` | Project documentation |

## Data flow and implementation

### 1. Determine the quotation date

The pipeline uses the `America/Sao_Paulo` time zone to calculate the target quotation date:

- **Monday:** previous Friday (`today - 3 days`).
- **Other days:** previous calendar day (`today - 1 day`).

The GitHub Actions schedule is configured for **Monday, Tuesday, and Thursday**, reflecting the original assumption that the relevant quotations are published on Friday, Monday, and Wednesday respectively.

| Execution day | Requested quotation date |
|---|---|
| Monday | Previous Friday |
| Tuesday | Previous Monday |
| Thursday | Previous Wednesday |

This is a business rule encoded in the project, **not a guarantee of CEAGESP publication**. Holidays, delayed releases, or changes in publication cadence may require a different strategy. The pipeline checks whether the latest available date for `FLORES` matches the requested date and fails explicitly when it does not.

### 2. Discover available groups

The browser opens the quotation page and reads the website's JavaScript `Grupos` object. The script parses the available dates and identifies the latest date for each group. It then selects **only `FLORES`** for extraction.

### 3. Automate the quotation form

The Selenium routine:

1. Starts Chrome in headless mode with Linux-compatible flags.
2. Locates the `cot_grupo` dropdown and selects `FLORES`.
3. Removes the `readonly` attribute from `cot_data` and enters the target date.
4. Clicks the quotation search button.
5. Waits for the `.contacao_lista` table to change before parsing it.
6. Skips the first two table rows, which the existing source-specific parser treats as headers.
7. Maps the expected seven data cells to destination fields.

The table-change check helps avoid accidentally loading stale results from a prior query. However, a response with identical HTML can cause a timeout; the parser also depends on the current CEAGESP page structure.

### 4. Normalize prices and fields

The transformation maps the website's row data into the schema expected by PostgreSQL. Prices are parsed with `Decimal`, using the Brazilian comma as the decimal separator when present, and formatted to two decimal places. Missing price markers such as `-` become `NULL`.

Examples of normalization:

| Source text | Stored numeric value |
|---|---:|
| `4,50` | `4.50` |
| `1.234,56` | `1234.56` |
| `-` | `NULL` |

Malformed nonempty numeric input raises an exception rather than silently replacing it with a fabricated price.

### 5. Load data to Supabase

The Python client connects to Supabase using a project URL and a service-role credential supplied at runtime. Records are sent through the PostgREST interface in **batches of up to 500 rows**.

The Python payload intentionally excludes `id` and `input_date`: PostgreSQL generates those fields through database defaults. The current load is **append-only**, using `insert()`, not an incremental merge or `upsert()`.

The extraction is completed before loading begins. Therefore, a scraping exception prevents the load from starting; however, once batch insertion starts, a later batch failure can still leave a partial load because the batches are separate API requests.

### 6. Log and report failures

The script logs the target date, selected group, extracted row count, inserted row count, and exceptions. Errors are re-raised so that GitHub Actions marks the job as failed. The browser is closed in a `finally` block even if an error occurs.

## Database design

The destination is the PostgreSQL table `public.raw_prices`:

```sql
drop table if exists public.raw_prices;

create table public.raw_prices (
    id bigint generated always as identity primary key,
    input_date date not null default ((now() at time zone 'America/Sao_Paulo')::date),
    category text,
    product text,
    classification text,
    unit text,
    lower_price decimal(18,2),
    commum_price decimal(18,2),
    upper_price decimal(18,2),
    kilograms text
);
```

> **Warning:** The `drop table` statement deletes existing data. Use this DDL only for initial setup or a deliberate reset. Do not rerun it as part of the scheduled ETL.

### Data dictionary

| Column | Type | Meaning |
|---|---|---|
| `id` | `bigint` identity, PK | Automatically generated row identifier |
| `input_date` | `date` | Date the row was inserted, in São Paulo local time |
| `category` | `text` | CEAGESP group, currently `FLORES` |
| `product` | `text` | Product name |
| `classification` | `text` | Product classification |
| `unit` | `text` | Quotation unit |
| `lower_price` | `decimal(18,2)` | Lowest reported price |
| `commum_price` | `decimal(18,2)` | Common reported price; column spelling follows the actual schema |
| `upper_price` | `decimal(18,2)` | Highest reported price |
| `kilograms` | `text` | Weight-related information from the source |

**Temporal semantics matter:** `input_date` is the **ingestion date**, not the date of the underlying quotation. For example, a Friday quotation collected on Monday receives Monday's `input_date`. A future version should add `quotation_date` to distinguish the business-effective date from ingestion time.

### Example validation queries

**Count all flower records:**

```sql
select
    count(*) as total_records
from public.raw_prices
where 1=1
    and category = 'FLORES';
```

**Inspect ingestion volumes:**

```sql
select
    input_date,
    category,
    count(*) as total_records
from public.raw_prices
where 1=1
    and category = 'FLORES'
group by
    input_date,
    category
order by
    input_date desc;
```

**Explore average quoted prices by product and ingestion date:**

```sql
select
    input_date,
    product,
    avg(lower_price) as avg_lower_price,
    avg(commum_price) as avg_common_price,
    avg(upper_price) as avg_upper_price
from public.raw_prices
where 1=1
    and category = 'FLORES'
group by
    input_date,
    product
order by
    input_date desc,
    product;
```

These queries summarize collected snapshots; they do not correct for missing publication dates, duplicate loads, or changing product classifications.

## Getting started

### Prerequisites

- A GitHub account and repository.
- A Supabase project with the `public.raw_prices` table.
- Python 3.11 for local execution.
- Google Chrome or a compatible browser for Selenium locally.
- A Supabase service-role credential with permission to insert into the destination table.

### Local installation

Clone the repository and install dependencies:

```bash
git clone https://github.com/rafaLeiteee/ceagesp-data-warehouse.git
cd ceagesp-data-warehouse
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1` instead.

Expected `requirements.txt`:

```text
selenium>=4.20,<5
supabase>=2,<3
```

### Environment configuration

The application reads these four environment variables:

| Variable | Example or description | Recommended GitHub scope |
|---|---|---|
| `SELENIUM_URL` | `https://ceagesp.gov.br/cotacoes` | Repository variable |
| `SUPABASE_URL` | `https://YOUR_PROJECT.supabase.co` | Repository variable |
| `SUPABASE_PRICE_TABLE` | `raw_prices` | Repository variable |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase service-role secret | **Repository secret** |

Use the **base project URL**, not a URL ending in `/rest/v1` or `/rest/v1/raw_prices`. The Supabase client constructs the REST path automatically. Use `raw_prices`, not `public.raw_prices`, as the table name when relying on the default `public` schema.

For local execution, supply the same environment variables through your shell or an untracked local environment file/loader. **Never commit credentials, `.env`, or local virtual environments.**

Run locally:

```bash
python main.py
```

### Supabase privileges

If an insertion fails with PostgreSQL error `42501` (`permission denied for table raw_prices`), verify that the role associated with the supplied credential has the required privileges. In this project, the following grants resolved the observed error:

```sql
grant usage on schema public to service_role;
grant insert, select on table public.raw_prices to service_role;
grant usage, select on sequence public.raw_prices_id_seq to service_role;
```

Grant only the privileges needed by your actual access model. The service-role credential is highly privileged and must remain server-side. Recreating the table with `drop table` can remove table-specific grants and require them to be applied again.

## GitHub Actions orchestration

The repository uses `.github/workflows/ceagesp.yml` to provision a temporary Ubuntu runner, install Python dependencies, and execute the pipeline.

Example workflow:

```yaml
name: CEAGESP Price Scraping

on:
  workflow_dispatch:
  schedule:
    - cron: '0 10 * * 1,2,4'

permissions:
  contents: read

concurrency:
  group: ceagesp-scraping
  cancel-in-progress: false

jobs:
  scraping:
    runs-on: ubuntu-latest
    timeout-minutes: 30

    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

      - name: Setup Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          pip install -r requirements.txt

      - name: Execute scraping
        env:
          SELENIUM_URL: ${{ vars.SELENIUM_URL }}
          SUPABASE_URL: ${{ vars.SUPABASE_URL }}
          SUPABASE_PRICE_TABLE: ${{ vars.SUPABASE_PRICE_TABLE }}
          SUPABASE_SERVICE_ROLE_KEY: ${{ secrets.SUPABASE_SERVICE_ROLE_KEY }}
        run: python main.py
```

**Schedule:** `0 10 * * 1,2,4` means 10:00 UTC on Mondays, Tuesdays, and Thursdays, or **07:00 in São Paulo (UTC−3)**. Scheduled GitHub Actions jobs are best-effort and can be delayed. The manual `workflow_dispatch` trigger is useful for testing and recovery.

**Configuration steps:**

1. Go to **Repository → Settings → Secrets and variables → Actions**.
2. Add `SUPABASE_SERVICE_ROLE_KEY` under **Repository secrets**.
3. Add `SELENIUM_URL`, `SUPABASE_URL`, and `SUPABASE_PRICE_TABLE` under **Repository variables**.
4. Commit `main.py`, `requirements.txt`, and the workflow to the default branch.
5. Open **Actions → CEAGESP Price Scraping → Run workflow**.
6. Inspect the job logs and validate the inserted rows in Supabase.

GitHub-hosted runners are ephemeral. They do not preserve local SQLite files or browser state between runs, which is why the project stores results in a managed cloud database.

## Execution evidence and troubleshooting

During development, the pipeline was tested through GitHub Actions and iteratively corrected based on execution logs.

### Selenium extraction validated

One run successfully extracted **75 rows from `FLORES`**. Earlier multi-group tests also demonstrated that the browser could interact with other quotation groups, but the final project scope was narrowed to flowers.

Example log excerpt:

```text
INFO | Starting extraction for group: FLORES
INFO | Extracted 75 rows from FLORES
```

The 75-row count is **evidence from one observed execution**, not a fixed expected count for every publication.

### Lessons learned from debugging

| Symptom | Root cause or finding | Resolution |
|---|---|---|
| Selenium timeout after several groups | Waiting for changed table HTML can time out, notably when processing `ORGÂNICOS` | Narrowed scope to `FLORES`; retained a table-change safeguard |
| HTTP 404 with `PGRST125` | Invalid PostgREST request path; base URL configuration was investigated | Configure the Supabase project base URL, without `/rest/v1` |
| PostgreSQL `42501` permission denied | The API role lacked required access to `public.raw_prices` | Applied appropriate grants to `service_role` and the identity sequence |
| Database load blocked by scraping exception | Loading occurs after extraction | Preserved fail-fast behavior for extraction errors |

After the permissions were corrected, the user confirmed the pipeline worked end to end. No benchmark of sustained reliability, latency, or historical completeness has been conducted.

## Data quality, reliability, and security

### Implemented safeguards

- **Group scoping:** only `FLORES` is loaded.
- **Publication-date check:** rejects a mismatch between the expected date and the group's latest advertised date.
- **Row-shape validation:** expects seven source cells per quotation row.
- **Numeric parsing:** uses decimal conversion and raises errors on malformed values.
- **Freshness check:** waits for table HTML to change after a search.
- **Failure visibility:** logs exceptions and returns a failing exit status to GitHub Actions.
- **Secret management:** injects the service-role key through GitHub Secrets.
- **Resource cleanup:** closes Chrome even when extraction fails.

### Known limitations and trade-offs

1. **Not idempotent:** `insert()` appends rows. Running the same collection twice on one day can duplicate records. There is no uniqueness constraint or deduplication in the current schema.
2. **Ingestion date is not quotation date:** historical business-date analysis is limited until a dedicated `quotation_date` column is added.
3. **Source fragility:** CSS selectors, the JavaScript `Grupos` object, and the seven-cell row layout depend on CEAGESP's website implementation.
4. **Table-change heuristic:** identical HTML after a valid request can cause a timeout; a changed table is not by itself proof that the requested group and date were returned.
5. **Partial loads possible:** multiple API batches are not one atomic database transaction.
6. **Publication gaps:** holidays and delayed quotations can cause expected-date mismatches.
7. **Operational limits:** GitHub Actions schedules can be delayed; free-tier compute and database usage are subject to provider limits and policy changes.
8. **No alerting or automated tests yet:** the Actions job status is available, but no dedicated notification channel, test suite, or SLA has been established.
9. **No complete provenance:** the schema does not yet store source URL, quotation date, execution ID, or collection timestamp per row.

### Recommended production improvements

| Priority | Improvement | Engineering value |
|---|---|---|
| High | Add `quotation_date` and `collected_at` | Separate source business time from ingestion time |
| High | Define a stable business key and database uniqueness constraint | Make retries idempotent |
| High | Use conflict-aware inserts or a staging table with transactional merge | Prevent duplicates and partial publishing |
| High | Validate selected group/date against the returned result | Reduce risk of stale or misattributed records |
| Medium | Add unit tests for date logic and price parsing | Catch regressions without invoking Selenium |
| Medium | Save screenshot/HTML artifacts on browser failures | Improve debugging of site changes |
| Medium | Add execution audit table and alerting | Track freshness, row counts, and failures |
| Medium | Add retry with exponential backoff for transient network failures | Improve resilience |
| Medium | Pin dependency versions and Actions commit SHAs | Improve reproducibility and supply-chain controls |
| Future | Build cleaned and analytical layers plus a BI dashboard | Turn raw quotations into usable price intelligence |

A practical future data model would include `raw_prices` (landing), a validated `stg_prices` layer, and an analytical table or view aggregating prices by **quotation date, product, and classification**. This would be a future extension, not functionality currently delivered.

## Engineering outcomes

This project provides hands-on evidence of the ability to:

- Translate a manually collected web data source into a repeatable ETL pipeline.
- Automate a dynamic website in a headless Linux CI environment.
- Design a relational landing table with identity keys, numeric price types, and time-zone-aware ingestion dates.
- Integrate Python with managed PostgreSQL through a REST client.
- Configure secure cloud runtime parameters without embedding secrets in source control.
- Schedule, monitor, and troubleshoot cloud-hosted jobs.
- Interpret real errors across the browser, HTTP API, and PostgreSQL permission layers.
- Document current limitations and a realistic path toward production-grade data engineering.

## Future roadmap

- [ ] Store source `quotation_date` separately from `input_date`.
- [ ] Implement idempotent ingestion and duplicate prevention.
- [ ] Add data quality checks and automated tests.
- [ ] Persist pipeline execution metadata and alert on failures.
- [ ] Support controlled historical backfills.
- [ ] Add staging and curated analytical models.
- [ ] Publish a Power BI or other BI dashboard for price trends.
- [ ] Expand coverage to additional CEAGESP categories after validating the scraper behavior for each.

## References

- [CEAGESP quotation portal](https://ceagesp.gov.br/cotacoes)
- [Selenium documentation](https://www.selenium.dev/documentation/)
- [Supabase Python client documentation](https://supabase.com/docs/reference/python/introduction)
- [GitHub Actions documentation](https://docs.github.com/en/actions)
- [PostgreSQL documentation](https://www.postgresql.org/docs/)

## Disclaimer

This is an independent educational and portfolio project. It is not affiliated with or endorsed by CEAGESP, Supabase, or GitHub. Data availability, website structure, and hosted service quotas may change. Respect the source website's applicable access rules and avoid excessive request frequency.
