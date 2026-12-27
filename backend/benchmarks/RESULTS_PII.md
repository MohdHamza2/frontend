# Sensitive-data detector on a public benchmark

`python -m benchmarks.pii_eval --start 500 --rows 1500` — NVIDIA Nemotron-PII, test split (CC-BY-4.0, synthetic documents), run 26 December 2026.
The dataset is public and independent of this project, but its documents are machine-written, so it shows the rules work on
the formats it contains, not how often real documents use other formats.

The rules were adjusted after reading the misses on rows 0–499. The figures below are from rows 500–1,999, which were not looked at.

| Gold label | Found | Recall |
|---|---|---|
| email | 629 / 629 | 1.000 |
| phone_number | 318 / 318 | 1.000 |
| fax_number | 108 / 108 | 1.000 |
| ssn | 124 / 124 | 1.000 |
| credit_debit_card | 169 / 178 | 0.949 |
| api_key | 64 / 83 | 0.771 |
| password | 83 / 113 | 0.735 |
| tax_id | 18 / 26 | 0.692 |
| http_cookie | 18 / 82 | 0.220 |

| Detector kind | Right | Precision |
|---|---|---|
| card | 169 / 171 | 0.988 |
| email | 629 / 631 | 0.997 |
| phone | 426 / 442 | 0.964 |
| secret | 165 / 171 | 0.965 |
| national_id | 142 / 151 | 0.940 |
| bank_account | 0 / 2 | 0.000 |

What the first run taught (rows 0–999, before the changes): cards 0.10, passwords 0.09, API keys 0.11.

- Only 9 of the first 76 gold card numbers pass the card check digit: the benchmark's numbers are made up. Real card numbers always
  pass, so the check stays, and a number the text itself calls a card is now also counted. Recall on real, valid numbers is not
  measured by this dataset.
- Passwords and keys written in prose or forms ("your password is ...", "**API Key**: ...") were missed; a keyword rule now covers them.
- A phone IMEI passes the card check digit; card length is now checked per issuer.

Not covered, and listed by the script so the gap stays visible: bank routing and account numbers without an IBAN, SWIFT codes,
PINs, CVVs, licence numbers (658 gold spans in these rows), and cookies that are not signed tokens. Names, addresses and dates of
birth are out of scope for a pattern scan; a small model such as GLiNER would be the next step and was not evaluated.
