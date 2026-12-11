| Probe | Result |
|---|---|
| GET /{id} returns 'attributes' | PASS |
| category filter is case-insensitive ('books' finds Books) | PASS |
| SKU uniqueness is case-insensitive ('case-1' vs 'CASE-1' -> 409) | PASS |
| padded SKU ' CASE-1 ' rejected (409) | FAIL |
