## gold

rows 205, outputs that break the schema 0

| field | agree | % |
|---|---|---|
| title | 205/205 | 100.0% |
| locations | 205/205 | 100.0% |
| workplace_type | 197/205 | 96.1% |
| employment_type | 204/205 | 99.5% |
| level | 194/205 | 94.6% |
| min_years | 198/205 | 96.6% |
| degree | 198/205 | 96.6% |
| posted_date | 205/205 | 100.0% |
| tags (mean Jaccard) | | 44% |
| **old fields together** | 1606/1640 | 97.9% |
| job_family | 186/205 | 90.7% |
| track | 199/205 | 97.1% |
| std_level | 182/205 | 88.8% |
| std_level within one level | 199/205 | 97.1% |

most common family confusions (reference -> model): solution-architect -> technical-program-manager x2; marketing -> solution-architect x2; marketing -> people x1; solution-architect -> it x1; technical-program-manager -> sales x1; software-engineer -> it x1; software-engineer -> technical-program-manager x1; support -> solution-architect x1

most common level misses (reference -> model): 3 -> 4 x7; 4 -> 2 x3; 4 -> 3 x3; 1 -> 2 x3; 5 -> 3 x3; 2 -> 3 x1; 1 -> 0 x1; 2 -> 1 x1

## test2

rows 70, outputs that break the schema 0

| field | agree | % |
|---|---|---|
| title | 69/70 | 98.6% |
| locations | 48/70 | 68.6% |
| workplace_type | 36/70 | 51.4% |
| employment_type | 69/70 | 98.6% |
| level | 66/70 | 94.3% |
| min_years | 70/70 | 100.0% |
| degree | 70/70 | 100.0% |
| posted_date | 70/70 | 100.0% |
| tags (mean Jaccard) | | 37% |
| **old fields together** | 498/560 | 88.9% |
| job_family | 61/70 | 87.1% |
| track | 70/70 | 100.0% |
| std_level | 58/70 | 82.9% |
| std_level within one level | 69/70 | 98.6% |

most common family confusions (reference -> model): trading-investment -> software-engineer x2; solution-architect -> customer-success x2; it -> hardware-engineer x1; software-engineer -> data-scientist x1; marketing -> people x1; admin -> operations x1; software-engineer -> support x1

most common level misses (reference -> model): 2 -> 3 x3; 1 -> 2 x2; 4 -> 3 x2; 3 -> 2 x2; 2 -> 1 x2; 4 -> 1 x1

## val

rows 90, outputs that break the schema 0

| field | agree | % |
|---|---|---|
| title | 90/90 | 100.0% |
| locations | 89/90 | 98.9% |
| workplace_type | 89/90 | 98.9% |
| employment_type | 87/90 | 96.7% |
| level | 88/90 | 97.8% |
| min_years | 90/90 | 100.0% |
| degree | 88/90 | 97.8% |
| posted_date | 90/90 | 100.0% |
| tags (mean Jaccard) | | 45% |
| **old fields together** | 711/720 | 98.8% |
| job_family | 80/90 | 88.9% |
| track | 87/90 | 96.7% |
| std_level | 74/90 | 82.2% |
| std_level within one level | 87/90 | 96.7% |

most common family confusions (reference -> model): solution-architect -> sales x1; solution-architect -> technical-program-manager x1; operations -> policy-trust-safety x1; customer-success -> sales x1; finance -> compliance-risk x1; software-engineer -> solution-architect x1; operations -> sales x1; operations -> data-analyst x1

most common level misses (reference -> model): 2 -> 1 x3; 4 -> 3 x2; 3 -> 4 x2; 2 -> 3 x2; 1 -> 2 x2; 5 -> 3 x1; 3 -> 2 x1; 8 -> 4 x1

