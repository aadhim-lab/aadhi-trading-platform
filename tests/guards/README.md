# Repository guards

Tests that protect the rules no work package may break, wherever the code lives:

| Guard | Rule it protects |
|---|---|
| `test_no_live_trading.py` | No live orders: only the paper venue accepts orders, the live lock is a constant, no real order endpoint or broker SDK appears in the code |
| `test_separation.py` | Separate from the existing AADHI platform: no reference to its hosts, repositories or databases; no secrets committed |
| `test_structure.py` | Folder ownership: every service and adapter has its package, README and contract file; nothing generated is committed |
| `test_brand.py` | Brand in one place: `packages/brand/brand.json` is complete and no code hard-codes the domain |

These run on every pull request. If a guard blocks legitimate work, change the rule through
a decision record in `docs/adr/`, not by weakening the guard in the same pull request.
