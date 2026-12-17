# fetch-everything-pipeline

A deployable pipeline to target Azure ML, based on fetching logic from `fetch-everything-robot` and `fetch-abstracts-robot`.

## Usage

```bash
uv sync
uv run fetch-pipeline --input dois.tsv --output out/
```

Add `--upload` to send fetched content to Azure Blob Storage:

```bash
uv run fetch-pipeline --input dois.tsv --output out/ --upload
```

- `--input`: a tab-separated file with an item ID in the first column and a DOI in the second. URL and `doi:` prefixes are accepted on the DOI. Surrounding whitespace is trimmed, columns after the second are ignored, and blank rows are skipped. A row with a missing or invalid DOI is kept and reported as `invalid_doi`. A row with a DOI but no item ID is fetched as normal, with a warning logged, because its result can't be matched to an item. An optional header is skipped with a warning if the first non-blank row has `item_id` or `itemid` in the first column and `doi` in the second, case-insensitively. Other header labels are treated as data. Fields are read literally; quote characters have no special meaning. A file with no tabs at all (for example, if your editor replaced them with spaces) is rejected.
- `--output`: a new or empty directory. Any retrieved PDF content is written to `out/pdfs/` and one result per input row to `out/results.csv`.
- `--abstract` (optional, for fetching abstracts only): skips PDF fetching and uploads, writes any abstract information retrieved to the results file in a separate column per input line.
- `--chunk-size` (optional, default 50): number of unique DOIs passed to the fetcher at once.
- `--upload` (optional, for dev/testing use locally): uploads each fetched PDF to the configured container as `<PDF filename stem>-<random-hex>.pdf` with the uploaded name recorded in `blob_name`. It also uploads `results.csv` to `results/<UTC timestamp>-<run-id>-<random-hex>/results.csv` so each run's DOI-to-blob mapping is retained. PDF upload failures are recorded as `upload_failed`, other DOIs continue.

Per-DOI failures are recorded in the results. The command exits with status code `1` when configuration, input, fetcher setup, output processing or results manifest upload fails. Local results are written before the manifest upload, so they remain in the output directory even if the upload fails.

### Results file

`results.csv` has a header row, then one row per input row, in input order (duplicates and invalid or missing DOIs included; blank rows are not). Empty cells mean "no value".

| Column           | Contents                                                                                                                         |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `index`          | Position of the row among the input rows that were read, from 0.                                                                 |
| `input_id`       | The item ID exactly as given (after trimming whitespace). Join on this to match results to your inputs.                          |
| `input_doi`      | The DOI exactly as given (after trimming whitespace).                                                                            |
| `normalised_doi` | The DOI after removing prefixes and lower-casing; empty if invalid.                                                              |
| `status`         | `fetched`, `not_found`, `invalid_doi`, `error` or `upload_failed`.                                                               |
| `source`         | The provider that supplied the PDF, when fetched.                                                                                |
| `path`           | The PDF's location **relative to the folder containing `results.csv`**, e.g. `pdfs/<name>.pdf`.                                  |
| `blob_name`      | The uploaded blob's name, with `--upload` only.                                                                                  |
| `abstract`       | The fetched abstract text, when available. Takes `null` for all values when the abstract flag is not provided to the input args. |
| `error`          | What went wrong, for `error` and `upload_failed`.                                                                                |

Inputs with the same DOI share one PDF, even when their item IDs differ, so several rows can have the same `path`. Item ID can be used to link input and output rows to the corresponding PDF.

### Container smoke test

The Dockerfile works with both BuildKit and the classic builder (which `az acr build` uses). The image has no entrypoint, so give the command explicitly (running it with no command prints the help).

```bash
docker build -t fetch-everything-pipeline .
docker run --rm fetch-everything-pipeline fetch-pipeline --help
```

To check a real run, pass the settings and mount an input file and an existing output directory:

```bash
docker run --rm --env-file .env \
  -v "$PWD/dois.tsv:/data/dois.tsv:ro" -v "$PWD/out:/data/out" \
  fetch-everything-pipeline fetch-pipeline --input /data/dois.tsv --output /data/out
```

### Configuration

Settings are read from environment variables or a `.env` file in the working directory:

| Variable                     | Required                                     | Purpose                                                         |
| ---------------------------- | -------------------------------------------- | --------------------------------------------------------------- |
| `MAILTO`                     | No (falls back to a default but recommended) | Contact email sent to OpenAlex and Unpaywall.                   |
| `OPENALEX_KEY`               | No (but recommended)                         | OpenAlex API key. Without it, OpenAlex is skipped.              |
| `ELSEVIER_SCOPUS_KEY`        | No                                           | Scopus API key. Without it, Scopus is skipped.                  |
| `ELSEVIER_SCOPUS_INST_TOKEN` | Off-campus Scopus                            | Elsevier institution token.                                     |
| `SCOPUS_PROXY_URL`           | No                                           | Proxy for Scopus requests.                                      |
| `STORAGE_BLOB_ACCOUNT`       | With `--upload`                              | Azure Storage account name.                                     |
| `STORAGE_BLOB_CONTAINER`     | With `--upload`                              | Container to receive the PDFs.                                  |
| `KEY_VAULT_URL`              | No                                           | Azure Key Vault to read the settings above from.                |
| `USE_SCOPUS`                 | No                                           | `true` to fetch from Scopus. Off by default.                    |
| `WAIT_TIME_OPENALEX`         | No                                           | Seconds between OpenAlex DOIs. Defaults to 0.1.                 |
| `WAIT_TIME_CROSSREF`         | No                                           | Whole seconds after each Crossref PDF. Defaults to 0 (integer). |

#### Keeping API keys in Azure Key Vault

Set `KEY_VAULT_URL` (e.g. `https://<vault>.vault.azure.net/`) to read settings from Key Vault instead of putting keys in the environment. Secret names are the setting names in lower case with dashes for underscores:

| Setting                      | Key Vault secret             |
| ---------------------------- | ---------------------------- |
| `OPENALEX_KEY`               | `openalex-key`               |
| `ELSEVIER_SCOPUS_KEY`        | `elsevier-scopus-key`        |
| `ELSEVIER_SCOPUS_INST_TOKEN` | `elsevier-scopus-inst-token` |

Authentication is handled through `DefaultAzureCredential`, which uses `az login` locally or the managed identity of the Azure ML compute.

Environment variables and `.env` take precedence over the vault, so a key set there overrides the vault's secret. Azure ML compute instances require a managed identity with the **Key Vault Secrets User** role on the vault. If the vault can't be reached or read, keys are taken from the environment or `.env` instead, and can be omitted entirely if not available. The app then runs only against providers not requiring keys.

Uploads require an Azure ML compute with a managed identity with the **Storage Blob Data Contributor** role. The manifest's run ID comes from `FETCH_PIPELINE_RUN_ID` if set, otherwise `AZUREML_RUN_ID` if available, and a random ID is used if neither is set.
