| Probe | Result |
|---|---|
| GET /{id} returns 'attributes' | FAIL |
| category filter is case-insensitive ('books' finds Books) | FAIL |
| SKU uniqueness is case-insensitive ('case-1' vs 'CASE-1' -> 409) | FAIL |
| padded SKU ' CASE-1 ' rejected (409) | FAIL |
