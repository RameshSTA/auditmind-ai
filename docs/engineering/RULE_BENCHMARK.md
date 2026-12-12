# Rule engine benchmark

Seeded synthetic population (5030 transactions, seed 20261210).
Ground truth is planted by construction.
Regenerate with `python scripts/run_benchmark.py`.

| Rule | Precision | Recall | True pos | False pos | Missed | False pos on clean spend |
|---|---|---|---|---|---|---|
| duplicate_payment | 99.2% | 100.0% | 120 | 1 | 0 | 1 |
| threshold_structuring | 65.2% | 100.0% | 60 | 32 | 0 | 32 |
| round_dollar | 100.0% | 100.0% | 40 | 0 | 0 | 0 |
| split_payment | 60.9% | 100.0% | 70 | 45 | 0 | 45 |
| vendor_employee_match | 100.0% | 100.0% | 50 | 0 | 0 | 0 |

## By slice

Positive slices show how many planted frauds were caught. Hard-negative slices show
how many legitimate look-alikes were wrongly flagged.

| Rule | Slice | Should flag | Cases | Flagged | Rate |
|---|---|---|---|---|---|
| duplicate_payment | core_exact_pair | yes | 60 | 60 | 100.0% |
| duplicate_payment | evasion_amount_off_by_cents | yes | 30 | 30 | 100.0% |
| duplicate_payment | evasion_vendor_suffix | yes | 30 | 30 | 100.0% |
| duplicate_payment | hard_negative_monthly_recurring | no | 60 | 0 | 0.0% |
| threshold_structuring | core_in_band | yes | 60 | 60 | 100.0% |
| threshold_structuring | hard_negative_just_over | no | 40 | 0 | 0.0% |
| threshold_structuring | hard_negative_well_under | no | 40 | 0 | 0.0% |
| round_dollar | core_exact_thousand | yes | 40 | 40 | 100.0% |
| split_payment | core_three_in_window | yes | 40 | 40 | 100.0% |
| split_payment | evasion_spread_wider_than_window | yes | 30 | 30 | 100.0% |
| split_payment | hard_negative_two_small_invoices | no | 40 | 0 | 0.0% |
| vendor_employee_match | core_exact_account | yes | 30 | 30 | 100.0% |
| vendor_employee_match | evasion_formatted_account | yes | 20 | 20 | 100.0% |
| vendor_employee_match | hard_negative_own_account | no | 150 | 0 | 0.0% |

## Benford (population level)

- Fires on a clean, Benford-shaped population: no (correct)
- Fires on a fabricated population: yes (correct)
