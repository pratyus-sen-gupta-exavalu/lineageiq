import os

# Tests run offline on demo data with the deterministic matcher, whatever a local .env selects.
os.environ["LLM_PROVIDER"] = "heuristic"
os.environ["LINEAGEIQ_MODE"] = "demo"
