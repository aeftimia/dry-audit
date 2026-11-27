"""Run a checkout without installation; used by the opt-in updating launcher."""
from pathlib import Path
import runpy
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / 'src'))

runpy.run_module('dry_audit', run_name='__main__')
