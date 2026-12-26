"""Pipeline eval harness (docs/EVALS.md): scenario schema, backends (in-process / HTTP), checks, report.

Only `evalkit.inprocess` and `evalkit.scripted` import the agent / business-api packages; the HTTP
backend needs nothing but httpx + pydantic + pyyaml.
"""
