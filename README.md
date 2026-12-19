# llms-txt-validator

Zero-dependency Python 3.10+ (stdlib only) byte-level validator for `/llms.txt` files and live HTTP endpoints.

Built by [Promo-Star Engineering](https://promo-star.ru/research/) after auditing **2882 unique commercial domains** (3104 reachable pages) across 7 industries and 20 Russian cities.

## Why byte-level validation matters

In our empirical Runet audit ([promo-star.ru/research/](https://promo-star.ru/research/)), only **15.3%** of commercial sites served a valid `/llms.txt`, while real production deployments failed in four recurring ways that naive `requests.get(...).text` checks miss:

| Defect Code | Audited Count | Root Cause |
|---|---:|---|
| `broken_cp1251_encoding` | 401 | Legacy Windows-1251 bytes or double-decoded `U+FFFD` served as UTF-8 |
| `fake_spa_200_html` | 48 | SPA / CMS catch-all returning `200 OK` HTML page instead of `404` or Markdown |
| `fake_robots_rewrite` | 4 | Web-server rewrite serving `robots.txt` at `/llms.txt` |
| `subdomain_city_mismatch` | 3 | Regional subdomain (`ekb.*`, `nsk.*`, `chel.*`) serving another city's `/llms.txt` |

## Installation

```bash
pip install llms-txt-validator
```

Or from source:

```bash
git clone https://github.com/shtalder/llms-txt-validator.git
cd llms-txt-validator
pip install -e .
```

## CLI Usage

Validate a local file:

```bash
llms-txt-validator --file ./llms.txt
llms-txt-validator --file ./llms.txt --host ekb.example.ru --strict --json
```

Validate a live endpoint:

```bash
llms-txt-validator --url https://promo-star.ru/llms.txt --json
```

Exit codes:
- `0` — valid `/llms.txt`
- `1` — one or more validation errors (or warnings with `--strict`)
- `2` — I/O or network error

## GitHub Actions CI

Copy `.github/workflows/llms-check.yml` into your repository to validate `/llms.txt` on every push and pull request.

## Python API

```python
from llms_txt_validator import validate_bytes, validate_file, validate_url

result = validate_file("llms.txt", host="ekb.example.ru", strict=True)
print(result.ok, result.encoding_detected, [i.code for i in result.issues])
```

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## Primary Research & Dataset

Full methodology, cohort quartiles, and open anonymized benchmark data are published at:
- [https://promo-star.ru/research/](https://promo-star.ru/research/)
- [https://promo-star.ru/aggregator-index/](https://promo-star.ru/aggregator-index/)

License: MIT.

## Benchmark Dataset

Open anonymized dataset (2,882 commercial Runet domains across 20 cities, CC-BY-4.0): [https://huggingface.co/datasets/lexshtalder/runet-commercial-seo-benchmark](https://huggingface.co/datasets/lexshtalder/runet-commercial-seo-benchmark)
