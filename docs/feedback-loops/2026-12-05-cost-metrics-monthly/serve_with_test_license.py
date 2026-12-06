"""Loop B launcher: run the real backend with the test-suite enterprise license.

Swaps the license public key for the test key from tests/e2e/test_scim.py and
sets BOW_LICENSE_KEY to a license signed by it. Throwaway sandbox only.
"""
import os, sys
sys.path.insert(0, os.getcwd())
from tests.e2e.test_scim import TEST_PUBLIC_KEY, _create_test_license
import app.ee.license as lic
lic.LICENSE_PUBLIC_KEY = TEST_PUBLIC_KEY
os.environ["BOW_LICENSE_KEY"] = _create_test_license(tier="enterprise", features=["cost_dashboard"])
lic.clear_license_cache()
import uvicorn
from main import app  # in-process (no reload/workers), so the patch above holds
uvicorn.run(app, host="127.0.0.1", port=8000)
