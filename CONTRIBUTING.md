# Contributing

Thanks for considering a contribution. backofflab is small on purpose;
changes should keep it that way.

## Ground rules

1. **Offline forever.** No network calls, no subprocesses, no new
   runtime dependencies beyond PyYAML. A PR that adds any of these will
   not be merged.
2. **Fail closed.** New input formats must validate strictly: unknown
   keys rejected, numbers range-checked and finite, sizes capped.
3. **Deterministic.** Any randomness must come from the seeded
   `random.Random` instance, never the global `random` module.
4. **Honest output.** A failing check must print its failing detail
   line. Never weaken an assertion or a test to make the suite pass.
5. **Tests for every change.** Bug fixes need a pinned regression test
   in the appropriate `tests/` file; hostile-input behavior belongs in
   `tests/test_adversarial.py`.

## Local checks (all offline)

```bash
python -m pytest tests/ -q
python3 -m backofflab selfcheck
python3 demo/run_demo.py
```

## Reporting bugs

Include: the scenario file (minimal), the command line, the seed, and
the observed vs expected verdict. Because runs are deterministic from
seeds, a reproducer is guaranteed to reproduce.
