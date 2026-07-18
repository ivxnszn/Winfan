## Summary

Describe the user-visible change and why it belongs in WinFan.

## Safety and truthfulness

- [ ] No unavailable value is presented as measured.
- [ ] Demo/stale data remains clearly labelled and cannot enter live history.
- [ ] No direct fan write or automatic elevation was added.
- [ ] Accessibility and Reduce Motion behavior were considered.

## Validation

- [ ] `python -m unittest discover -v`
- [ ] `python -m compileall -q winfan scripts tests`
- [ ] `python scripts/perf_smoke.py` (for chart/UI changes)
- [ ] `python scripts/ui_smoke.py .\ui-smoke` (for visual changes)
