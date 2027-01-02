## Summary

<!-- Briefly describe what this PR changes and why. -->

Closes #

## Type of Change

- [ ] Bug fix (non-breaking change fixing an issue)
- [ ] Feature (new capability or enhancement)
- [ ] MongoDB compatibility (Wire protocol, BSON, MQL, or driver behavior)
- [ ] Documentation or visual design
- [ ] Refactor or test improvement

## Verification

Run the checks relevant to your changes (CI runs the full suite):

- [ ] `blood check --all-errors && blood test`
- [ ] `python3 scripts/bloodb_cc.py --zero-gate`
- [ ] `python3 -m unittest discover -s scripts -p 'test_*.py'` *(if scripts or tooling changed)*
- [ ] `blood run scripts/verify.blood` *(or `blood run scripts/build.blood` if running E2E/npm tests standalone; required for mode, RPC, storage, wire, or RBAC changes)*
- [ ] `python3 scripts/e2e_review_suite.py dist/bloodb` *(requires `dist/bloodb` and `dist/bloodb.cgi` via `scripts/build.blood` or `scripts/verify.blood`)*
- [ ] `node --test npm/test/bloodb.test.mjs` *(requires `dist/bloodb` and `dist/bloodb.cgi` via `scripts/build.blood` or `scripts/verify.blood`; if `npm/`, CLI, or Wire startup changed)*

## Policy & Safety Checklist

- [ ] Zero `unsafe` blocks and zero raw C FFI; all effects/capabilities are explicitly declared (`needs` / `fails` / `grants`).
- [ ] `package.lock` is untouched (or toolchain/dependency changes were explicitly approved by a maintainer).
- [ ] Any visual/brand or third-party assets are open/compatible-licensed and preserve BlooDB logo geometry (`assets/VI_GUIDELINES.md`, `assets/svg/`).
- [ ] No unrelated files, temporary artifacts, or internal planning notes are included.
- [ ] PR title follows Conventional Commits (`<type>(<scope>): <summary>`), and `CHANGELOG.md` is not hand-edited (`scripts/release_notes.py` generates it at release time; include a `## Migration` section if breaking, or `release-note:skip` if purely internal).
