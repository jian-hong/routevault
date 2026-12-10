## Summary

<!-- What changed and why? -->

## Testing

- [ ] `ruff check` / `ruff format --check`
- [ ] `mypy src tests`
- [ ] `pytest --cov=routevault --cov-fail-under=80`
- [ ] `bash scripts/smoke_readme_quickstart.sh` (if CLI/README touched)

## Security / data handling

- [ ] No secrets, vault passphrases, or real API keys in the diff
- [ ] Egress gate still runs before remote key release (if routing touched)