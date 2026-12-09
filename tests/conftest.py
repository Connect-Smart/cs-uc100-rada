"""Testopzet.

De integratie staat in de root van de repo (zoals in HA: custom_components/<map>/).
Hier wordt een tijdelijke custom_components-map gemaakt met een symlink naar de repo.
Mapnaam instelbaar met TTN_TEST_DIRNAME (standaard "cs-uc100-rada", zoals na een git clone).
"""

import os
from pathlib import Path
import sys
import tempfile

import pytest

REPO = Path(__file__).resolve().parents[1]
DIRNAME = os.environ.get("TTN_TEST_DIRNAME", "cs-uc100-rada")
PKG = f"custom_components.{DIRNAME}"

_root = Path(tempfile.mkdtemp(prefix="ttn_autosensors_test_"))
(_root / "custom_components").mkdir()
(_root / "custom_components" / "__init__.py").write_text("")
(_root / "custom_components" / DIRNAME).symlink_to(REPO, target_is_directory=True)
sys.path.insert(0, str(_root))

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield
