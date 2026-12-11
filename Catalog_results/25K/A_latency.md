| Operation (p50 ms) | A @1,000 | A @5,000 | A @10,000 | A @25,000 |
|---|---|---|---|---|
| get_by_id | 1.21 | 0.68 | 0.77 | 0.76 |
| get_raw | 1.07 | 0.71 | 1.01 | 1.19 |
| filter_category | 2.77 | 3.11 | 4.69 | 9.12 |
| filter_category_price | 1.63 | 1.75 | 2.06 | 3.62 |
| filter_price_only | 1.73 | 1.48 | 2.27 | 4.15 |
| post_at_size | 3.79 | 10.24 | 17.46 | 43.26 |
| get_by_id_during_writes | 2.56 | 5.47 | 13.16 | 38.38 |
| post_seeding | 5.99 | 21.07 | 47.74 | 100.85 |
