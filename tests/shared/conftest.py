import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "engine"))  # engine_fixtures
sys.path.insert(0, str(TESTS / "gateway"))  # test_gateway's harness
