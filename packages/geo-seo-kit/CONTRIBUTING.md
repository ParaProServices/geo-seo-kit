# Contributing

Use Python 3.12 or newer. Run the following from the project root.

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
PYTHONPATH=src python -m parapro_aeo --help
```

In PowerShell, set `$env:PYTHONPATH = "src"` first and run the two Python commands without the assignment prefix.

Keep runtime imports in the standard library. Add an offline regression test for each change to a rule, exit code, parser, schema or ledger transition. Mock HTTP and DNS in tests. Use synthetic data with reserved domains. Never include real contacts, credentials, unpublished plans or production observations.

For a schema change, update the bundled schema, validator, fixtures and documentation together. Explain migration steps if existing ledgers are affected. When digest semantics change, increment the freshness version and document the need for a new baseline.

For a release, build the source archive and wheel, inspect their contents, install the wheel in an empty environment and run the workflow commands. Check that the wheel includes the state schema and license notices. Keep the data attribution in `NOTICE` current when refreshing the vocabulary.
