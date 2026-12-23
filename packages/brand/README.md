# Brand

The one place for the product's name, logo, colours and domain (execution plan rule 9).

- `brand.json` is the source. The control service serves it at `GET /v1/brand`; the web and
  mobile apps read it at build time. Nothing else may hard-code the name, a colour or the domain.
- `assets/` holds the interim AADHI logo set supplied by the owner.
- Changing the company or product name is an edit to `brand.json` plus replacing files in
  `assets/`. `tests/guards/test_brand.py` checks the file is complete and every asset exists.
- Store identifiers (`app_identifiers`) stay empty until the owner confirms the name is
  final, because they cannot be changed after the first store submission.

Owner: WP-00 (shared). Design tokens derived from these colours belong to WP-17.
